"""构建本机转发器。默认只新建，--upgrade 验签后原子交换并保留上一版。"""
import argparse
import ctypes
import fcntl
import os
import plistlib
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path


ROOT = Path(__file__).resolve().parent
NAME = "Kettu 通知转发"
IDENTIFIER = "local.kettu-kitty-bridge.sender"
KETTU = Path("/Applications/Kettu.app")
EXECUTABLE = "KettuNotifier"
VERSION = "2.0.1"
METADATA = {
    "CFBundleName": NAME, "CFBundleDisplayName": NAME,
    "CFBundleExecutable": EXECUTABLE, "CFBundleIdentifier": IDENTIFIER,
    "CFBundleVersion": "3", "CFBundleShortVersionString": VERSION,
    "CFBundlePackageType": "APPL", "CFBundleIconFile": "icon.icns",
    "LSUIElement": True, "LSBackgroundOnly": True,
    "CFBundleURLTypes": [{
        "CFBundleURLName": IDENTIFIER + ".session",
        "CFBundleTypeRole": "Viewer",
        "CFBundleURLSchemes": ["kettukittyisland"],
    }],
}


def _compile(bundle):
    source = KETTU / "Contents"
    if (KETTU.resolve() != KETTU or
            plistlib.loads((source / "Info.plist").read_bytes()).get("CFBundleIdentifier") != "sh.kettu.app"):
        raise SystemExit("未找到指定的 Kettu 应用。")
    contents = bundle / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir()
    (contents / "Info.plist").write_bytes(plistlib.dumps(METADATA))
    # Kitty 核对基础名称与文件名一致后，才读取本地化的跳转按钮名称。
    for language in ("zh-Hans", "en"):
        folder = contents / "Resources" / (language + ".lproj")
        folder.mkdir()
        (folder / "InfoPlist.strings").write_bytes(plistlib.dumps({"CFBundleDisplayName": "Kettu"}))
    shutil.copyfile(source / "Resources/icon.icns", contents / "Resources/icon.icns")
    subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", "-swift-version", "6",
                    "-target", f"{os.uname().machine}-apple-macosx15.0",
                    str(ROOT / "sender.swift"), "-o", str(contents / "MacOS" / EXECUTABLE)],
                   check=True)
    subprocess.run(["/usr/bin/codesign", "--sign", "-", str(bundle)], check=True)


def _verify(bundle, *, new):
    contents = bundle / "Contents"
    binary = contents / "MacOS" / EXECUTABLE
    icon = contents / "Resources/icon.icns"
    if (bundle.is_symlink() or not bundle.is_dir() or bundle.stat().st_uid != os.getuid()
            or any(p.is_symlink() for p in bundle.rglob("*"))
            or not binary.is_file() or not os.access(binary, os.X_OK)
            or not icon.is_file() or not icon.stat().st_size):
        raise SystemExit("转发器结构异常，拒绝替换。")
    info = plistlib.loads((contents / "Info.plist").read_bytes())
    if (any(info.get(key) != METADATA[key] for key in (
            "CFBundleIdentifier", "CFBundleExecutable", "CFBundlePackageType", "CFBundleName"))
            or info.get("CFBundleShortVersionString") not in ("1.0", "2.0.0", VERSION)
            or (new and info != METADATA)):
        raise SystemExit("转发器身份或版本不匹配，拒绝替换。")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle)], check=True)


@contextmanager
def _locked(bundle):
    fd = os.open(bundle, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("转发器正在使用中，未替换。") from None
        yield os.fstat(fd)
    finally:
        os.close(fd)


def _rename(source, target, *, swap):
    # Darwin <sys/stdio.h>：RENAME_SWAP / RENAME_EXCL。文件系统不支持就失败，不先删后写。
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    if rename(os.fsencode(source), os.fsencode(target), 0x2 if swap else 0x4):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def _exchange(candidate, target, *, new, original):
    with _locked(target) as current, _locked(candidate) as replacement:
        if not os.path.samestat(current, original):
            raise SystemExit("构建期间目标已改变，未替换。")
        _verify(target, new=False)
        _verify(candidate, new=new)
        # 1.0 没有目录锁，另查可执行文件是否仍在使用。只取 PID，不读取参数。
        users = subprocess.run(["/usr/sbin/lsof", "-nP", "-t", str(
            target / "Contents/MacOS" / EXECUTABLE)], capture_output=True)
        if users.returncode != 1 or users.stdout or users.stderr:
            raise SystemExit("无法确认转发器空闲，未替换。")
        if (not os.path.samestat(current, target.lstat())
                or not os.path.samestat(replacement, candidate.lstat())):
            raise SystemExit("转发器路径已改变，未替换。")
        _rename(candidate, target, swap=True)
        try:
            _verify(target, new=new)
        except BaseException:
            _rename(candidate, target, swap=True)
            raise


def build(upgrade=False):
    target = ROOT / (NAME + ".app")
    if target.is_symlink() or (target.exists() and not upgrade):
        raise SystemExit(f"目标已存在，未覆盖：{target}")
    if upgrade:
        if not target.is_dir():
            raise SystemExit("缺少已有转发器，请先执行默认构建。")
        original = target.lstat()
        _verify(target, new=False)
    work = Path(tempfile.mkdtemp(prefix=".sender-", dir=ROOT))
    candidate = work / target.name
    backup = work / "previous"
    staged = None
    try:
        _compile(candidate)
        if upgrade:
            # 脱掉 .app 后缀，避免备份成为第二个 URL 处理程序。
            staged = candidate.lstat()
            candidate.rename(backup)
            _exchange(backup, target, new=True, original=original)
            print(f"已保留原版，可用 --rollback {work.name} 换回。")
        else:
            _verify(candidate, new=True)
            _rename(candidate, target, swap=False)
    finally:
        # 一旦开始交换，即使回滚本身失败也不能删除可能装有原版的目录。
        if staged is None or not backup.exists() or os.path.samestat(staged, backup.lstat()):
            shutil.rmtree(work)
    print(target)


def rollback(folder):
    work = ROOT / folder
    if (not folder.startswith(".sender-") or Path(folder).name != folder
            or work.is_symlink() or work.stat().st_uid != os.getuid()):
        raise SystemExit("请指定升级时保留的备份目录名。")
    target = ROOT / (NAME + ".app")
    _exchange(work / "previous", target, new=False, original=target.lstat())
    print("已换回备份，替换前的版本保留在同一目录。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--upgrade", action="store_true", help="升级本目录已有的转发器")
    actions.add_argument("--rollback", metavar="DIR", help="从本目录的指定备份换回转发器")
    options = parser.parse_args()
    if options.rollback is not None:
        rollback(options.rollback)
    else:
        build(options.upgrade)
