import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import bridge
import island_relay as relay


class ActivityTests(unittest.TestCase):
    def setUp(self):
        self.now = 500_000
        self.row = dict(id="a" * 32, at=self.now, sound=True, title="测试", body="验证通过")
        keys = set(relay.ACTIVITY_SETTINGS.values()) | {"completionDuration", "sessionOverview"}
        self.plugin = {"channelKinds": {"island": ["turnEnded"]}, "values": {},
                       "contents": {"settings": [{"key": k, "default": True} for k in keys]}}

    def decode(self, kind, **fields):
        return relay.decode({**self.row, "kind": kind, **fields}, self.now, 1, self.plugin)

    def test_activity_is_silent_scrubbed_and_gated(self):
        for kind, setting in relay.ACTIVITY_SETTINGS.items():
            with self.subTest(kind=kind):
                _, notice, sound = self.decode(kind, body="测试 https://example.com")
                self.assertEqual(notice.event, kind)
                query = parse_qs(urlsplit(bridge.notice_url(notice, sound)).query)
                self.assertNotIn("sound", query)
                self.assertNotIn("example.com", str(query))
                self.assertEqual(query["bundleId"], ["sh.kettu.app"])
                self.assertIsNone(self.decode(kind, at=self.now - 16_000))
                self.plugin["values"][setting] = False
                self.assertIsNone(self.decode(kind))
                self.plugin["values"].clear()
        self.plugin["values"]["preview"] = False
        self.assertIsNone(self.decode("progress"))
        self.assertEqual(self.decode("turnEnded", durationMs=9000)[1].summary, "")
        self.plugin["values"].clear()
        self.plugin["channelKinds"].clear()
        self.assertIsNone(self.decode("progress"))

    def test_legacy_plugin(self):
        self.plugin["contents"].clear()
        self.assertIsNone(self.decode("modelWait"))
        with patch.object(relay, "_snapshot_data") as snapshot:
            self.assertEqual(self.decode("turnEnded", durationMs=9000)[1].summary, "验证通过")
            snapshot.assert_not_called()

    def test_completion_details(self):
        doc = {"updatedAt": self.now, "summary": {"running": 2, "waiting": 0, "unread": 1}}
        with patch.object(relay, "_snapshot_data", return_value=(doc, {})), patch.object(
                relay, "kettu_process", return_value={"pid": 2, "start": 1}) as process:
            _, notice, sound = self.decode("turnEnded", durationMs=92000)
            self.assertTrue(sound)
            self.assertEqual(notice.summary, "耗时 1分32秒 · 2 运行中 · 0 待处理 · 1 未读 · 验证通过")
            self.plugin["values"] = {"sessionOverview": False, "completionDuration": False}
            self.assertEqual(self.decode("turnEnded", durationMs=92000)[1].summary, "验证通过")
            self.plugin["values"].clear()
            process.return_value = None
            self.assertEqual(self.decode("turnEnded", durationMs=True)[1].summary, "验证通过")
            process.return_value = {"pid": 3, "start": self.now}
            for timestamp in (self.now - 2000, self.now - 16000, self.now + 1, None):
                doc["updatedAt"] = timestamp
                self.assertEqual(self.decode("turnEnded")[1].summary, "验证通过")
            doc["updatedAt"] = self.now
            doc["summary"]["running"] = True
            self.assertEqual(self.decode("turnEnded")[1].summary, "验证通过")
        with patch.object(relay, "_snapshot_data", side_effect=ValueError):
            self.assertEqual(self.decode("turnEnded", durationMs=8000)[1].summary, "耗时 8秒 · 验证通过")
