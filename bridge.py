#!/usr/bin/env python3
"""将 Kettu 的本机会话状态转成 Kitty Tools 刘海岛提示。"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, urlencode


STATE = Path.home() / "Library/Application Support/Kettu/state"
AUTOSTART = Path.home() / "Library/LaunchAgents/local.kettu-kitty-bridge.plist"
ISLAND_AGENT = Path.home() / "Library/LaunchAgents/local.kettu-kitty-island.plist"
ISLAND_RECEIPTS = Path.home() / "Library/Application Support/KettuKittyIsland/receipts.json"
INSTALLED = Path.home() / "Library/Application Support/KettuKittyBridge/bridge.py"
SENDER = Path(__file__).resolve().parent / "Kettu 通知转发.app/Contents/MacOS/KettuNotifier"
KITTY = "com.yy.kitty-tools.native"
KETTU = "sh.kettu.app"
NOTICES = {
    "test": ("测试通知", "点击这里返回 Kettu", "info", 8),
    "waiting": ("等你确认", "请回到 Kettu 查看授权或问题", "warning", 12),
    "end_turn": ("本轮已完成", "点击返回 Kettu", "success", 5),
    "failed": ("本轮出错", "点击返回 Kettu 查看详情", "error", 10),
    "limit": ("已达到使用限额", "点击查看可用额度", "warning", 10),
    "max_tokens": ("回复达到长度上限", "点击查看本轮进度", "warning", 8),
    "max_turn_requests": ("本轮达到请求上限", "点击查看本轮进度", "warning", 8),
    "refusal": ("请求未执行", "点击查看原因", "warning", 8),
    "routine": ("定时任务", "点击查看任务状态", "info", 8),
    "quota": ("套餐额度", "点击查看可用额度", "warning", 10),
    "remote_waiting": ("等你确认", "请回到 Kettu 查看远程授权或问题", "warning", 12),
    "remote_signin": ("需要登录", "请回到 Kettu 完成远程账号登录", "warning", 12),
    "stuck": ("活动长时间未变化", "建议回到 Kettu 检查当前进度", "warning", 12),
    "progress": ("任务进度", "计划有更新", "info", 4),
    "agentsWaiting": ("等待子智能体", "后台任务仍在运行", "info", 4),
    "agentsDone": ("子智能体已结束", "点击返回 Kettu 查看结果", "info", 4),
    "modelWait": ("等待模型响应", "已等待至少 1 分钟", "warning", 8),
}
TERMINAL_REASONS = frozenset({
    "end_turn", "failed", "limit", "max_tokens", "max_turn_requests", "refusal",
})
_SECRET_RE = re.compile(
    r"(?i)(?:bearer\s+|sk-[\w-]{8}|gh[pousr]_|github_pat_|"
    r"(?:(?:api|access|private)[\s_-]*key|[\w-]*token[\w-]*|password|passwd|[\w-]*secret[\w-]*)[\s\"'`*~_:：=]{0,6}[:=：])"
    r"|(?:密码|密钥|令牌)[\s\"'`*~_:：=]{0,6}[:=：]|-----BEGIN .*PRIVATE KEY"
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_URL_RE = re.compile(r"(?i)(?:https?|file)://\S+")
_ZH_TIME = r"(?:(?:今天|明天|周[一二三四五六日天]|星期[一二三四五六日天]|\d{1,2}\s*月\s*\d{1,2}\s*日|\d{1,2}[/-]\d{1,2})\s*)?(?:\d{1,2}:\d{2}(?:\s*[AP]M)?|\d+\s*(?:分钟|小时|天)后?)"
_EN_TIME = r"(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun|Today|Tomorrow|January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\s+)?(?:\d{1,2}:\d{2}(?:\s*[AP]M)?|\d+\s*(?:min|mins|minute|minutes|hr|hrs|hour|hours|day|days|[smhd])|\d{1,2}[/-]\d{1,2}(?:\s+\d{1,2}:\d{2})?)"
_ZH_WIN = r"(?:\d+\s*(?:小时|天|周|月|分钟)|每日|每周|每月|年度|会话|套餐)"
_EN_WIN = r"(?:\d+[-\s]?(?:hour|day|week|month|minute)s?|daily|weekly|monthly|annual|session|plan)"
_SCOPE_MODEL = r"(?:Claude|Codex|Gemini|OpenAI|Anthropic|GPT|Opus|Sonnet|Haiku|Pro|Flash|Mini|Max)(?:[-\s]?[0-9.]+)?"
_QUOTA_EXACT_RES = (
    re.compile(rf"(?i)^(?:将于\s*)?{_ZH_TIME}\s*重置$"),
    re.compile(rf"(?i)^resets(?:\s+(?:at|in|on))?\s+{_EN_TIME}$"),
    re.compile(r"(?i)^(?:可以继续用了|you can carry on|carry on|go on)$"),
    re.compile(rf"(?i)^(?:{_ZH_WIN}(?:\s*[·•\-]\s*{_SCOPE_MODEL})?\s*)?(?:限额|额度)(?:已用\s*\d+%|剩余\s*\d+%|已用完(?:[，,]\s*(?:将于\s*)?{_ZH_TIME}\s*重置)?|已重置)$"),
    re.compile(rf"(?i)^(?:{_EN_WIN}(?:\s*[·•\-]?\s*{_SCOPE_MODEL})?\s+)?limit\s+(?:\d+%\s+(?:used|left)|reached(?:\s*,\s*resets(?:\s+(?:at|in|on))?\s+{_EN_TIME})?|reset)$"),
)
_QUOTA_TITLE_RE = re.compile(r"(?i)(?:限额|额度|\blimit\b)")


class Notice(NamedTuple):
    event: str
    name: str = ""
    summary: str = ""
    session_id: str = ""


def _clip(text, length):
    return text if len(text) <= length else text[:length - 1].rstrip() + "…"


def _strip_markdown(row):
    row = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", row)
    row = re.sub(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", " ", row)
    row = re.sub(r"^\s*(?:#{1,6}|>|[-+*])\s+|\*\*|__|~~|`", "", row)
    row = re.sub(r"\*([^*\n]+)\*", r"\1", row)
    row = re.sub(r"(^|[^A-Za-z0-9])_([^_\n]+)_(?=[^A-Za-z0-9]|$)", r"\1\2", row)
    return row


def _scrub(row):
    # 先清 Markdown 与控制字符，再检查凭证并二次清 URL/邮箱，避免拆分的敏感信息重组逃逸。
    unmd = _strip_markdown(row)
    if _SECRET_RE.search(unmd):
        return ""
    clean = _URL_RE.sub("…", unmd)
    clean = _EMAIL_RE.sub("", clean)
    clean = " ".join(clean.split()).strip(" ·•")
    return "" if _SECRET_RE.search(clean) else clean


def preview(value, length):
    if not isinstance(value, str):
        return ""
    # 预览只留一行。原始文本与规范化文本均检查常见凭证，并过滤裸 URL 与邮箱。
    if _SECRET_RE.search(value):
        return ""
    for row in value.splitlines():
        if row.strip().startswith(("```", "~~~")):
            return ""
        row = _scrub(row)
        if row:
            return _clip(row, length)
    return ""


def _is_safe_quota_segment(clean):
    return any(pat.match(clean) for pat in _QUOTA_EXACT_RES)


def quota_body(value, length=72):
    """严格整段模板白名单提取额度正文：无自由账号槽位，只保留明确时间/时长/窗口/状态句。"""
    if not isinstance(value, str) or _SECRET_RE.search(value):
        return ""
    for row in value.splitlines():
        if row.strip().startswith(("```", "~~~")):
            return ""
        if not row.strip():
            continue
        kept = []
        for part in re.split(r"\s*[·•]\s*", row):
            raw = part.strip()
            if not raw or _SECRET_RE.search(raw) or _EMAIL_RE.search(raw) or _URL_RE.search(raw):
                continue
            clean = _scrub(raw)
            if not clean or _EMAIL_RE.search(clean) or _URL_RE.search(clean):
                continue
            if _is_safe_quota_segment(clean):
                kept.append(clean)
        joined = " · ".join(kept)
        return _clip(joined, length) if joined else ""
    return ""


def quota_title(value, length=42):
    """额度标题强制完整白名单匹配：校验不通过时返回空串，回退到固定安全标题。"""
    clean = preview(value, length)
    if not clean:
        return ""
    return clean if _is_safe_quota_segment(clean) else ""


def make_notice(event, session, private):
    if private:
        return Notice(event)
    title = preview(session.get("customTitle"), 22) or preview(session.get("title"), 22)
    summary = preview(session["lastTurn"].get("summary"), 56) if event == "end_turn" else ""
    return Notice(event, title, summary)


def jump_target(session_id):
    # Kitty 为每个目标各显示一个按钮。
    if session_id:
        return {"openUrl": "kettukittyisland://session/" + session_id}
    return {"bundleId": KETTU}


def notice_url(notice, sound=True):
    label, body, level, duration = NOTICES[notice.event]
    # 由 Kitty 播放用户选定的提示音，点击默认切回 Kettu。
    if notice.event == "quota" and notice.name and _QUOTA_TITLE_RE.search(notice.name):
        title = notice.name
    else:
        title = (notice.name or "Kettu") + " · " + label
    params = dict(title=_clip(title, 72),
                  body=_clip(notice.summary or body, 200), level=level,
                  duration=duration, **jump_target(notice.session_id))
    if sound:
        params["sound"] = 1
    return "kittytools://notify?" + urlencode(params, quote_via=quote)


def deliver(notice, *, sound=True, require_sender=False):
    # 通过标准输入传递内容，避免会话标题和摘要出现在进程列表中。
    if SENDER.is_file():
        subprocess.run([str(SENDER), "--stdin"], input=notice_url(notice, sound),
                       text=True, check=True, timeout=8)
    elif require_sender:
        raise FileNotFoundError("缺少通知发送程序")
    else:
        print("未找到 Kettu 通知转发.app，命令行仅发送状态。", file=sys.stderr)
        url = notice_url(Notice(notice.event), sound)
        subprocess.run(["/usr/bin/open", "-g", "-b", KITTY, url], check=True, timeout=8)
    print("已发送 " + NOTICES[notice.event][0], flush=True)


def snapshot(path):
    data = json.loads(path.read_bytes())
    if data.get("version") != 1 or not isinstance(data.get("sessions"), list):
        raise ValueError("无法识别 Kettu 的状态格式")
    return data


def plugin_waits():
    """仅在等待时读取已启用的本地插件信号，缺少插件不影响基础通知。"""
    try:
        registry = json.loads((STATE / "kettu-plugins.json").read_bytes())
        for key, record in registry["plugins"].items():
            if (re.fullmatch(r"p[0-9a-f]{12}", key) and record.get("enabled", True)
                    and record.get("source", {}).get("kind") == "local"
                    and record["contents"].get("name") == "kitty-notify"):
                path = STATE.parent / "marketplace/kettu-plugins" / key / "storage.json"
                rows = json.loads(path.read_bytes())["waiting"]
                return {r["id"]: r["at"] for r in rows if isinstance(r.get("at"), int)}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass
    return {}


class Tracker:
    def __init__(self, session_id=None, private=False):
        self.session_id = session_id
        self.private = private
        self.since = int(time.time() * 1000)
        self.ended = {}
        self.waiting = {}
        self.ready = False

    def update(self, index, running, signals=None):
        # 记录已知结束时间。不能把从运行列表里消失当成成功。
        # 全会话模式以本机索引为准，包含新会话、分支、工作流、Bot 和定时任务。
        sessions = {s["id"]: s for s in index["sessions"]
                    if not s.get("archivedAt")
                    and (self.session_id is None or s["id"] == self.session_id)}
        events = []
        for sid, session in sessions.items():
            turn = session.get("lastTurn") or {}
            end = turn.get("endedAt", 0)
            if end <= self.ended.get(sid, 0):
                continue
            self.ended[sid] = end
            reason = turn.get("reason")
            if self.ready and end >= self.since and reason in TERMINAL_REASONS:
                events.append(make_notice(reason, session, self.private))

        waiting = {}
        now = int(time.time() * 1000)
        if not running.get("gracefulShutdown"):
            for item in running["sessions"]:
                sid = item["sessionId"]
                if sid not in sessions or item.get("waitingForUser") is not True:
                    continue
                key = (sid, item["startedAt"])
                last = self.waiting.get(key)
                signal = (signals or {}).get(sid, 0)
                # 状态变化与插件事件可能先后到达。合并相邻信号，忽略过期请求。
                repeat = (last is not None and last + 1500 < signal <= now
                          and signal >= max(key[1], now - 10000))
                if self.ready and (last is None or repeat):
                    events.append(make_notice("waiting", sessions[sid], self.private))
                waiting[key] = now if last is None or repeat else last
        self.waiting = waiting
        self.ready = True
        return events


def plugin_active():
    if not ISLAND_AGENT.is_file():
        return False
    try:
        return bool(json.loads(ISLAND_RECEIPTS.read_bytes()).get("since"))
    except (OSError, ValueError, AttributeError):
        return False


def watch(session_id, private=False):
    paths = (STATE / "sessions.json", STATE / "running-sessions.json")
    tracker = Tracker(session_id, private)
    temporary = Path(__file__).resolve() != INSTALLED.resolve()
    previous = None
    warned = False
    while True:
        if plugin_active():
            print("插件按需转发已启用，停止轮询以免重复。")
            return
        if temporary and AUTOSTART.exists():
            print("检测到登录自启配置，停止临时转发以免重复。")
            return
        try:
            # Kettu 会原子替换文件。空闲时只查时间和 inode。
            stats = [p.stat() for p in paths]
            signals = plugin_waits() if tracker.waiting else {}
            current = ([(s.st_ino, s.st_mtime_ns, s.st_size) for s in stats], signals)
            if current != previous:
                index, running = map(snapshot, paths)
                if session_id and (running.get("gracefulShutdown") or not any(
                        s.get("id") == session_id and not s.get("archivedAt")
                        for s in index["sessions"])):
                    print("当前会话已结束，试用停止。")
                    return
                events = tracker.update(index, running, signals)
                del index, running
                if previous is None or warned:
                    scope = "当前会话试用" if session_id else "本机所有会话"
                    print("监听中（" + scope + "），按 Ctrl+C 停止。", flush=True)
                previous = current
                warned = False
                for event in events:
                    try:
                        deliver(event)
                    except (OSError, subprocess.SubprocessError):
                        print("发送失败，请检查 Kitty Tools 是否可用。", file=sys.stderr)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            if not warned:
                print("等待 Kettu 的会话状态文件，或文件格式不兼容。", file=sys.stderr)
                warned = True
        time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--test", action="store_true", help="发送一条测试提示")
    mode.add_argument("--session", metavar="ID", help="只监听指定会话")
    mode.add_argument("--all", action="store_true", help="监听本机所有未归档会话")
    parser.add_argument("--private", action="store_true", help="隐藏会话名称和摘要")
    args = parser.parse_args()
    try:
        if args.test:
            deliver(Notice("test") if args.private else Notice("test", "Kettu 轻量通知", "会话提醒已送达，点击返回 Kettu"))
        else:
            if args.session == "":
                parser.error("会话 ID 不能为空")
            watch(args.session, args.private)
    except KeyboardInterrupt:
        print("已停止转发。")
