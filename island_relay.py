"""Bounded dispatch per plugin storage or island snapshot change. No Kettu state is modified."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))  # python3 -IB excludes the project directory
import bridge
import island_live

HOME = Path.home() / "Library/Application Support/KettuKittyIsland"
KETTU = bridge.STATE.parent
PLUGIN = "kitty-island"
KEY = "islandQueueV1"
SCHEMA_VERSION = 2
KINDS = {"permission": "waiting", "turnEnded": "end_turn", "error": "failed",
         "routines": "routine", "planLimits": "quota", "test": "test"}
ACTIVITY_SETTINGS = {"progress": "planProgress", "agentsWaiting": "backgroundAgents",
                     "agentsDone": "backgroundAgents", "modelWait": "modelWait"}
TTL = 90_000
SLEEP_GAP_MS = 150_000
REMOTE_PAUSED_TTL = 86_400_000
RECONNECT_GRACE_MS = 120_000
PROC_START_TOLERANCE_MS = 1_000
PROC_REUSE_DRIFT_MS = 5_000
MAX_REMOTE_TRACK = 128
MAX_TOOL_TRACK = 64
MAX_SNAP_SENDS = 4
MAX_RECEIPTS_BYTES = 200_000
TOOL_PHASES = frozenset({"execute", "read", "search", "fetch", "edit", "compact"})
GENERIC_ACTIVITIES = frozenset({"", "thinking", "writing", "working", "running routine", "starting"})
VALID_STUCK_MINUTES = frozenset({"0", "3", "5", "10", "15"})
WAITING_LABELS = {
    "question": "等待回答问题",
    "plan": "等待审批计划",
    "origin": "等待浏览器权限",
    "app": "等待应用权限",
    "file_access": "等待文件访问权限",
    "setup": "等待完成配置",
    "decision": "等待做出决策",
    "step": "等待工作流步骤操作",
    "elicitation": "等待填写表单",
    "sign_in": "需要重新登录",
}


def millis():
    return time.time_ns() // 1_000_000


def snapshot_path():
    return KETTU / "state/island-snapshot.json"


def running_path():
    return KETTU / "state/running-sessions.json"


def _digest(*parts, size=16):
    raw = "\x00".join(str(p) for p in parts).encode("utf-8", errors="replace")
    return hashlib.sha256(raw).hexdigest()[:size]


def read_json(path, limit=262144):
    if path.parent.is_symlink():
        raise ValueError("unexpected directory")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_size > limit:
            raise ValueError("unexpected file")
        obj = json.loads(stream.read(limit + 1))
    if not isinstance(obj, dict):
        raise ValueError("unexpected format")
    return obj


def _prune_expired_paused(obj, now):
    """Evict ONLY expired paused entries; never evict active or recent paused dedup entries."""
    remote = obj.get("remoteWaiting")
    if isinstance(remote, dict):
        for key in list(remote):
            entry = remote[key]
            if isinstance(entry, dict) and entry.get("status") == "paused" and now - entry.get("at", 0) > REMOTE_PAUSED_TTL:
                remote.pop(key, None)
    watch = obj.get("toolWatch")
    if isinstance(watch, dict):
        for key in list(watch):
            entry = watch[key]
            if isinstance(entry, dict) and entry.get("paused") and now - entry.get("pausedAt", 0) > REMOTE_PAUSED_TTL:
                watch.pop(key, None)


def save(path, obj):
    _prune_expired_paused(obj, millis())
    payload = json.dumps(obj, separators=(",", ":"))
    if len(payload.encode("utf-8")) > MAX_RECEIPTS_BYTES:
        for bucket in ("seen", "failed", "queueDispatching"):
            table = obj.get(bucket)
            if isinstance(table, dict) and len(table) > 32:
                for key in list(table.keys())[:-32]:
                    table.pop(key, None)
        payload = json.dumps(obj, separators=(",", ":"))
        if len(payload.encode("utf-8")) > MAX_RECEIPTS_BYTES:
            raise ValueError("receipts exceed size limit")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def normalize_state(state):
    """Migrate v1 receipts.json in memory while preserving prior fields and future schema versions."""
    cur_ver = state.get("schemaVersion")
    if type(cur_ver) is not int or cur_ver < SCHEMA_VERSION:
        state["schemaVersion"] = SCHEMA_VERSION
    if type(state.get("since")) is not int:
        state["since"] = 0
    if not isinstance(state.get("seen"), dict):
        state["seen"] = {}
    if not isinstance(state.get("failed"), dict):
        state["failed"] = {}
    if not isinstance(state.get("queueDispatching"), dict):
        state["queueDispatching"] = {}
    if not isinstance(state.get("remoteWaiting"), dict):
        state["remoteWaiting"] = {}
    if not isinstance(state.get("remoteBaselineReady"), bool):
        state["remoteBaselineReady"] = False
    if not isinstance(state.get("remoteCapacityDegraded"), bool):
        state["remoteCapacityDegraded"] = False
    if not isinstance(state.get("toolWatch"), dict):
        state["toolWatch"] = {}
    if type(state.get("lastSnapCheck")) is not int:
        state["lastSnapCheck"] = 0
    if "lastStuckMinutes" not in state or (state["lastStuckMinutes"] is not None and type(state["lastStuckMinutes"]) is not int):
        state["lastStuckMinutes"] = None
    if not isinstance(state.get("kettuProc"), dict):
        state["kettuProc"] = None
    if not isinstance(state.get("kettuOffline"), bool):
        state["kettuOffline"] = False
    return state


def plugin_record():
    """Validate and return the local project plugin entry regardless of enabled state."""
    registry = read_json(KETTU / "state/kettu-plugins.json", 8 * 1024 * 1024)
    for key, r in registry["plugins"].items():
        source = r.get("source", {})
        if (re.fullmatch(r"p[0-9a-f]{12}", key)
                and r.get("contents", {}).get("name") == PLUGIN
                and source.get("kind") == "local"
                and source.get("path") == str(ROOT / PLUGIN)):
            folder = KETTU / "marketplace/kettu-plugins" / key
            if folder.is_symlink() or folder.resolve() != folder or not folder.is_dir():
                raise ValueError("unexpected plugin location")
            return folder, r
    raise ValueError("local plugin missing or disabled")


def plugin_info():
    folder, r = plugin_record()
    if r.get("enabled", True) is not True:
        raise ValueError("local plugin missing or disabled")
    return folder, r


def _setting_def(plugin, key):
    settings = plugin.get("contents", {}).get("settings")
    if not isinstance(settings, list):
        return None
    for item in settings:
        if isinstance(item, dict) and item.get("key") == key:
            return item
    return None


def remote_enabled(plugin, kinds):
    defn = _setting_def(plugin, "remoteWaiting")
    if not defn or "permission" not in kinds:
        return False
    prefs = plugin.get("values") or {}
    val = prefs.get("remoteWaiting", defn.get("default", True))
    return val is True


def stuck_minutes(plugin):
    defn = _setting_def(plugin, "stuckMinutes")
    if not defn:
        return 0
    prefs = plugin.get("values") or {}
    raw = prefs.get("stuckMinutes", defn.get("default", "0"))
    if isinstance(raw, str) and raw in VALID_STUCK_MINUTES:
        return int(raw)
    return 0


def _enabled(plugin, key):
    setting = _setting_def(plugin, key)
    return bool(setting) and (plugin.get("values") or {}).get(key, setting.get("default")) is True


def _overview(now):
    try:
        doc, _ = _snapshot_data()
    except (OSError, ValueError, RecursionError):
        return ""
    updated = doc.get("updatedAt")
    summary = doc.get("summary")
    if (type(updated) is not int or not 0 <= now - updated <= 15_000
            or not isinstance(summary, dict)):
        return ""
    counts = [summary.get(key) for key in ("running", "waiting", "unread")]
    if any(type(n) is not int or not 0 <= n <= 99999 for n in counts) or not any(counts):
        return ""
    if not _snapshot_belongs_to_proc(kettu_process(), updated, now):
        return ""
    return f"{counts[0]} 运行中 · {counts[1]} 待处理 · {counts[2]} 未读"


def _completion_body(row, plugin, body, now):
    details = []
    duration = row.get("durationMs")
    if (_enabled(plugin, "completionDuration") and type(duration) is int
            and 0 < duration <= 7 * 86_400_000):
        minutes, seconds = divmod(max(1, duration // 1000), 60)
        details.append(f"耗时 {minutes}分{seconds}秒" if minutes else f"耗时 {seconds}秒")
    files = row.get("changedFiles")
    if _enabled(plugin, "fileStats") and type(files) is int and 0 <= files <= 99999:
        details.append(f"改动 {files} 个文件")
    model = row.get("model")
    if (_enabled(plugin, "showModel") and isinstance(model, str) and len(model) <= 80
            and not re.search(r"[\ud800-\udfff]", model)):
        details.append(bridge.preview(model, 32))
    if _enabled(plugin, "sessionOverview") and "title" in row:
        details.append(_overview(now))
    return " · ".join(filter(None, [*details, body]))


def decode(row, now, since, plugin):
    if not isinstance(row, dict):
        return
    kinds = plugin.get("channelKinds", {}).get("island", [])
    prefs = plugin.get("values") or {}
    key, at, kind = (row.get(k) for k in ("id", "at", "kind"))
    if (not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key)
            or type(at) is not int or not now - TTL < at <= now
            or not isinstance(kind, str) or type(row.get("sound")) is not bool):
        return
    activity = kind in ACTIVITY_SETTINGS
    channel = "turnEnded" if activity else kind
    if channel not in KINDS or (kind != "test" and (not since or at < since or channel not in kinds)):
        return
    if any(not isinstance(v, str) or len(v) > 128 or re.search(r"[\ud800-\udfff]", v)
           for v in (row.get("title", ""), row.get("body", ""))):
        return
    name = body = ""
    if activity:
        if (prefs.get("preview", True) is not True or not _enabled(plugin, ACTIVITY_SETTINGS[kind])
                or now - at > 15_000):
            return
        name = bridge.preview(row.get("title"), 22)
        body = bridge.preview(row.get("body"), 56)
        return key, bridge.Notice(kind, name, body), False
    if kind == "test":
        name, body = "Kitty 刘海岛", "插件转发测试，点击返回 Kettu"
    elif prefs.get("preview") is not False:
        if kind == "planLimits":
            name = bridge.quota_title(row.get("title", ""), 42)
            body = bridge.quota_body(row.get("body", ""), 72)
        else:
            # Kettu already appends a completion label in some locales.
            title = re.sub(r"\s*[·•]\s*(已完成|completed|done)\s*$", "", row.get("title", ""), flags=re.I)
            name = bridge.preview(title, 22)
            if kind in ("turnEnded", "routines"):
                body = bridge.preview(row.get("body"), 56)
            if kind == "turnEnded":
                body = _completion_body(row, plugin, body, now)
    sid = row.get("sessionId")
    if not (kind == "turnEnded" and prefs.get("preview", True) is True
            and _enabled(plugin, "sessionLinks") and island_live.valid_id(sid) and island_live.supported()):
        sid = ""
    return key, bridge.Notice(KINDS[kind], name, body, sid), row["sound"] and prefs.get("sound") is not False


def queue(path):
    try:
        rows = read_json(path).get(KEY, [])
    except FileNotFoundError:
        return []
    return rows[-32:] if isinstance(rows, list) else []


def _parse_etime_ms(raw):
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", raw.strip())
    if not m:
        return None
    days, hours, mins, secs = (int(x or 0) for x in m.groups())
    return (((days * 24 + hours) * 60 + mins) * 60 + secs) * 1000


def kettu_process():
    """Return current-user Kettu main process {'pid', 'start'} or None. Immune to pgrep ancestor exclusion."""
    try:
        out = subprocess.check_output(
            ["/bin/ps", "-u", str(os.getuid()), "-o", "pid=,etime=,comm="],
            stderr=subprocess.DEVNULL, text=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    now = millis()
    matches = []
    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) != 3 or not parts[0].isdigit():
            continue
        comm = parts[2].strip()
        if Path(comm).name != "Kettu":
            continue
        elapsed = _parse_etime_ms(parts[1])
        if elapsed is None:
            continue
        matches.append((int(parts[0]), now - elapsed))
    if not matches:
        return None
    pid, start = min(matches, key=lambda item: (item[1], item[0]))
    return {"pid": pid, "start": start}


def _resolve_proc(is_alive):
    res = is_alive() if is_alive is not None else kettu_process()
    if res is False or res is None:
        return None
    if res is True:
        return {"pid": 1, "start": 0}
    if isinstance(res, dict) and type(res.get("pid")) is int and type(res.get("start")) is int:
        return {"pid": res["pid"], "start": res["start"]}
    return None


def _same_proc(prev, cur):
    if not isinstance(prev, dict) or not isinstance(cur, dict):
        return False
    if prev.get("pid") != cur.get("pid"):
        return False
    p_start, c_start = prev.get("start"), cur.get("start")
    if type(p_start) is not int or type(c_start) is not int:
        return False
    return abs(p_start - c_start) <= PROC_REUSE_DRIFT_MS


def _snapshot_belongs_to_proc(proc, snap_updated, now):
    """Unified snapshot generation check used across baseline, processing, and pre-deliver recheck."""
    if not proc or type(snap_updated) is not int or snap_updated > now + 60_000:
        return False
    if proc["start"] > 0 and snap_updated < proc["start"] - PROC_START_TOLERANCE_MS:
        return False
    return True


def _running_state():
    try:
        doc = read_json(running_path(), 524288)
    except FileNotFoundError:
        return None
    if doc.get("version") != 1:
        return None
    if doc.get("gracefulShutdown") is True:
        return {"gracefulShutdown": True, "updatedAt": 0, "ids": set()}
    sessions = doc.get("sessions")
    ids = {s.get("sessionId") for s in sessions if isinstance(s, dict) and isinstance(s.get("sessionId"), str)} if isinstance(sessions, list) else set()
    updated = doc.get("updatedAt") if type(doc.get("updatedAt")) is int else 0
    return {"gracefulShutdown": False, "updatedAt": updated, "ids": ids}


def _snapshot_stat():
    try:
        s = snapshot_path().stat()
        return (s.st_ino, s.st_mtime_ns, s.st_size)
    except OSError:
        return None


def _snapshot_data():
    doc = read_json(snapshot_path(), 524288)
    if (doc.get("version") != 1
            or not isinstance(doc.get("hosts"), list)
            or not isinstance(doc.get("activeSessions"), list)):
        raise ValueError("invalid snapshot")
    hosts = {}
    for host in doc["hosts"]:
        if not isinstance(host, dict):
            continue
        hid = host.get("id")
        if not isinstance(hid, str) or not hid or hid in hosts:
            continue
        hosts[hid] = {
            "online": host.get("online") is True,
            "name": host.get("name") if isinstance(host.get("name"), str) else "",
            "running": host.get("running") if type(host.get("running")) is int else 0,
            "waiting": host.get("waiting") if type(host.get("waiting")) is int else 0,
            "unread": host.get("unread") if type(host.get("unread")) is int else 0,
        }
    return doc, hosts


def _remote_notice(session, host_name, show_preview):
    is_signin = session.get("status") == "sign_in" or session.get("waitingKind") == "sign_in"
    event = "remote_signin" if is_signin else "remote_waiting"
    if not show_preview:
        return bridge.Notice(event, "远程主机")
    host = bridge.preview(host_name or session.get("hostName") or "", 18)
    name = f"远程 · {host}" if host else "远程主机"
    proj = bridge.preview(session.get("project") or "", 20)
    kind = session.get("waitingKind") if isinstance(session.get("waitingKind"), str) else ""
    detail = WAITING_LABELS.get(kind) or bridge.preview(session.get("activity") or "", 28)
    parts = [p for p in (proj, detail) if p]
    return bridge.Notice(event, name, " · ".join(parts))


def _stuck_notice(session, host_name, minutes, show_preview):
    is_remote = session.get("hostId") != "local"
    if not show_preview:
        return bridge.Notice("stuck", "远程主机" if is_remote else "",
                             f"当前活动已持续约 {minutes} 分钟无变化，建议检查进度")
    proj = bridge.preview(session.get("project") or "", 20)
    act = bridge.preview(session.get("activity") or "", 28)
    if is_remote:
        host = bridge.preview(host_name or session.get("hostName") or "", 16)
        name = f"远程 · {host}" if host else "远程主机"
        body_head = f"{proj} · {act}" if (proj and act) else (proj or act)
    else:
        name = proj
        body_head = act
    body = f"{body_head} 已持续约 {minutes} 分钟，建议检查进度" if body_head else f"当前活动已持续约 {minutes} 分钟无变化，建议检查进度"
    return bridge.Notice("stuck", name, body)


def _pause_remote(remote_map, now, host_hashes=None):
    changed = False
    for key in list(remote_map):
        entry = remote_map[key]
        if not isinstance(entry, dict):
            remote_map.pop(key, None)
            changed = True
            continue
        if host_hashes is not None and entry.get("host") not in host_hashes:
            continue
        if entry.get("status") == "dispatching":
            entry["status"] = "uncertain"
            changed = True
        if entry.get("status") != "paused":
            entry["prev"] = entry.get("status", "alerted")
            entry["status"] = "paused"
            entry.pop("missSnap", None)
            entry.pop("missSince", None)
            entry["at"] = now
            changed = True
        elif now - entry.get("at", 0) > REMOTE_PAUSED_TTL:
            remote_map.pop(key, None)
            changed = True
    return changed


def _pause_tool_watch(watch, now):
    changed = False
    for key in list(watch):
        entry = watch[key]
        if not isinstance(entry, dict):
            watch.pop(key, None)
            changed = True
            continue
        if entry.get("status") == "dispatching":
            entry["status"] = "uncertain"
            changed = True
        if not entry.get("paused"):
            entry["paused"] = True
            entry["pausedAt"] = now
            entry.pop("missSnap", None)
            entry.pop("missSince", None)
            changed = True
        elif now - entry.get("pausedAt", 0) > REMOTE_PAUSED_TTL:
            watch.pop(key, None)
            changed = True
    return changed


def _canonical_plan(plan):
    if (isinstance(plan, dict)
            and type(plan.get("done")) is int
            and type(plan.get("total")) is int):
        return f"{plan['done']}/{plan['total']}"
    return ""


def _tool_signature(session):
    started = session.get("startedAt") if type(session.get("startedAt")) is int else 0
    return _digest(started, session["phase"], session["activity"].strip(), _canonical_plan(session.get("plan")))


def _extract_remote_waiting(doc, online_hosts):
    waiting_now = {}
    running_keys = set()
    for s in doc["activeSessions"]:
        if not isinstance(s, dict):
            continue
        hid = s.get("hostId")
        sid = s.get("sessionId")
        if (not isinstance(hid, str) or hid == "local" or hid not in online_hosts
                or not isinstance(sid, str) or not sid):
            continue
        skey = _digest(hid, sid)
        if s.get("waitingForUser") is True or s.get("status") in ("waiting", "sign_in"):
            if skey not in waiting_now:
                waiting_now[skey] = (hid, s)
        elif s.get("status") in ("running", "starting"):
            running_keys.add(skey)
    return waiting_now, running_keys


def _has_remote_slot(remote_map, now):
    """Only evict EXPIRED paused entries; never evict active or recent paused entries."""
    for key in list(remote_map):
        entry = remote_map[key]
        if isinstance(entry, dict) and entry.get("status") == "paused" and now - entry.get("at", 0) > REMOTE_PAUSED_TTL:
            remote_map.pop(key, None)
    return len(remote_map) < MAX_REMOTE_TRACK


def clear_snapshot_state(state):
    """Clear live snapshot tracking when plugin is disabled."""
    changed = False
    for key, empty in (("remoteBaselineReady", False), ("remoteCapacityDegraded", False),
                       ("remoteWaiting", {}), ("toolWatch", {}), ("lastSnapCheck", 0)):
        if state.get(key) != empty:
            state[key] = empty
            changed = True
    return changed


def seed_remote_baseline(state, *, is_alive=None):
    """Seed current remote waiting sessions as baseline on explicit enable/reload."""
    normalize_state(state)
    proc = _resolve_proc(is_alive)
    if not proc:
        return False
    try:
        running = _running_state()
        if running and running.get("gracefulShutdown"):
            return False
        doc, hosts = _snapshot_data()
    except (FileNotFoundError, OSError, ValueError):
        return False
    now = millis()
    if not _snapshot_belongs_to_proc(proc, doc.get("updatedAt"), now):
        return False
    online_hosts = {hid: info for hid, info in hosts.items() if info["online"]}
    waiting_now, _ = _extract_remote_waiting(doc, online_hosts)
    remote_map = state["remoteWaiting"]
    remote_map.clear()
    degraded = False
    for skey, (hid, _) in waiting_now.items():
        if len(remote_map) >= MAX_REMOTE_TRACK:
            degraded = True
            break
        remote_map[skey] = {"status": "baseline", "host": _digest(hid), "at": now, "attempts": 0}
    state["remoteBaselineReady"] = True
    state["remoteCapacityDegraded"] = degraded
    state["kettuProc"] = proc
    state["kettuOffline"] = False
    return True


def _refresh_latest_snap(base_stat, latest_snap, proc):
    """Reload latest snapshot when file changed relative to immutable base_stat."""
    cur_stat = _snapshot_stat()
    if cur_stat == base_stat:
        return True, latest_snap[1], latest_snap[2]
    if cur_stat != latest_snap[0]:
        try:
            new_doc, new_hosts = _snapshot_data()
        except (FileNotFoundError, OSError, ValueError):
            latest_snap[0] = cur_stat
            latest_snap[1] = None
            latest_snap[2] = None
            return False, None, None
        latest_snap[0] = cur_stat
        latest_snap[1] = new_doc
        latest_snap[2] = new_hosts
    if latest_snap[1] is None or not _snapshot_belongs_to_proc(proc, latest_snap[1].get("updatedAt"), millis()):
        return False, None, None
    return True, latest_snap[1], latest_snap[2]


def _recheck_remote_still_waiting(base_stat, latest_snap, proc, hid, skey):
    cur_stat = _snapshot_stat()
    if cur_stat == base_stat:
        return True, None
    ok, doc, hosts = _refresh_latest_snap(base_stat, latest_snap, proc)
    if not ok:
        return False, None
    online_hosts = {h: info for h, info in hosts.items() if info["online"]}
    if hid not in online_hosts:
        return False, None
    waiting_now, _ = _extract_remote_waiting(doc, online_hosts)
    if skey not in waiting_now:
        return False, None
    return True, (waiting_now[skey][1], online_hosts[hid]["name"])


def _recheck_tool_still_active(base_stat, latest_snap, proc, hid, skey, sig):
    cur_stat = _snapshot_stat()
    if cur_stat == base_stat:
        return True
    ok, doc, hosts = _refresh_latest_snap(base_stat, latest_snap, proc)
    if not ok or not hosts.get(hid, {}).get("online"):
        return False
    for s in doc["activeSessions"]:
        if not isinstance(s, dict):
            continue
        if s.get("hostId") != hid or _digest(hid, s.get("sessionId")) != skey:
            continue
        if (s.get("status") == "running" and s.get("waitingForUser") is False
                and isinstance(s.get("phase"), str) and s.get("phase") in TOOL_PHASES
                and isinstance(s.get("activity"), str)
                and s["activity"].strip().lower() not in GENERIC_ACTIVITIES
                and _tool_signature(s) == sig):
            return True
    return False


def process_snapshot(folder, state, deliver, deadline, *, is_alive=None):
    """Evaluate island-snapshot.json independently of the plugin queue.

    Returns (failed, delivered_any). Snapshot input errors never fail plugin queue delivery,
    whereas receipt persistence errors propagate as failed=True and halt further sends.
    """
    if not state.get("since"):
        return False, False
    receipts = HOME / "receipts.json"
    current, plugin = plugin_info()
    if current != folder:
        raise ValueError("changed plugin")
    kinds = plugin.get("channelKinds", {}).get("island", [])
    use_remote = remote_enabled(plugin, kinds)
    stuck_min = stuck_minutes(plugin)
    changed = False

    # Promote any crashed mid-flight 'dispatching' markers to 'uncertain' immediately.
    for entry in state["remoteWaiting"].values():
        if isinstance(entry, dict) and entry.get("status") == "dispatching":
            entry["status"] = "uncertain"
            changed = True
    for entry in state["toolWatch"].values():
        if isinstance(entry, dict) and entry.get("status") == "dispatching":
            entry["status"] = "uncertain"
            changed = True

    if not use_remote:
        if state["remoteBaselineReady"] or state["remoteWaiting"] or state["remoteCapacityDegraded"]:
            state["remoteBaselineReady"] = False
            state["remoteCapacityDegraded"] = False
            state["remoteWaiting"] = {}
            changed = True
    if stuck_min <= 0:
        if state["toolWatch"] or state["lastStuckMinutes"] not in (None, 0):
            state["toolWatch"] = {}
            state["lastStuckMinutes"] = 0
            state["lastSnapCheck"] = 0
            changed = True
    if not use_remote and stuck_min <= 0:
        if changed:
            save(receipts, state)
        return False, False

    now = millis()
    proc = _resolve_proc(is_alive)
    running = None
    try:
        running = _running_state()
    except (OSError, ValueError):
        running = None
    if not proc or (running and running.get("gracefulShutdown")):
        if state["toolWatch"]:
            state["toolWatch"] = {}
            changed = True
        if state["lastSnapCheck"] != 0:
            state["lastSnapCheck"] = 0
            changed = True
        if _pause_remote(state["remoteWaiting"], now):
            changed = True
        if not state["kettuOffline"]:
            state["kettuOffline"] = True
            changed = True
        if changed:
            save(receipts, state)
        return False, False

    prev_proc = state.get("kettuProc")
    restarted = state.get("kettuOffline", False) or (prev_proc is not None and not _same_proc(prev_proc, proc))
    if restarted and state["toolWatch"]:
        state["toolWatch"] = {}
        state["lastSnapCheck"] = 0
        changed = True

    base_stat = _snapshot_stat()
    try:
        doc, hosts = _snapshot_data()
    except (FileNotFoundError, OSError, ValueError):
        if changed:
            save(receipts, state)
        return False, False

    snap_updated = doc.get("updatedAt")
    # Unified generation check: rejects stale snapshots on first run, restart, and PID reuse.
    if not _snapshot_belongs_to_proc(proc, snap_updated, now):
        if state["toolWatch"]:
            state["toolWatch"] = {}
            state["lastSnapCheck"] = 0
            changed = True
        if _pause_remote(state["remoteWaiting"], now):
            changed = True
        if changed:
            save(receipts, state)
        return False, False

    if not _same_proc(prev_proc, proc):
        state["kettuProc"] = proc
        changed = True
    if state["kettuOffline"]:
        state["kettuOffline"] = False
        changed = True

    online_hosts = {hid: info for hid, info in hosts.items() if info["online"]}
    if not online_hosts:
        if _pause_tool_watch(state["toolWatch"], now):
            changed = True
        if state["lastSnapCheck"] != 0:
            state["lastSnapCheck"] = 0
            changed = True
        if _pause_remote(state["remoteWaiting"], now):
            changed = True
        if changed:
            save(receipts, state)
        return False, False

    latest_snap = [base_stat, doc, hosts]
    sends = 0
    delivered_any = False
    retryable_fail = False
    sessions = doc["activeSessions"]

    # 1. Remote host waiting / sign-in state machine.
    if use_remote:
        remote_map = state["remoteWaiting"]
        waiting_now, running_keys = _extract_remote_waiting(doc, online_hosts)

        if not state["remoteBaselineReady"]:
            degraded = False
            for skey, (hid, _) in waiting_now.items():
                if not _has_remote_slot(remote_map, now):
                    degraded = True
                    break
                remote_map[skey] = {"status": "baseline", "host": _digest(hid), "at": now, "attempts": 0}
            state["remoteBaselineReady"] = True
            state["remoteCapacityDegraded"] = degraded
            changed = True
        else:
            online_by_hkey = {_digest(hid): info for hid, info in online_hosts.items()}
            for skey in list(remote_map):
                entry = remote_map[skey]
                if not isinstance(entry, dict):
                    remote_map.pop(skey, None)
                    changed = True
                    continue
                if skey in waiting_now:
                    if entry.get("status") == "paused":
                        entry["status"] = entry.pop("prev", "alerted")
                        entry.pop("missSnap", None)
                        entry.pop("missSince", None)
                        entry["at"] = now
                        changed = True
                    elif now - entry.get("at", 0) >= 600_000:
                        entry["at"] = now
                        changed = True
                elif entry.get("host") in online_by_hkey:
                    host_info = online_by_hkey[entry["host"]]
                    host_empty = host_info["running"] == 0 and host_info["waiting"] == 0 and host_info["unread"] == 0
                    # Anti-flap grace keyed by snapshot updatedAt: repeated reads of the same empty snapshot never consume grace.
                    if skey not in running_keys and entry.get("status") == "paused" and host_empty:
                        miss_snap = entry.get("missSnap")
                        miss_since = entry.get("missSince")
                        if miss_snap is None:
                            entry["missSnap"] = snap_updated
                            entry["missSince"] = now
                            changed = True
                            continue
                        if snap_updated == miss_snap and type(miss_since) is int and now - miss_since < RECONNECT_GRACE_MS:
                            continue
                    remote_map.pop(skey, None)
                    changed = True
                else:
                    if entry.get("status") != "paused":
                        entry["prev"] = entry.get("status", "alerted")
                        entry["status"] = "paused"
                        entry.pop("missSnap", None)
                        entry.pop("missSince", None)
                        entry["at"] = now
                        changed = True
                    elif now - entry.get("at", 0) > REMOTE_PAUSED_TTL:
                        remote_map.pop(skey, None)
                        changed = True

            if state["remoteCapacityDegraded"]:
                still_full = False
                for skey, (hid, _) in waiting_now.items():
                    if skey in remote_map:
                        continue
                    if not _has_remote_slot(remote_map, now):
                        still_full = True
                        break
                    remote_map[skey] = {"status": "baseline", "host": _digest(hid), "at": now, "attempts": 0}
                    changed = True
                if not still_full:
                    state["remoteCapacityDegraded"] = False
                    changed = True

            for skey, (hid, s) in waiting_now.items():
                if sends >= MAX_SNAP_SENDS or time.monotonic() >= deadline:
                    break
                entry = remote_map.get(skey)
                if entry and entry.get("status") in ("baseline", "alerted", "uncertain", "failed"):
                    continue
                attempts = entry.get("attempts", 0) if entry else 0
                if attempts >= 3:
                    continue
                if skey not in remote_map and not _has_remote_slot(remote_map, now):
                    if not state["remoteCapacityDegraded"]:
                        state["remoteCapacityDegraded"] = True
                        changed = True
                    break
                current, plugin = plugin_info()
                if current != folder:
                    raise ValueError("changed plugin")
                if not remote_enabled(plugin, plugin.get("channelKinds", {}).get("island", [])):
                    break
                still_waiting, refreshed = _recheck_remote_still_waiting(base_stat, latest_snap, proc, hid, skey)
                if not still_waiting:
                    remote_map.pop(skey, None)
                    changed = True
                    continue
                if refreshed is not None:
                    s, host_label = refreshed
                else:
                    host_label = online_hosts[hid]["name"]
                prefs = plugin.get("values") or {}
                notice = _remote_notice(s, host_label, prefs.get("preview") is not False)
                sound = prefs.get("sound") is not False
                hkey = _digest(hid)
                remote_map[skey] = {"status": "dispatching", "host": hkey, "at": millis(), "attempts": attempts}
                save(receipts, state)
                changed = False
                sends += 1
                delivered_any = True
                try:
                    deliver(notice, sound=sound, require_sender=True)
                except (OSError, subprocess.SubprocessError) as error:
                    ambiguous = (isinstance(error, subprocess.TimeoutExpired)
                                 or (isinstance(error, subprocess.CalledProcessError)
                                     and error.returncode not in (69,)))
                    if ambiguous:
                        remote_map[skey] = {"status": "uncertain", "host": hkey, "at": millis(), "attempts": attempts + 1}
                    else:
                        next_attempts = attempts + 1
                        remote_map[skey] = {
                            "status": "failed" if next_attempts >= 3 else "pending",
                            "host": hkey, "at": millis(), "attempts": next_attempts,
                        }
                        retryable_fail = True
                    save(receipts, state)
                    continue
                sent_at = millis()
                remote_map[skey] = {"status": "alerted", "host": hkey, "at": sent_at, "attempts": attempts}
                state["lastSent"] = sent_at
                save(receipts, state)

    # 2. Activity stall detection (conservative observation timer + disconnect preservation).
    if stuck_min > 0:
        stuck_ms = stuck_min * 60_000
        watch = state["toolWatch"]
        last_check = state["lastSnapCheck"]
        if state["lastStuckMinutes"] not in (None, stuck_min):
            for entry in watch.values():
                if isinstance(entry, dict) and not entry.get("alerted") and entry.get("status") not in ("uncertain", "failed"):
                    entry["since"] = now
                    entry["attempts"] = 0
            changed = True
        elif last_check > 0:
            if now < last_check:
                for entry in watch.values():
                    if isinstance(entry, dict) and not entry.get("alerted"):
                        entry["since"] = now
                changed = True
            elif now - last_check > SLEEP_GAP_MS:
                gap = now - last_check
                for entry in watch.values():
                    if isinstance(entry, dict) and not entry.get("alerted") and type(entry.get("since")) is int:
                        entry["since"] = min(now, entry["since"] + gap)
                changed = True
        if state["lastStuckMinutes"] != stuck_min:
            state["lastStuckMinutes"] = stuck_min
            changed = True

        active_tools = {}
        local_hb_stale = (
            running is not None
            and running["updatedAt"] > 0
            and now - running["updatedAt"] > 90_000
        )
        for s in sessions:
            if not isinstance(s, dict):
                continue
            hid = s.get("hostId")
            sid = s.get("sessionId")
            if (not isinstance(hid, str) or hid not in online_hosts
                    or not isinstance(sid, str) or not sid):
                continue
            if hid != "local" and not use_remote:
                continue
            if s.get("status") != "running" or s.get("waitingForUser") is not False:
                continue
            phase = s.get("phase")
            activity = s.get("activity")
            if (not isinstance(phase, str) or phase not in TOOL_PHASES
                    or not isinstance(activity, str)
                    or activity.strip().lower() in GENERIC_ACTIVITIES):
                continue
            if hid == "local" and local_hb_stale and (not running["ids"] or sid in running["ids"]):
                continue
            skey = _digest(hid, sid)
            active_tools[skey] = (hid, s, _tool_signature(s))

        online_by_hkey = {_digest(hid): info for hid, info in online_hosts.items()}
        for skey in list(watch):
            entry = watch[skey]
            if not isinstance(entry, dict):
                watch.pop(skey, None)
                changed = True
                continue
            if skey in active_tools:
                continue
            hkey = entry.get("host")
            if hkey and hkey not in online_by_hkey:
                if not entry.get("paused"):
                    entry["paused"] = True
                    entry["pausedAt"] = now
                    entry.pop("missSnap", None)
                    entry.pop("missSince", None)
                    changed = True
                elif now - entry.get("pausedAt", 0) > REMOTE_PAUSED_TTL:
                    watch.pop(skey, None)
                    changed = True
            elif hkey and hkey in online_by_hkey and entry.get("paused"):
                # Anti-flap grace for reconnecting host returning an empty snapshot before HostFeed loads.
                host_info = online_by_hkey[hkey]
                host_empty = host_info["running"] == 0 and host_info["waiting"] == 0 and host_info["unread"] == 0
                if host_empty:
                    miss_snap = entry.get("missSnap")
                    miss_since = entry.get("missSince")
                    if miss_snap is None:
                        entry["missSnap"] = snap_updated
                        entry["missSince"] = now
                        changed = True
                        continue
                    if snap_updated == miss_snap and type(miss_since) is int and now - miss_since < RECONNECT_GRACE_MS:
                        continue
                watch.pop(skey, None)
                changed = True
            else:
                watch.pop(skey, None)
                changed = True

        for skey, (hid, s, sig) in active_tools.items():
            entry = watch.get(skey)
            hkey = _digest(hid)
            if not isinstance(entry, dict) or entry.get("sig") != sig or type(entry.get("since")) is not int:
                if skey not in watch and len(watch) >= MAX_TOOL_TRACK:
                    continue
                watch[skey] = {"sig": sig, "host": hkey, "since": now, "alerted": False, "attempts": 0}
                changed = True
                continue
            if entry.get("paused"):
                # Host reconnected with same activity signature: resume cleanly without losing alerted/uncertain state.
                paused_at = entry.pop("pausedAt", now)
                entry.pop("paused", None)
                entry.pop("missSnap", None)
                entry.pop("missSince", None)
                if not entry.get("alerted") and type(paused_at) is int and now > paused_at:
                    entry["since"] = min(now, entry["since"] + (now - paused_at))
                changed = True
            if entry.get("alerted") or entry.get("status") in ("uncertain", "failed"):
                continue
            if now - entry["since"] < stuck_ms:
                continue
            if sends >= MAX_SNAP_SENDS or time.monotonic() >= deadline:
                continue
            current, plugin = plugin_info()
            if current != folder:
                raise ValueError("changed plugin")
            live_min = stuck_minutes(plugin)
            if live_min <= 0 or now - entry["since"] < live_min * 60_000:
                continue
            if hid != "local" and not remote_enabled(plugin, plugin.get("channelKinds", {}).get("island", [])):
                continue
            if not _recheck_tool_still_active(base_stat, latest_snap, proc, hid, skey, sig):
                watch.pop(skey, None)
                changed = True
                continue
            prefs = plugin.get("values") or {}
            notice = _stuck_notice(s, online_hosts[hid]["name"], live_min, prefs.get("preview") is not False)
            sound = prefs.get("sound") is not False
            attempts = entry.get("attempts", 0)
            entry["status"] = "dispatching"
            save(receipts, state)
            changed = False
            sends += 1
            delivered_any = True
            try:
                deliver(notice, sound=sound, require_sender=True)
            except (OSError, subprocess.SubprocessError) as error:
                ambiguous = (isinstance(error, subprocess.TimeoutExpired)
                             or (isinstance(error, subprocess.CalledProcessError)
                                 and error.returncode not in (69,)))
                entry["attempts"] = attempts + 1
                if ambiguous:
                    entry["status"] = "uncertain"
                elif entry["attempts"] >= 3:
                    entry["status"] = "failed"
                else:
                    entry.pop("status", None)
                    retryable_fail = True
                save(receipts, state)
                continue
            sent_at = millis()
            entry["alerted"] = True
            entry.pop("status", None)
            state["lastSent"] = sent_at
            save(receipts, state)

        has_live_watch = any(isinstance(v, dict) and not v.get("paused") for v in watch.values())
        target_check = now if has_live_watch else 0
        if state["lastSnapCheck"] != target_check:
            state["lastSnapCheck"] = target_check
            changed = True

    if changed:
        save(receipts, state)
    return retryable_fail, delivered_any


def _drain_plugin_queue(folder, state, deliver, deadline, failures, failed_now, *, max_passes=None):
    receipts = HOME / "receipts.json"
    probe = HOME / "check/test.json"
    quiet = 0
    saw_activity = False
    passes = 0
    while time.monotonic() < deadline:
        passes += 1
        rows = [(r, True) for r in queue(folder / "storage.json")]
        rows += [(r, False) for r in queue(probe) if isinstance(r, dict) and r.get("kind") == "test"]
        now = millis()
        seen = {key: t for key, t in state["seen"].items() if now - TTL < t <= now}
        attempted = False
        for row, from_plugin in rows:
            if time.monotonic() >= deadline:
                return True
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in seen:
                continue
            current, plugin = plugin_info()
            if current != folder:
                raise ValueError("changed plugin")
            item = decode(row, millis(), state["since"], plugin)
            if not item or item[0] in seen or failures.get(item[0], {}).get("count", 0) >= 3:
                continue
            key, notice, sound = item
            if (notice.event == "progress" and island_live.valid_id(row.get("sessionId"))
                    and any(k[0] == row["sessionId"] for k in getattr(deliver, "active", ()))):
                seen[key] = millis()
                state["seen"] = seen
                save(receipts, state)
                continue
            attempted = True
            saw_activity = True
            # Persist in-flight marker before handoff so post-send receipt write failures never duplicate alerts.
            state["queueDispatching"][key] = millis()
            try:
                save(receipts, state)
            except (OSError, ValueError):
                state["queueDispatching"].pop(key, None)
                return True
            try:
                deliver(notice, sound=sound, require_sender=True)
            except (OSError, subprocess.SubprocessError) as error:
                state["queueDispatching"].pop(key, None)
                ambiguous = isinstance(error, subprocess.TimeoutExpired) or (
                    isinstance(error, subprocess.CalledProcessError) and error.returncode not in (64, 69))
                attempts = failures.get(key, {}).get("count", 0) + 1
                failures[key] = {"at": millis(), "count": 3 if ambiguous else attempts}
                failed_now.add(key)
                try:
                    save(receipts, state)
                except (OSError, ValueError):
                    return True
                continue
            state["queueDispatching"].pop(key, None)
            seen[key] = millis()
            failures.pop(key, None)
            failed_now.discard(key)
            state["seen"] = seen
            if notice.event == "test":
                state["pluginTest" if from_plugin else "localTest"] = seen[key]
            else:
                state["lastSent"] = seen[key]
            try:
                save(receipts, state)
            except (OSError, ValueError):
                return True
            if time.monotonic() >= deadline:
                break
        if max_passes is not None and passes >= max_passes:
            break
        if not attempted and not saw_activity:
            break
        quiet = 0 if attempted else quiet + 1
        if quiet >= 2:
            break
        time.sleep(0.5 if failed_now else 0.20)
    return False


def dispatch(folder, state, deliver, *, is_alive=None):
    """Drain changing snapshots. A successful sender handoff is our acknowledgement."""
    normalize_state(state)
    receipts = HOME / "receipts.json"
    deadline = time.monotonic() + (1 if getattr(deliver, "active", None) else 48)
    now = millis()
    # Promote any leftover in-flight plugin queue items from a crashed post-send save to seen (never duplicate).
    if state["queueDispatching"]:
        for key, ts in list(state["queueDispatching"].items()):
            if type(ts) is int and now - TTL < ts <= now:
                state["seen"][key] = ts
        state["queueDispatching"] = {}
        try:
            save(receipts, state)
        except (OSError, ValueError):
            return 1

    # A timeout may mean Kitty already displayed the notification. Never retry
    # an ambiguous handoff, even when a later write wakes a different process.
    failures = {key: entry for key, entry in state.get("failed", {}).items()
                if isinstance(entry, dict) and entry.get("at", 0) > now - TTL}
    state["failed"] = failures
    failed_now = set()
    if _drain_plugin_queue(folder, state, deliver, deadline, failures, failed_now):
        return 1

    snap_failed = False
    snap_delivered = False
    if time.monotonic() < deadline:
        try:
            snap_failed, snap_delivered = process_snapshot(folder, state, deliver, deadline, is_alive=is_alive)
        except ValueError as err:
            if str(err) in ("changed plugin", "local plugin missing or disabled"):
                raise
            snap_failed = True
        except OSError:
            snap_failed = True

    if snap_delivered and not snap_failed and time.monotonic() < deadline:
        if _drain_plugin_queue(folder, state, deliver, deadline, failures, failed_now, max_passes=1):
            return 1

    return 1 if (failed_now or snap_failed) else 0


def live_rows(folder, record, since):
    if (not _enabled(record, "liveActivities") or not since
            or "turnEnded" not in record.get("channelKinds", {}).get("island", [])
            or (record.get("values") or {}).get("preview", True) is not True
            or not island_live.supported()):
        return {}
    try:
        rows = read_json(folder / "storage.json").get("islandLiveV2")
    except FileNotFoundError:
        return {}
    return island_live.activities(rows, millis(), since, _enabled(record, "planProgress"),
                                  _enabled(record, "sessionLinks"))


def wake_stamp(folder):
    stamp = []
    for path in (folder / "storage.json", KETTU / "state/kettu-plugins.json",
                 HOME / "check/test.json", HOME / "receipts.json", snapshot_path(), running_path()):
        try:
            st = path.lstat()
            stamp.append((st.st_ino, st.st_mtime_ns, st.st_size))
        except OSError:
            stamp.append(None)
    return stamp


def drain(plugin_id):
    if HOME.is_symlink() or HOME.resolve() != HOME:
        raise ValueError("unsafe directory")
    stream = island_live.Stream()

    def deliver(notice, **kwargs):
        stream.deliver(notice, **kwargs)

    deliver.active = stream.sent
    try:
        while True:
            fd = os.open(HOME / "dispatch.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "r+") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                folder, record = plugin_record()
                if folder.name != plugin_id:
                    raise ValueError("wrong source")
                state = normalize_state(read_json(HOME / "receipts.json"))
                if record.get("enabled", True) is not True:
                    if clear_snapshot_state(state):
                        save(HOME / "receipts.json", state)
                    return 0
                stamp = wake_stamp(folder)
                wanted = live_rows(folder, record, state.get("since"))
                proc = kettu_process() if wanted else None
                if wanted and not proc:
                    wanted = {}
                elif wanted:
                    wanted = live_rows(folder, record, max(state["since"], proc["start"] - 1000))
                try:
                    stream.sync(wanted, _digest)
                except (OSError, subprocess.SubprocessError):
                    stream.close()  # Fall back to the original silent progress queue.
                result = dispatch(folder, state, deliver)
                if not stream.sent:
                    return result
            # launchd coalesces wakeups while running. Check metadata without
            # holding the management lock, and re-evaluate leases after 5 s.
            for _ in range(5):
                time.sleep(1)
                if (result or wake_stamp(folder) != stamp or not stream.proc
                        or stream.proc.poll() is not None):
                    break
                try:
                    os.kill(proc["pid"], 0)
                except ProcessLookupError:
                    return result
    finally:
        stream.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(64)
    try:
        sys.exit(drain(sys.argv[1]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # Do not log payloads or raw exceptions.
        sys.exit(1)
