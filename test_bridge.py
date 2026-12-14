import json
import plistlib
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from urllib.parse import parse_qs, urlsplit

import bridge


def index(reason="end_turn", ended=100, sid="a", origin="user"):
    return {"version": 1, "sessions": [
        {"id": sid, "origin": origin, "title": "私人标题", "lastTurn":
            {"reason": reason, "endedAt": ended, "summary": "私人摘要"}}]}


def run(wait=False, sid="a"):
    return {"version": 1, "sessions": [
        {"sessionId": sid, "startedAt": 201, "waitingForUser": wait}]}


class TestBridge(unittest.TestCase):
    def setUp(self):
        # Never depend on the logged-in user's plugin installation.
        agent = patch.object(bridge, "ISLAND_AGENT", Mock())
        agent.start().is_file.return_value = False
        self.addCleanup(agent.stop)
        self.tracker = bridge.Tracker("a", private=True)
        self.tracker.since = 200
        self.assertEqual(self.feed(index(), run()), [])

    def feed(self, data, running):
        return [n.event for n in self.tracker.update(data, running)]

    def test_outcomes(self):
        expected_terminals = {"failed", "end_turn", "limit", "max_tokens", "refusal", "max_turn_requests"}
        for i, reason in enumerate(("failed", "end_turn", "limit", "max_tokens",
                                    "refusal", "max_turn_requests", "cancelled", "unknown",
                                    "remote_waiting", "remote_signin", "stuck")):
            data = index(reason, 301 + i)
            expected = [reason] if reason in expected_terminals else []
            self.assertEqual(self.feed(data, run()), expected)
            self.assertEqual(self.feed(data, run()), [])

    def test_scope(self):
        self.assertEqual(self.feed(index(ended=300, sid="b"), run(True, "b")), [])
        self.assertEqual(self.feed(index(ended=300, sid="b", origin="subagent"), run(True, "b")), [])
        self.assertEqual(self.feed(index(ended=120), run()), [])
        self.assertEqual(self.feed(index(), {"sessions": []}), [])

    def test_all_sessions(self):
        tracker = bridge.Tracker()
        tracker.since = 200
        self.assertEqual(tracker.update(index(), run()), [])
        data = index(ended=300)
        for origin in ("user", "task", "bot_main", "bot_work", "routine", "subagent"):
            data["sessions"].extend(index(ended=310, sid=origin, origin=origin)["sessions"])
        data["sessions"].append(dict(data["sessions"][0], id="old", archivedAt=305))
        self.assertEqual(tracker.update(data, run(False)), [bridge.Notice("end_turn", "私人标题", "私人摘要")] * 7)
        self.assertEqual(tracker.update(data, run(False)), [])
        self.assertEqual(tracker.update(data, run(True, "old")), [])
        self.assertEqual(tracker.update(data, run(True, "bot_main")), [bridge.Notice("waiting", "私人标题")])
        self.assertEqual(tracker.update(data, run(True, "bot_main")), [])
        data["sessions"][1]["lastTurn"] = {"endedAt": 400, "reason": "failed"}
        self.assertEqual(tracker.update(data, run(False)), [bridge.Notice("failed", "私人标题")])

    def test_context_stays_with_session(self):
        tracker = bridge.Tracker()
        tracker.since = 200
        tracker.update(index(), run())
        data = index(ended=300)
        first = data["sessions"][0]
        first["customTitle"] = "改名 & 测试"
        first["lastTurn"]["summary"] = "\n**通过** [详情](https://example.org) #1\n下一行"
        second = index(ended=310, sid="b")["sessions"][0]
        second["title"] = "会话 B"
        second["lastTurn"]["summary"] = "完成 B"
        data["sessions"].append(second)
        notices = tracker.update(data, run())
        self.assertEqual(notices, [bridge.Notice("end_turn", "改名 & 测试", "通过 详情 #1"),
                                   bridge.Notice("end_turn", "会话 B", "完成 B")])
        self.assertEqual(tracker.update(data, run(True, "b")), [bridge.Notice("waiting", "会话 B")])
        q = parse_qs(urlsplit(bridge.notice_url(notices[0])).query)
        self.assertEqual(q["body"], ["通过 详情 #1"])
        self.assertEqual(q["title"], ["改名 & 测试 · 本轮已完成"])

    def test_private_and_missing_summary(self):
        self.assertEqual(self.tracker.update(index(ended=301), run()), [bridge.Notice("end_turn")])
        for value in (None, "", "  ", "api_key=example", "API Key: DEMO", "**client_secret**: DEMO",
                      "AWS_SECRET_ACCESS_KEY=DEMO", "passwd=secret", "**password**：dummy",
                      "Bearer example", "密钥：示例", "sk-abcdefg1234"):
            self.assertEqual(bridge.preview(value, 20), "")
        self.assertEqual(bridge.preview("联系 alice@*example*.com 查看", 20), "联系 查看")
        self.assertEqual(bridge.preview("联系 alice@_example_.com 查看", 20), "联系 查看")
        self.assertEqual(bridge.preview("联系 alice@**example**.com 查看", 20), "联系 查看")
        self.assertEqual(bridge.preview("打开 https://example.com/path 完成", 20), "打开 … 完成")
        self.assertEqual(bridge.quota_body("Alice Limited · 14:00 重置"), "14:00 重置")
        self.assertEqual(bridge.quota_body("Alice Unlimited · 14:00 重置"), "14:00 重置")
        self.assertEqual(bridge.quota_body("resets Alice Limited"), "")
        self.assertEqual(bridge.quota_body("resets Monica 18:00"), "")
        self.assertEqual(bridge.quota_body("resets Mon 18:00"), "resets Mon 18:00")
        self.assertEqual(bridge.quota_body("Weekly Alice limit reached"), "")
        self.assertEqual(bridge.quota_body("额度已用完，张三重置"), "")
        self.assertEqual(bridge.quota_body("Wang Limited"), "")
        self.assertEqual(bridge.quota_body("Alice 工作账号 10:00"), "")
        self.assertEqual(bridge.quota_body("alice@example.com · 可以继续用了"), "可以继续用了")
        self.assertEqual(bridge.quota_body("Personal Account"), "")
        self.assertEqual(bridge.quota_title("Weekly Alice limit reached"), "")
        self.assertEqual(bridge.quota_title("Alice Limited"), "")
        self.assertEqual(bridge.quota_title("Personal Account"), "")
        self.assertEqual(bridge.quota_title("Weekly Claude limit reached"), "Weekly Claude limit reached")
        self.assertEqual(bridge.quota_title("5 小时限额已用 90%"), "5 小时限额已用 90%")
        self.assertEqual(bridge.preview("   一\x00二\t三四五", 6), "一 二 三…")
        self.assertEqual(bridge.make_notice("end_turn", {"lastTurn": {}}, False), bridge.Notice("end_turn"))
        q = parse_qs(urlsplit(bridge.notice_url(bridge.Notice("quota", "5 小时限额已用 90%", "14:00 重置"))).query)
        self.assertEqual(q["title"], ["5 小时限额已用 90%"])
        self.assertEqual(q["body"], ["14:00 重置"])
        q_long = parse_qs(urlsplit(bridge.notice_url(bridge.Notice("end_turn", "长" * 80, "正" * 240))).query)
        self.assertLessEqual(len(q_long["title"][0]), 72)
        self.assertLessEqual(len(q_long["body"][0]), 200)

    @patch("bridge.time.time")
    def test_repeat_permission(self, clock):
        clock.return_value = 1
        self.assertEqual(self.feed(index(), run(True)), ["waiting"])
        clock.return_value = 2
        self.assertEqual(self.tracker.update(index(), run(True), {"a": 1200}), [])
        clock.return_value = 5
        self.assertEqual(self.tracker.update(index(), run(True), {"b": 4900}), [])
        self.assertEqual(self.tracker.update(index(), run(True), {"a": 4900}), [bridge.Notice("waiting")])
        self.assertEqual(self.tracker.update(index(), run(True), {"a": 4900}), [])
        clock.return_value = 25
        self.assertEqual(self.tracker.update(index(), run(True), {"a": 9500}), [])
        self.assertEqual(self.tracker.update(index(), run(False), {"a": 24900}), [])

    def test_optional_plugin(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(bridge, "STATE", Path(temp)/"state"):
            bridge.STATE.mkdir()
            key = "p0123456789ab"
            store = Path(temp)/"marketplace/kettu-plugins"/key/"storage.json"
            store.parent.mkdir(parents=True)
            registry = bridge.STATE/"kettu-plugins.json"
            self.assertEqual(bridge.plugin_waits(), {})
            record = {"source": {"kind": "local"}, "contents": {"name": "kitty-notify"}}
            registry.write_text(json.dumps({"plugins": {key: record}}))
            store.write_text("{")
            self.assertEqual(bridge.plugin_waits(), {})
            store.write_text(json.dumps({"waiting": [{"id": "a", "at": 555}]}))
            self.assertEqual(bridge.plugin_waits(), {"a": 555})
            record["enabled"] = False
            registry.write_text(json.dumps({"plugins": {key: record}}))
            self.assertEqual(bridge.plugin_waits(), {})

    @unittest.skipUnless(shutil.which("node"), "需要 Node.js 模拟 Kettu 插件事件")
    def test_concurrent_plugin_events(self):
        script = """
        const listeners = {}, data = {}
        global.kettu = {
          on(name, fn) { listeners[name] = fn },
          async call(method, key, value) {
            if (method === 'storage.get') return data[key]
            if (method === 'storage.set') data[key] = value
            else throw Error(method)
          }
        }
        require('./kitty-notify/sh.kettu/notify.js')
        const need = id => listeners['session.needsUser']({
          session: {id, title: '私人标题'}, reason: 'permission'
        })
        Promise.all([need('a'), need('b'), need('c'),
                     listeners['session.turnEnded']({session: {id: 'c'}})])
          .then(() => console.log(JSON.stringify(data.waiting)))
        """
        output = subprocess.check_output(["node", "-e", script], cwd=Path(__file__).parent)
        rows = json.loads(output)
        self.assertEqual([r["id"] for r in rows], ["a", "b"])
        self.assertTrue(all(set(r) == {"id", "at"} and isinstance(r["at"], int) for r in rows))

    def test_trial_yields_to_installed_copy(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(bridge, "AUTOSTART", Path(temp)/"job.plist"), \
                patch.object(bridge, "snapshot") as read, patch("bridge.time.sleep", side_effect=AssertionError):
            bridge.AUTOSTART.touch()
            bridge.watch(None)
            read.assert_not_called()

    def test_wait(self):
        self.assertEqual(self.feed(index(), run(True)), ["waiting"])
        self.assertEqual(self.feed(index(), run(True)), [])
        self.assertEqual(self.feed(index(), run()), [])
        self.assertEqual(self.feed(index(), run(True)), ["waiting"])
        self.assertEqual(self.feed(index(), dict(run(True), gracefulShutdown=True)), [])

    @patch("bridge.subprocess.run")
    def test_url(self, execute):
        for event in bridge.NOTICES:
            bridge.deliver(bridge.Notice(event))
            cmd = execute.call_args.args[0]
            self.assertEqual(cmd, [str(bridge.SENDER), "--stdin"])
            url = urlsplit(execute.call_args.kwargs["input"])
            self.assertEqual((url.scheme, url.netloc), ("kittytools", "notify"))
            query = parse_qs(url.query)
            self.assertEqual(query["bundleId"], ["sh.kettu.app"])
            self.assertEqual(query["sound"], ["1"])
            self.assertNotIn("私人", str(query))
            self.assertIn("Kettu · ", query["title"][0])

    @patch("bridge.subprocess.run")
    def test_missing_sender(self, execute):
        with tempfile.TemporaryDirectory() as temp, patch.object(bridge, "SENDER", Path(temp)/"absent"):
            bridge.deliver(bridge.Notice("end_turn", "私人标题", "私人摘要"))
            self.assertEqual(execute.call_args.args[0][:-1], ["/usr/bin/open", "-g", "-b", bridge.KITTY])
            self.assertNotIn("私人", str(parse_qs(urlsplit(execute.call_args.args[0][-1]).query)))

    def test_file_changes(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(bridge, "STATE", Path(temp)), \
                patch.object(bridge, "AUTOSTART", Path(temp)/"absent"), \
                patch("bridge.time.time", return_value=0.2), patch("bridge.deliver") as send:
            sessions = Path(temp) / "sessions.json"
            running = Path(temp) / "running-sessions.json"
            sessions.write_text(json.dumps(index()))
            running.write_text(json.dumps(run()))
            def advance():
                for path, data in [(running, json.dumps(run(True))), (sessions, "{"),
                                   (running, json.dumps(run())), (sessions, json.dumps(index("failed", 305))),
                                   (running, json.dumps(dict(run(), gracefulShutdown=True)))]:
                    tmp = path.with_suffix(".part")
                    tmp.write_text(data)
                    tmp.replace(path)
                    yield
            changes = advance()
            with patch("bridge.time.sleep", side_effect=lambda _: next(changes)):
                bridge.watch("a")
            self.assertEqual([c.args[0] for c in send.call_args_list],
                             [bridge.Notice("waiting", "私人标题"), bridge.Notice("failed", "私人标题")])

    def test_installer_offline(self):
        with tempfile.TemporaryDirectory() as temp, patch("pathlib.Path.home", return_value=Path(temp)), \
                patch("subprocess.run") as launch:
            install = runpy.run_path(str(Path(__file__).with_name("安装.command")))
            launch.return_value = Mock(returncode=1)
            with patch("os.umask"):
                install["main"](False)
                spec = plistlib.loads(install["plist"].read_bytes())
                self.assertTrue(spec["RunAtLoad"])
                self.assertEqual(spec["ProgramArguments"][-1], "--all")
                self.assertEqual(install["script"].read_bytes(), Path(bridge.__file__).read_bytes())
                icon = install["sender"] / "Contents/Resources/icon.icns"
                self.assertEqual(icon.read_bytes(), (install["source"] / "Contents/Resources/icon.icns").read_bytes())
                launch.return_value = Mock(returncode=0)
                install["main"](True)
            self.assertFalse(install["script"].exists() or install["plist"].exists())
            self.assertFalse(install["sender"].exists())
            self.assertIn("bootout", [c.args[0][1] for c in launch.call_args_list])
