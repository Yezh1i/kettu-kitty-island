"""One sender per active group. No notification content in argv or diagnostics."""
import math
import os
from pathlib import Path
import plistlib
import re
import select
import subprocess
import time
from urllib.parse import urlencode, quote
import bridge


def supported():
    for path, minimum in ((bridge.SENDER.parents[1] / "Info.plist", (2, 0, 0)),
                          (Path("/Applications/Kitty Tools.app/Contents/Info.plist"), (0, 12, 1))):
        try:
            with path.open("rb") as f:
                version = plistlib.load(f)["CFBundleShortVersionString"]
            match = re.match(r"^(\d+)\.(\d+)\.(\d+)", version)
            if not match or tuple(map(int, match.groups())) < minimum:
                return False
        except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
            return False
    return True


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(
        r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value)


def activities(rows, now, since, progress, links):
    result = {}
    if not since or not isinstance(rows, list):
        return result
    for row in rows[:3]:
        if not isinstance(row, dict):
            continue
        sid, at = row.get("sessionId"), row.get("at")
        if not valid_id(sid) or type(at) is not int or at < since or not 0 <= now-at < 75000:
            continue
        title, body = row.get("title", ""), row.get("body", "")
        if any(not isinstance(x, str) or len(x) > 200 or re.search(r"[\ud800-\udfff]", x)
               for x in (title, body)):
            continue
        params = dict(state="running", title=bridge.preview(title, 32) or "Kettu",
                      body=bridge.preview(body, 96) or "处理中")
        pct = row.get("progress")
        if progress and type(pct) in (float, int) and 0 <= pct <= 1 and math.isfinite(pct):
            params["progress"] = round(pct, 4)
        start = row.get("startedAt")
        if start is not None and (type(start) is not int or not 0 < start <= at):
            continue
        params.update(bridge.jump_target(sid if links else ""))
        # The plugin puts waiting sessions first. Only one valid activity may occupy the island.
        result[(sid, start)] = params
        break
    return result


class Stream:
    def __init__(self):
        self.proc = None
        self.sent = {}

    def close(self):
        proc, self.proc = self.proc, None
        self.sent.clear()
        if proc:
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()

    def send(self, url):
        if not self.proc:
            self.proc = subprocess.Popen([str(bridge.SENDER), "--stream"], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        proc = self.proc
        data = (url + "\n").encode("ascii")
        try:
            if proc.stdin.write(data) != len(data) or not select.select([proc.stdout], [], [], 8)[0]:
                raise OSError()
            reply = os.read(proc.stdout.fileno(), 16)
            if reply == b"OK\n":
                return
            if reply != b"ERR\n":
                raise OSError()
        except OSError:
            self.close()
            raise subprocess.TimeoutExpired("KettuNotifier", 8) from None
        raise subprocess.CalledProcessError(69, "KettuNotifier")

    def sync(self, wanted, digest):
        if self.proc and self.proc.poll() is not None:
            self.close()
        for sid in self.sent.keys() - wanted.keys():
            self.send("kittytools://activity?id=" + digest(*sid, size=32) + "&state=end")
            del self.sent[sid]
        for sid, params in wanted.items():
            url = "kittytools://activity?" + urlencode(dict(params, id=digest(*sid, size=32)), quote_via=quote)
            old, when = self.sent.get(sid, (None, -100))
            elapsed = time.monotonic() - when
            if elapsed >= 1 and (old != url or elapsed >= 30):
                self.send(url)
                self.sent[sid] = url, time.monotonic()

    def deliver(self, notice, *, sound, require_sender):
        if self.proc:
            self.send(bridge.notice_url(notice, sound))
        else:
            bridge.deliver(notice, sound=sound, require_sender=require_sender)
