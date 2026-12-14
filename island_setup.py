"""Install and manage the per-user LaunchAgent. The project and fox app stay in place."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import plistlib
import re
import secrets
import subprocess
import sys
import tempfile
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import island_relay as relay

LABEL = "local.kettu-kitty-island"
DOMAIN = "gui/" + str(os.getuid())
JOB = DOMAIN + "/" + LABEL
PLIST = relay.bridge.ISLAND_AGENT
HOME = relay.HOME
CHECK = HOME / "check"
RECEIPTS = HOME / "receipts.json"
WORKER = relay.ROOT / "island_relay.py"


def ctl(*args, check=True):
    return subprocess.run(["/bin/launchctl", *args], check=check,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def specification_v1(folder):
    return {
        "Label": LABEL, "LimitLoadToSessionType": "Aqua",
        "ProgramArguments": ["/usr/bin/python3", "-IB", str(WORKER), folder.name],
        # Kettu atomically renames storage.json.tmp, including on its first write.
        "WatchPaths": [str(folder), str(folder / "storage.json"), str(CHECK)],
        "ThrottleInterval": 1, "Umask": 0o077,
    }


def specification_v2(folder):
    spec = specification_v1(folder)
    # Watch only the snapshot file (not the busy state/ directory); StartInterval compensates atomic renames and drives stall checks.
    spec["WatchPaths"] = list(spec["WatchPaths"]) + [str(relay.snapshot_path())]
    spec["StartInterval"] = 60
    return spec


def specification(folder):
    return specification_v2(folder)


def owned_info():
    if PLIST.is_symlink() or not PLIST.is_file():
        return None
    doc = plistlib.loads(PLIST.read_bytes())
    args = doc.get("ProgramArguments")
    if not isinstance(args, list) or not args or not isinstance(args[-1], str):
        return None
    key = args[-1]
    if not re.fullmatch("p[0-9a-f]{12}", key):
        return None
    folder = relay.KETTU / "marketplace/kettu-plugins" / key
    if doc == specification_v2(folder):
        return "v2", key, doc
    if doc == specification_v1(folder):
        return "v1", key, doc
    return None


def owned():
    return owned_info() is not None


def _verify_sender():
    app = relay.bridge.SENDER.parents[2]
    if app.is_symlink() or not relay.bridge.SENDER.is_file():
        sys.exit("请把狐狸图标的发送程序放回本目录。")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(app)], check=True)


@contextmanager
def _manage_lock():
    if not HOME.exists() or HOME.is_symlink():
        yield None
        return
    fd = os.open(HOME / "dispatch.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield lock


def stage():
    folder, _ = relay.plugin_info()
    if relay.bridge.AUTOSTART.exists() or ctl("print", DOMAIN + "/local.kettu-kitty-bridge", check=False) == 0:
        sys.exit("请先用原来的卸载.command 关闭旧版登录自启。")
    _verify_sender()
    if PLIST.exists() or HOME.exists() or ctl("print", JOB, check=False) == 0:
        sys.exit("已有同名服务或文件，未覆盖。可运行 status 查看状态。")
    PLIST.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    HOME.mkdir(mode=0o700)
    created = False
    try:
        CHECK.mkdir(mode=0o700)
        relay.save(RECEIPTS, relay.normalize_state({"since": 0, "seen": {}}))
        with PLIST.open("xb") as f:
            created = True
            plistlib.dump(specification(folder), f)
        ctl("bootstrap", DOMAIN, str(PLIST))
    except BaseException:
        if created:
            PLIST.unlink(missing_ok=True)
        RECEIPTS.unlink(missing_ok=True)
        for path in (CHECK, HOME):
            if path.exists() and not any(path.iterdir()):
                path.rmdir()
        raise
    print("按需启动项已加载。验证期间只发送测试通知。")


def _write_bytes_atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def reload_job():
    """Upgrade v1 plist to v2 or reload current v2 plist while preserving receipts transactionally."""
    _verify_sender()
    with _manage_lock():
        info = owned_info()
        if not info:
            sys.exit("没有匹配当前项目的按需启动项，未改动其他文件。")
        _, key, _ = info
        folder, record = relay.plugin_info()
        if folder.name != key:
            sys.exit("插件 ID 已变更，请移除旧的按需启动项后重新安装。")
        old_receipts_bytes = RECEIPTS.read_bytes()
        state = relay.normalize_state(relay.read_json(RECEIPTS))
        old_bytes = PLIST.read_bytes()
        new_bytes = plistlib.dumps(specification(folder))
        was_loaded = ctl("print", JOB, check=False) == 0
        kinds = record.get("channelKinds", {}).get("island", [])
        if state.get("since") and relay.remote_enabled(record, kinds) and not state.get("remoteBaselineReady"):
            relay.seed_remote_baseline(state)
        if was_loaded:
            ctl("bootout", JOB)
        bootstrapped_new = False
        try:
            _write_bytes_atomic(PLIST, new_bytes)
            ctl("bootstrap", DOMAIN, str(PLIST))
            bootstrapped_new = True
            relay.save(RECEIPTS, state)
        except BaseException as err:
            unloaded_ok = True
            if bootstrapped_new:
                try:
                    rc_out = ctl("bootout", JOB, check=False)
                    unloaded_ok = (rc_out == 0 and ctl("print", JOB, check=False) != 0)
                except BaseException:
                    unloaded_ok = False
            receipts_restored = False
            try:
                _write_bytes_atomic(RECEIPTS, old_receipts_bytes)
                receipts_restored = True
            except BaseException:
                receipts_restored = False
            plist_restored = False
            try:
                _write_bytes_atomic(PLIST, old_bytes)
                plist_restored = True
            except BaseException:
                plist_restored = False
            service_restored = False
            if plist_restored:
                try:
                    if not was_loaded:
                        service_restored = unloaded_ok and (ctl("print", JOB, check=False) != 0)
                    else:
                        rc_in = ctl("bootstrap", DOMAIN, str(PLIST), check=False)
                        service_restored = (rc_in == 0 and ctl("print", JOB, check=False) == 0)
                except BaseException:
                    service_restored = False
            if receipts_restored and plist_restored and service_restored:
                raise RuntimeError("升级失败，已恢复旧版启动项和回执。") from err
            raise RuntimeError("升级失败，且旧版启动项或回执未能完整恢复，请检查 status 并重新加载。") from err
    print("启动项已更新并重新加载，原有转发回执与启用状态已保留。")


def probe():
    _, record = relay.plugin_info()
    sample = {"id": secrets.token_hex(16), "kind": "test", "at": relay.millis(),
              "sound": record.get("values", {}).get("sound", True) is not False}
    path = CHECK / "test.json"
    relay.save(path, {relay.KEY: [sample]})
    try:
        for _ in range(72):
            time.sleep(0.25)
            if sample["id"] in relay.read_json(RECEIPTS)["seen"]:
                print("按需唤醒成功，测试通知已交给 Kitty。")
                return
        sys.exit("未收到唤醒回执，保留旧监听。")
    finally:
        path.unlink(missing_ok=True)


def enable():
    with _manage_lock():
        _, record = relay.plugin_info()
        kinds = record.get("channelKinds", {}).get("island", [])
        if not kinds:
            sys.exit("请先在 Kettu 市场的插件页选择通知类型。")
        state = relay.normalize_state(relay.read_json(RECEIPTS))
        if state.get("pluginTest", 0) < max(record.get("installedAt", 0), relay.millis() - 86400000):
            sys.exit("请先在 Kettu 搜索并运行「测试 Kitty 刘海岛通知」。")
        if not state["since"]:
            state["since"] = relay.millis()
            if relay.remote_enabled(record, kinds):
                relay.seed_remote_baseline(state)
            relay.save(RECEIPTS, state)
    print("插件转发已开启，仅接收本次启用后的新提醒。")


def remove():
    with _manage_lock():
        if not owned():
            sys.exit("没有匹配当前项目的按需启动项，未改动其他文件。")
        if ctl("print", JOB, check=False) == 0:
            ctl("bootout", JOB)
        PLIST.unlink()
        for path in (RECEIPTS, CHECK / "test.json"):
            path.unlink(missing_ok=True)
    (HOME / "dispatch.lock").unlink(missing_ok=True)
    for path in (CHECK, HOME):
        if path.exists() and not any(path.iterdir()):
            path.rmdir()
    print("按需启动项已移除。插件可在 Kettu 市场停用或卸载。")


def main(command):
    os.umask(0o077)
    if os.getuid() == 0 or any(p.is_symlink() for p in (HOME, CHECK, PLIST, PLIST.parent)):
        sys.exit("请使用当前登录账号，并检查安装目录。")
    if command in ("stage", "install") and not PLIST.exists():
        stage()
        if command == "stage":
            return
    info = owned_info()
    if not info:
        sys.exit("没有匹配当前项目的按需启动项，未改动其他文件。")
    if command == "remove":
        return remove()
    if command == "reload":
        return reload_job()
    version, key, _ = info
    folder, record = relay.plugin_info()
    if folder.name != key:
        sys.exit("插件 ID 已变更，请移除旧的按需启动项后重新安装。")
    if version != "v2" and command != "status":
        sys.exit("检测到旧版启动项，请先运行 island_setup.py reload 升级。")
    if ctl("print", JOB, check=False):
        sys.exit("按需启动项未加载。请检查系统后台项目。")
    if command == "status":
        state = relay.normalize_state(relay.read_json(RECEIPTS))
        kinds = record.get("channelKinds", {}).get("island", [])
        print("已开启" if state["since"] else "仅测试", kinds)
        print("本地测试", bool(state.get("localTest")), "插件测试", bool(state.get("pluginTest")),
              "真实转发回执", bool(state.get("lastSent")))
        print("启动项版本", version, "远程待审批", relay.remote_enabled(record, kinds),
              "活动停滞分钟", relay.stuck_minutes(record))
        if version != "v2":
            print("提示：检测到旧版启动项，运行 reload 可升级以启用快照与定时补偿。")
    if command in ("test", "install"):
        probe()
    if command in ("enable", "install"):
        enable()


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("install", "stage", "reload", "test", "enable", "status", "remove"):
        sys.exit("island_setup.py install | stage | reload | test | enable | status | remove")
    try:
        main(sys.argv[1])
    except RuntimeError as err:
        sys.exit(str(err))
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError):
        sys.exit("操作未完成，请检查本机插件、安装路径和启动项状态。")
