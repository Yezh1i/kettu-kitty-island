import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import bridge
import island_live as live
import island_relay as relay


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.sid = "abc12345-0000-4000-8000-123456789abc"
        self.row = dict(sessionId=self.sid, at=100000, progress=.5, title="测试", body="第一步")
        keys = ["liveActivities", "sessionLinks", "fileStats", "showModel", "planProgress"]
        self.plugin = dict(channelKinds={"island": ["turnEnded"]}, values={},
                           contents=dict(settings=[dict(key=k, default=True) for k in keys]))

    def items(self, **fields):
        return live.activities([{**self.row, **fields}], 100000, 1, True, True)

    def test_bounds(self):
        for row in [dict(at=25000), dict(at=100001), dict(sessionId=self.sid+"?x"),
                    dict(title="\ud800"), dict(body=123)]:
            self.assertFalse(self.items(**row))
        for n in (float("nan"), True, -1, 2):
            self.assertNotIn("progress", self.items(progress=n)[(self.sid, None)])
        item = self.items(body="https://example.org")[(self.sid, None)]
        self.assertNotIn("example", item["body"])
        self.assertNotIn("bundleId", item)
        self.assertEqual(item["openUrl"], "kettukittyisland://session/" + self.sid)
        self.assertEqual(item["progress"], .5)

    def test_next_turn(self):
        stream = live.Stream()
        stream.send = Mock()
        for start in (10,20):
            stream.sync(self.items(startedAt=start), relay._digest)
        urls = [call.args[0] for call in stream.send.call_args_list]
        self.assertIn("state=end", urls[1])
        self.assertNotEqual(urls[0], urls[2])
        self.assertFalse(self.items(startedAt=True))

    def test_lifecycle(self):
        stream = live.Stream()
        stream.send = Mock()
        with patch("time.monotonic", side_effect=[10,10,10.3,11.2,11.2,42,42]):
            for p in (.1, .2, .2, .2):
                stream.sync(self.items(progress=p), relay._digest)
        self.assertEqual(stream.send.call_count, 3)
        stream.sync({}, relay._digest)
        self.assertTrue(stream.send.call_args.args[0].endswith("&state=end"))
        self.assertEqual(stream.sent, {})

    def test_single_activity_and_handoff(self):
        stream = live.Stream()
        stream.send = Mock()
        rows = [dict(self.row, sessionId=str(i)+self.sid[1:]) for i in range(4)]
        for group in (rows, rows[1:]):
            stream.sync(live.activities(group, 100000, 1, False, False), relay._digest)
            self.assertEqual(list(stream.sent), [(group[0]["sessionId"], None)])
        self.assertEqual(stream.send.call_count, 3)
        self.assertIn("state=end", stream.send.call_args_list[1].args[0])
        self.assertNotIn("progress", stream.send.call_args.args[0])

    def test_pick_first_valid_and_follow_priority(self):
        other = dict(self.row, sessionId="1"+self.sid[1:])
        stale = dict(self.row, at=1)
        for rows in ([stale, other, self.row], [self.row, other], [other, self.row]):
            chosen = live.activities(rows, 100000, 1, True, True)
            self.assertEqual(len(chosen), 1)
            expected = rows[1] if rows[0] is stale else rows[0]
            self.assertEqual(next(iter(chosen.values()))["openUrl"],
                             "kettukittyisland://session/" + expected["sessionId"])

    @patch("island_live.supported", return_value=True)
    @patch("island_relay.millis", return_value=100000)
    def test_settings(self, *_):
        with patch.object(relay, "read_json", return_value={"islandLiveV2":[self.row]}):
            def rows():
                return relay.live_rows(relay.ROOT, self.plugin, 1)
            self.plugin["values"].update(planProgress=False, sessionLinks=False)
            item = rows()[(self.sid, None)]
            self.assertNotIn("progress", item)
            self.assertEqual(item["bundleId"], bridge.KETTU)
            self.assertNotIn("openUrl", item)
            for key in ["preview", "liveActivities"]:
                self.plugin["values"] = {key:False}
                self.assertFalse(rows())
            self.plugin["values"] = {}
            self.plugin["channelKinds"]["island"].clear()
            self.assertFalse(rows())

    @patch("island_live.supported", return_value=True)
    def test_completion(self, supported):
        row = dict(self.row, id="a"*32, kind="turnEnded", sound=True, changedFiles=3, model="Model")
        def params():
            _, notice, sound = relay.decode(row, 100000, 1, self.plugin)
            return parse_qs(urlsplit(bridge.notice_url(notice, sound)).query)
        self.assertNotIn("bundleId", params())
        self.assertEqual(params()["openUrl"], ["kettukittyisland://session/"+self.sid])
        self.assertIn("3 个文件 · Model", params()["body"][0])
        supported.return_value = False
        self.assertIn("bundleId", params())
        self.assertNotIn("openUrl", params())
        supported.return_value = True
        self.plugin["values"]["preview"] = False
        self.assertIn("bundleId", params())
        self.assertNotIn("openUrl", params())
        self.assertNotIn("Model", params()["body"][0])

    def test_stream_ambiguous(self):
        stream = live.Stream()
        stream.proc = Mock()
        stream.proc.stdin.write.return_value = 2
        with patch("select.select", return_value=([],[],[])):
            with self.assertRaises(relay.subprocess.TimeoutExpired):
                stream.send("x")
        self.assertIsNone(stream.proc)

    def test_dispatch_cycle(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from contextlib import ExitStack
        import json
        with TemporaryDirectory() as temp, ExitStack() as stack:
            home = Path(temp).resolve()
            folder = home / "plugin"
            folder.mkdir()
            self.plugin["values"]["planProgress"] = True
            def set_rows(rows):
                path = folder / "storage.json"
                path.write_text(json.dumps({relay.KEY: [
                    dict(self.row, id="a"*32, kind="progress", sound=False),
                    dict(self.row, id="b"*32, kind="turnEnded", sound=True)],
                    "islandLiveV2": rows}))
            set_rows([self.row])
            (home / "receipts.json").write_text('{"since": 1, "seen": {}}')
            for obj, key, value in [
                (relay, "HOME", home), (relay, "plugin_record", lambda: (folder, self.plugin)),
                (relay, "snapshot_path", lambda: home / "snap"),
                (relay, "running_path", lambda: home / "running"),
                (relay, "millis", lambda:100000),
                (relay, "process_snapshot", lambda *a, **k:(False,False)),
                (relay, "kettu_process", lambda:{"pid":1, "start":1}),
                (live, "supported", lambda:True)]:
                stack.enter_context(patch.object(obj, key, value))
            stream = live.Stream()
            stream.proc = Mock()
            stream.proc.poll.return_value = None
            stream.send = Mock()
            stack.enter_context(patch.object(live, "Stream", return_value=stream))
            stack.enter_context(patch("time.sleep", side_effect=lambda n: set_rows([]) if n == 1 else None))
            self.assertEqual(relay.drain("plugin"), 0)
            urls = [call.args[0] for call in stream.send.call_args_list]
            self.assertEqual(len(urls), 3)
            self.assertIn("state=running", urls[0])
            self.assertIn("notify?", urls[1])
            self.assertIn("state=end", urls[2])
            self.assertIsNone(stream.proc)

    def test_replay_on_sender_exit(self):
        stream = live.Stream()
        stream.send = Mock()
        stream.sync(self.items(), relay._digest)
        stream.proc = Mock()
        stream.proc.poll.return_value = 1
        stream.sync(self.items(), relay._digest)
        self.assertEqual(stream.send.call_count, 2)
