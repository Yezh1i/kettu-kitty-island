import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import bridge
import island_relay as relay
import island_setup as setup


class TestIsland(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.key = "p000000000012"
        self.home = self.root / "relay"
        self.check = self.home / "check"
        self.kettu = self.root / "Kettu"
        self.folder = self.kettu / "marketplace/kettu-plugins" / self.key
        self.folder.mkdir(parents=True)
        self.file = self.folder / "storage.json"
        self.registry = self.kettu / "state/kettu-plugins.json"
        self.registry.parent.mkdir()
        self.plist = self.root / "jobs/island.plist"
        self.receipts = self.home / "receipts.json"
        self.now = relay.millis()
        self.state = {"since": self.now - 5000, "seen": {}}
        self.record = {"enabled": True, "installedAt": self.now - 5000,
                       "contents": {"name": "kitty-island"},
                       "channelKinds": {"island": list(relay.KINDS)[:-1]},
                       "source": {"kind": "local", "path": str(relay.ROOT / "kitty-island")}}
        self.register()
        for obj, attrs in (
            (relay, dict(HOME=self.home, KETTU=self.kettu)),
            (setup, dict(HOME=self.home, CHECK=self.check, PLIST=self.plist, RECEIPTS=self.receipts)),
            (bridge, dict(AUTOSTART=self.root / "old", ISLAND_AGENT=self.plist,
                          ISLAND_RECEIPTS=self.receipts)),
        ):
            ctx = patch.multiple(obj, **attrs)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.send = Mock()
        sleep = patch.object(relay.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def register(self):
        relay.save(self.registry, {"version": 1, "plugins": {self.key: self.record}})

    def event(self, i, kind="turnEnded", **kw):
        return dict({"id": "%032x" % i, "at": self.now, "kind": kind,
                     "sound": True, "title": "例子 · 已完成", "body": "构建成功"}, **kw)

    def dispatch(self, rows):
        self.check.mkdir(parents=True, exist_ok=True)
        relay.save(self.file, {relay.KEY: rows})
        return relay.dispatch(self.folder, self.state, self.send)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for the sandbox fixture")
    def test_js_to_sender(self):
        sample = subprocess.check_output(["node", str(relay.ROOT / "test_island.js")])
        self.assertEqual(self.dispatch(json.loads(sample)[relay.KEY]), 0)
        self.assertEqual([c.args[0].event for c in self.send.call_args_list],
                         ["end_turn", "waiting", "failed", "routine", "quota"])
        self.assertTrue(all(c.kwargs["require_sender"] for c in self.send.call_args_list))
        self.assertEqual(self.send.call_args_list[0].args[0].summary, "完成 内容")
        self.assertNotIn("示例", self.receipts.read_text())

    def test_merged_signals_and_replay(self):
        batch = [self.event(1), self.event(2)]
        def append(*args, **kwargs):
            relay.save(self.file, {relay.KEY: batch + [self.event(3)]})
        self.send.side_effect = append
        self.assertEqual(self.dispatch(batch), 0)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.send.call_args.args[0].name, "例子")
        self.state = relay.read_json(self.receipts)
        self.dispatch(batch)
        self.assertEqual(self.send.call_count, 3)

    def test_filter_and_expiry(self):
        self.record["channelKinds"]["island"] = ["turnEnded"]
        self.register()
        self.dispatch([None, {}, self.event(1, "permission"), self.event(2, "unknown"),
                       self.event(3, at=self.now-100000), self.event(4, at=self.now+90000),
                       self.event(5, id="wrong"), self.event(6, title="a"*129),
                       self.event(7, sound=1), self.event(8, body="\ud800"),
                       self.event(9, at=self.now-6000), self.event(10, body="api_key=example")])
        self.send.assert_called_once_with(bridge.Notice("end_turn", "例子"), sound=True, require_sender=True)

    def test_approval_is_not_forwarded(self):
        self.dispatch([self.event(1, "permission", body="sensitive command", request={"id":"x"})])
        self.send.assert_called_once_with(bridge.Notice("waiting", "例子"), sound=True, require_sender=True)

    def test_preferences_change_during_delivery(self):
        def hide(*args, **kwargs):
            self.record["values"] = {"preview": False, "sound": False}
            self.register()
        self.send.side_effect = hide
        self.dispatch([self.event(1), self.event(2)])
        self.assertEqual(self.send.call_args.args[0], bridge.Notice("end_turn"))
        self.assertFalse(self.send.call_args.kwargs["sound"])
        url = bridge.notice_url(bridge.Notice("test"), sound=False)
        self.assertNotIn("sound", parse_qs(urlsplit(url).query))
        self.record["enabled"] = False
        self.register()
        with self.assertRaises(ValueError):
            self.dispatch([self.event(3)])

    def test_strict_sender_retry(self):
        self.send.side_effect = [OSError(), subprocess.CalledProcessError(69, "helper"), None]
        self.assertEqual(self.dispatch([self.event(1)]), 0)
        self.assertEqual(self.send.call_count, 3)
        self.send.side_effect = OSError()
        self.assertEqual(self.dispatch([self.event(2)]), 1)
        self.assertEqual(self.send.call_count, 6)
        self.state = relay.read_json(self.receipts)
        self.dispatch([self.event(2)])
        self.assertEqual(self.send.call_count, 6)
        with patch.object(bridge, "SENDER", self.root / "absent"), patch.object(subprocess, "run") as run:
            with self.assertRaises(FileNotFoundError):
                bridge.deliver(bridge.Notice("test"), require_sender=True)
            run.assert_not_called()

    def test_uncertain_delivery_never_repeats_on_new_wake(self):
        self.send.side_effect = [subprocess.TimeoutExpired("helper", 8),
                                 subprocess.CalledProcessError(1, "helper")]
        self.assertEqual(self.dispatch([self.event(1), self.event(2)]), 1)
        self.state = relay.read_json(self.receipts)
        self.send.side_effect = None
        self.dispatch([self.event(1), self.event(2), self.event(3)])
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(set(self.state["seen"]), {"%032x" % 3})

    def test_file_boundary(self):
        self.file.symlink_to(self.registry)
        with self.assertRaises(OSError):
            relay.queue(self.file)
        self.file.unlink()
        self.file.write_bytes(b"0"*262145)
        with self.assertRaises(ValueError):
            relay.queue(self.file)

    def test_stage_only_allows_test(self):
        self.state["since"] = 0
        self.dispatch([self.event(1), self.event(2, "test")])
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.send.call_args.args[0].event, "test")
        self.assertIn("pluginTest", relay.read_json(self.receipts))

    def test_install_remove_and_cutover(self):
        def launch(*args, **kwargs):
            return int(args[0] == "print" and not self.plist.exists())
        with patch.object(setup, "ctl", side_effect=launch), patch.object(os, "umask"), \
                patch.object(subprocess, "run"), patch.object(os, "getuid", return_value=self.file.parent.stat().st_uid):
            setup.stage()
            spec = plistlib.loads(self.plist.read_bytes())
            self.assertNotIn("RunAtLoad", spec)
            self.assertNotIn("KeepAlive", spec)
            self.assertIn(str(self.folder), spec["WatchPaths"])
            self.assertFalse(bridge.plugin_active())
            self.assertTrue(setup.owned())
            with self.assertRaises(SystemExit):
                setup.enable()
            self.state = relay.read_json(self.receipts)
            self.dispatch([self.event(9, "test")])
            setup.enable()
            self.assertTrue(bridge.plugin_active())
            self.key = "p" + "b" * 12
            self.folder.with_name(self.key).mkdir()
            self.register()
            with self.assertRaisesRegex(SystemExit, "ID"):
                setup.main("status")
            setup.main("remove")
            self.assertFalse(self.plist.exists() or self.home.exists())

    def _enable_v2_manifest(self, **values):
        self.record["contents"]["settings"] = [
            {"key": "preview", "type": "boolean", "default": True},
            {"key": "sound", "type": "boolean", "default": True},
            {"key": "remoteWaiting", "type": "boolean", "default": True},
            {"key": "stuckMinutes", "type": "select", "default": "5"},
        ]
        self.record["values"] = dict(values)
        self.register()

    def _write_snapshot(self, hosts, active_sessions, updated_at=None):
        doc = {
            "version": 1,
            "appVersion": "0.1.70",
            "updatedAt": self.now if updated_at is None else updated_at,
            "quotaDisplayMode": "left",
            "summary": {"running": 0, "waiting": 0, "unread": 0},
            "hosts": hosts,
            "activeSessions": active_sessions,
        }
        relay.save(relay.snapshot_path(), doc)

    def _write_running(self, sessions=None, updated_at=None, graceful=False):
        doc = {
            "version": 1,
            "updatedAt": self.now if updated_at is None else updated_at,
            "gracefulShutdown": graceful,
            "sessions": sessions or [],
        }
        relay.save(relay.running_path(), doc)

    def test_quota_details_and_privacy(self):
        self.dispatch([
            self.event(1, "planLimits", title="5 小时限额已用 90%", body="alice@example.com · 14:00 重置"),
            self.event(2, "planLimits", title="Weekly limit reached", body="Personal · resets 18:00"),
            self.event(3, "planLimits", title="5 小时限额已用完", body="Alice Smith"),
        ])
        self.assertEqual(
            [c.args[0] for c in self.send.call_args_list],
            [
                bridge.Notice("quota", "5 小时限额已用 90%", "14:00 重置"),
                bridge.Notice("quota", "Weekly limit reached", "resets 18:00"),
                bridge.Notice("quota", "5 小时限额已用完", ""),
            ],
        )
        # Disabling preview after enqueue still strips details on relay decode.
        self.record["values"] = {"preview": False}
        self.register()
        self.dispatch([self.event(4, "planLimits", title="私人会话名", body="5 小时限额已用完，14:00 重置")])
        self.assertEqual(self.send.call_args.args[0], bridge.Notice("quota", "", ""))

    def test_remote_waiting_state_machine(self):
        hosts = [
            {"id": "local", "name": "Zoey", "platform": "darwin", "online": True},
            {"id": "r1", "name": "DevBox", "platform": "linux", "online": True},
            {"id": "r2", "name": "WinPC", "platform": "win32", "online": True},
        ]
        # 1. Old v1 plugin manifest (no remoteWaiting setting) must NOT trigger snapshot alerts.
        self._write_snapshot(hosts, [{
            "hostId": "r1", "hostName": "DevBox", "sessionId": "s1", "project": "App",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now, "phase": "permission", "activity": "Run command",
        }])
        self.check.mkdir(parents=True, exist_ok=True)
        self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 0)
        self.send.assert_not_called()

        # 2. v2 manifest first run records pre-existing remote wait as baseline (no replay storm).
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="0")
        self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 0)
        self.send.assert_not_called()
        self.assertTrue(self.state["remoteBaselineReady"])

        # 3. Local waiting excluded; new remote waiting with turn startedAt < since STILL alerts;
        #    sign_in gets dedicated event; same sessionId on different host alerts separately.
        self._write_snapshot(hosts, [
            {"hostId": "local", "hostName": "Zoey", "sessionId": "s-loc", "project": "Local",
             "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
             "startedAt": self.now, "phase": "permission", "activity": "Run command"},
            {"hostId": "r1", "hostName": "DevBox", "sessionId": "s1", "project": "App",
             "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
             "startedAt": self.now, "phase": "permission", "activity": "Run command"},
            {"hostId": "r1", "hostName": "DevBox", "sessionId": "s2", "project": "Backend",
             "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
             "startedAt": self.now - 90000, "phase": "permission", "activity": "Run command"},
            {"hostId": "r2", "hostName": "WinPC", "sessionId": "s2", "project": "Auth",
             "status": "sign_in", "waitingForUser": True, "waitingKind": "sign_in",
             "startedAt": self.now - 90000, "phase": "sign_in", "activity": "Sign in required"},
        ])
        self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 0)
        self.assertEqual([c.args[0].event for c in self.send.call_args_list], ["remote_waiting", "remote_signin"])
        self.assertIn("DevBox", self.send.call_args_list[0].args[0].name)
        self.assertIn("WinPC", self.send.call_args_list[1].args[0].name)
        # Receipts must not contain plaintext host names, project names, or session IDs.
        raw_receipts = self.receipts.read_text()
        for secret in ("DevBox", "WinPC", "Backend", "s2"):
            self.assertNotIn(secret, raw_receipts)

        # 4. Async enrichment of waitingKind/startedAt on same continuous wait does NOT duplicate.
        self._write_snapshot(hosts, [
            {"hostId": "r1", "hostName": "DevBox", "sessionId": "s2", "project": "Backend",
             "status": "waiting", "waitingForUser": True, "waitingKind": "app",
             "startedAt": self.now + 500, "phase": "permission", "activity": "App permission"},
        ])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 2)

        # 5. Host disconnects -> paused -> reconnects with same wait -> STILL no duplicate.
        hosts_off = [hosts[0], dict(hosts[1], online=False), hosts[2]]
        self._write_snapshot(hosts_off, [])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self._write_snapshot(hosts, [
            {"hostId": "r1", "hostName": "DevBox", "sessionId": "s2", "project": "Backend",
             "status": "waiting", "waitingForUser": True, "waitingKind": "app",
             "startedAt": self.now + 500, "phase": "permission", "activity": "App permission"},
        ])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 2)

        # 6. Wait finishes while host online -> next fresh wait in same session alerts again (with preview=False).
        self._write_snapshot(hosts, [])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="0", preview=False)
        self._write_snapshot(hosts, [
            {"hostId": "r1", "hostName": "DevBox", "sessionId": "s2", "project": "SecretProj",
             "status": "waiting", "waitingForUser": True, "waitingKind": "question",
             "startedAt": self.now + 1000, "phase": "question", "activity": "Question"},
        ])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.send.call_args.args[0], bridge.Notice("remote_waiting", "远程主机"))

        # 7. Unchecking permission channel disables remote waiting alerts.
        self.record["channelKinds"]["island"] = ["turnEnded"]
        self.register()
        self._write_snapshot(hosts, [
            {"hostId": "r1", "hostName": "DevBox", "sessionId": "s3", "project": "App",
             "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
             "startedAt": self.now + 2000, "phase": "permission", "activity": "Run command"},
        ])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 3)

    def test_activity_stall_liveness_and_sleep_guard(self):
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="3")
        self.check.mkdir(parents=True, exist_ok=True)
        hosts = [{"id": "local", "name": "Zoey", "platform": "darwin", "online": True}]
        clock = [self.now]

        def run_step():
            with patch.object(relay, "millis", side_effect=lambda: clock[0]):
                return relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)

        # 1. Generic activities and non-tool phases are ignored.
        self._write_snapshot(hosts, [
            {"hostId": "local", "hostName": "Zoey", "sessionId": "s-think", "project": "P",
             "status": "running", "waitingForUser": False, "startedAt": clock[0] - 900_000,
             "phase": "think", "activity": "Thinking", "plan": None},
            {"hostId": "local", "hostName": "Zoey", "sessionId": "s-work", "project": "P",
             "status": "running", "waitingForUser": False, "startedAt": clock[0] - 900_000,
             "phase": "execute", "activity": "Working", "plan": None},
        ])
        run_step()
        self.assertEqual(self.state["toolWatch"], {})

        # 2. First observation starts timer from NOW (even when turn startedAt is already old).
        tool_sess = {
            "hostId": "local", "hostName": "Zoey", "sessionId": "s-run", "project": "Kitty",
            "status": "running", "waitingForUser": False, "startedAt": clock[0] - 900_000,
            "phase": "execute", "activity": "Run command", "plan": {"done": 1, "total": 3},
        }
        self._write_snapshot(hosts, [tool_sess])
        self._write_running([{"sessionId": "s-run", "startedAt": clock[0] - 900_000, "waitingForUser": False}],
                            updated_at=clock[0])
        run_step()
        self.send.assert_not_called()
        self.assertEqual(len(self.state["toolWatch"]), 1)

        # 3. Advance 1 minute + sleep gap of 10 minutes -> gap excluded, must NOT alert yet.
        clock[0] += 60_000
        self._write_running([{"sessionId": "s-run", "startedAt": tool_sess["startedAt"], "waitingForUser": False}],
                            updated_at=clock[0])
        run_step()
        self.send.assert_not_called()
        clock[0] += 600_000  # sleep > 150s
        self._write_running([{"sessionId": "s-run", "startedAt": tool_sess["startedAt"], "waitingForUser": False}],
                            updated_at=clock[0])
        run_step()
        self.send.assert_not_called()

        # 4. Plan key order change does NOT reset timer; 2 more minutes reaches 3m threshold -> alerts once!
        tool_reordered = dict(tool_sess, plan={"total": 3, "done": 1})
        self._write_snapshot(hosts, [tool_reordered], updated_at=clock[0])
        for _ in range(2):
            clock[0] += 60_000
            self._write_running([{"sessionId": "s-run", "startedAt": tool_sess["startedAt"], "waitingForUser": False}],
                                updated_at=clock[0])
            run_step()
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.send.call_args.args[0].event, "stuck")
        self.assertIn("Run command", self.send.call_args.args[0].summary)
        # Next minute does not duplicate.
        clock[0] += 60_000
        self._write_running([{"sessionId": "s-run", "startedAt": tool_sess["startedAt"], "waitingForUser": False}],
                            updated_at=clock[0])
        run_step()
        self.assertEqual(self.send.call_count, 1)

        # 5. Kettu crash (process dead with stale online snapshot) clears watch and never alerts.
        tool_sess2 = dict(tool_sess, sessionId="s-dead", activity="Edit foo.py")
        self._write_snapshot(hosts, [tool_sess2], updated_at=clock[0])
        with patch.object(relay, "millis", side_effect=lambda: clock[0]):
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: False)
        self.assertEqual(self.state["toolWatch"], {})
        self.assertEqual(self.send.call_count, 1)

        # 6. gracefulShutdown=True also clears watch and never alerts.
        self._write_running([{"sessionId": "s-dead"}], updated_at=clock[0], graceful=True)
        run_step()
        self.assertEqual(self.state["toolWatch"], {})
        self.assertEqual(self.send.call_count, 1)

    def test_snapshot_isolation_uncertain_retry_and_v1_migration(self):
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="0")
        self.check.mkdir(parents=True, exist_ok=True)
        # Corrupt snapshot must actually be read and must not block plugin queue delivery.
        relay.snapshot_path().write_text("{corrupt")
        with patch.object(relay, "_snapshot_data", wraps=relay._snapshot_data) as reader:
            self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 0)
            reader.assert_called_once()
        self.assertEqual(self.dispatch([self.event(1)]), 0)
        self.assertEqual(self.send.call_count, 1)

        # Establish baseline, then inject new remote wait with TimeoutExpired -> marked uncertain, never retried >90s later.
        hosts = [{"id": "r1", "name": "Box", "platform": "linux", "online": True}]
        self._write_snapshot(hosts, [])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self._write_snapshot(hosts, [{
            "hostId": "r1", "hostName": "Box", "sessionId": "s-timeout", "project": "P",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now, "phase": "permission", "activity": "Run command",
        }])
        self.send.side_effect = subprocess.TimeoutExpired("helper", 8)
        self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 0)
        self.assertEqual(self.send.call_count, 2)
        self.send.side_effect = None
        # Even 120s later, same wait is still uncertain and NOT repeated.
        with patch.object(relay, "millis", return_value=self.now + 120_000):
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 2)

        # v1 receipts migration preserves existing timestamps and future schema versions are kept intact.
        v1 = {"since": 12345, "seen": {"a" * 32: 12346}, "pluginTest": 12340, "localTest": 12330, "lastSent": 12349}
        migrated = relay.normalize_state(dict(v1))
        self.assertEqual(migrated["schemaVersion"], 2)
        for k in ("since", "pluginTest", "localTest", "lastSent"):
            self.assertEqual(migrated[k], v1[k])
        future = relay.normalize_state({"schemaVersion": 99, "since": 1, "seen": {}, "futureFlag": "keep"})
        self.assertEqual(future["schemaVersion"], 99)
        self.assertEqual(future["futureFlag"], "keep")

    def test_quota_account_keyword_collision_and_normalized_credentials(self):
        self.dispatch([
            self.event(1, "planLimits", title="**password**：dummy", body="Alice Limited · 14:00 重置"),
            self.event(2, "planLimits", title="5 小时限额已用完", body="Alice Unlimited · 14:00 重置"),
            self.event(3, "planLimits", title="5 小时限额已用完", body="Wang Limited"),
            self.event(4, "planLimits", title="5 小时限额已用完", body="Alice 工作账号 10:00"),
            self.event(5, "turnEnded", title="联系 alice@**example**.com", body="**passwd**：secret"),
        ])
        self.assertEqual(
            [c.args[0] for c in self.send.call_args_list],
            [
                bridge.Notice("quota", "", "14:00 重置"),
                bridge.Notice("quota", "5 小时限额已用完", "14:00 重置"),
                bridge.Notice("quota", "5 小时限额已用完", ""),
                bridge.Notice("quota", "5 小时限额已用完", ""),
                bridge.Notice("end_turn", "联系", ""),
            ],
        )

    def test_capacity_no_replay_storms(self):
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="3")
        self.check.mkdir(parents=True, exist_ok=True)
        hosts = [{"id": "local", "name": "Zoey", "platform": "darwin", "online": True},
                 {"id": "r1", "name": "Farm", "platform": "linux", "online": True}]
        # 129 pre-existing remote waits -> baseline caps at 128 without ever replaying across 30 wakes!
        waits_129 = [{
            "hostId": "r1", "hostName": "Farm", "sessionId": f"rw-{i}", "project": "P",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now, "phase": "permission", "activity": "Run command",
        } for i in range(129)]
        self._write_snapshot(hosts, waits_129)
        for _ in range(30):
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 0)
        self.assertTrue(self.state["remoteCapacityDegraded"])

        # Drop to 120 waits -> recovers cleanly without replaying any of the remaining waits!
        self._write_snapshot(hosts, waits_129[:120])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 0)
        self.assertFalse(self.state["remoteCapacityDegraded"])

        # 65 sustained running tools -> capped at 64, alerts at most 64 total across 40 wakes (zero rotation storm)!
        tools_65 = [{
            "hostId": "local", "hostName": "Zoey", "sessionId": f"tw-{i}", "project": "P",
            "status": "running", "waitingForUser": False, "startedAt": self.now,
            "phase": "execute", "activity": "Run command", "plan": None,
        } for i in range(65)]
        clock = [self.now]
        self._write_snapshot(hosts, tools_65, updated_at=clock[0])
        with patch.object(relay, "millis", side_effect=lambda: clock[0]):
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
            for _ in range(40):
                clock[0] += 60_000
                relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 64)

    def test_first_wait_after_enable_and_disable_reenable_and_restart_and_reconnect(self):
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="3")
        self.home.mkdir(parents=True, exist_ok=True)
        self.check.mkdir(parents=True, exist_ok=True)
        hosts = [{"id": "r1", "name": "Box", "platform": "linux", "online": True, "running": 0, "waiting": 0, "unread": 0}]
        self._write_snapshot(hosts, [], updated_at=self.now)
        relay.save(self.receipts, {"since": 0, "seen": {}, "pluginTest": self.now})
        with patch.object(relay, "kettu_process", return_value={"pid": 100, "start": self.now - 10_000}):
            setup.enable()
        self.state = relay.read_json(self.receipts)
        self.assertTrue(self.state["remoteBaselineReady"])

        # 1. Very first remote approval after enable() delivers immediately (not swallowed as baseline)!
        wait_row = {
            "hostId": "r1", "hostName": "Box", "sessionId": "first-1", "project": "App",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now + 50, "phase": "permission", "activity": "Run command",
        }
        self._write_snapshot([dict(hosts[0], waiting=1)], [wait_row], updated_at=self.now + 100)
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 100, "start": self.now - 10_000})
        self.assertEqual(self.send.call_count, 1)

        # 2. Reconnect empty-feed window: repeated reads of the SAME empty snapshot never consume grace -> NO duplicate!
        self._write_snapshot([dict(hosts[0], online=False)], [], updated_at=self.now + 200)
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 100, "start": self.now - 10_000})
        self._write_snapshot([dict(hosts[0], online=True, running=0, waiting=0, unread=0)], [], updated_at=self.now + 300)
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 100, "start": self.now - 10_000})
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 100, "start": self.now - 10_000})
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 100, "start": self.now - 10_000})
        self._write_snapshot([dict(hosts[0], online=True, waiting=1)], [wait_row], updated_at=self.now + 400)
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 100, "start": self.now - 10_000})
        self.assertEqual(self.send.call_count, 1)

        # 3. Kettu restarts (3s stale snapshot OR PID reuse with shifted start) -> rejected!
        old_snap_wait = dict(wait_row, sessionId="stale-from-old-proc")
        self._write_snapshot([dict(hosts[0], waiting=1)], [old_snap_wait], updated_at=self.now + 17_000)
        # New PID started at now + 20_000 -> snapshot from 3s earlier is rejected!
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 200, "start": self.now + 20_000})
        # Same PID reused with shifted start at now + 20_000 -> also rejected!
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: {"pid": 100, "start": self.now + 20_000})
        self.assertEqual(self.send.call_count, 1)

        # Fresh first run with kettuProc=None rejects pre-start stale snapshot too!
        fresh_state = relay.normalize_state({"since": self.now - 5000, "seen": {}})
        relay.dispatch(self.folder, fresh_state, self.send, is_alive=lambda: {"pid": 200, "start": self.now + 20_000})
        self.assertEqual(fresh_state["toolWatch"], {})
        self.assertFalse(fresh_state["remoteBaselineReady"])
        self.assertEqual(self.send.call_count, 1)

        # 4. Disabling plugin clears live snapshot state inside drain().
        self.record["enabled"] = False
        self.register()
        self.assertEqual(relay.drain(self.key), 0)
        cleared = relay.read_json(self.receipts)
        self.assertFalse(cleared["remoteBaselineReady"])
        self.assertEqual(cleared["remoteWaiting"], {})
        self.assertEqual(cleared["toolWatch"], {})

    def test_snapshot_changes_during_delivery_and_receipt_save_failure_and_threshold_uncertain(self):
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="5")
        self.check.mkdir(parents=True, exist_ok=True)
        hosts = [{"id": "r1", "name": "Box", "platform": "linux", "online": True, "waiting": 2}]
        self._write_snapshot(hosts, [])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        wait_a = {
            "hostId": "r1", "hostName": "Box", "sessionId": "a", "project": "A",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now, "phase": "permission", "activity": "Run command",
        }
        wait_b = dict(wait_a, sessionId="b", project="B")
        wait_c0 = dict(wait_a, sessionId="c0", project="C0")
        self._write_snapshot(hosts, [wait_a, wait_b, wait_c0])

        # While delivering A, user resolves BOTH B and C0 in snapshot -> neither B nor C0 is sent!
        def resolve_bc(*args, **kwargs):
            self._write_snapshot([dict(hosts[0], waiting=0)], [], updated_at=self.now + 500)
        self.send.side_effect = resolve_bc
        self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 0)
        self.assertEqual(self.send.call_count, 1)

        # Receipt save failure during delivery must NOT return 0 and leaves 'dispatching' -> promoted to 'uncertain' next wake!
        self.send.side_effect = None
        wait_c = dict(wait_a, sessionId="c", project="C")
        self._write_snapshot([dict(hosts[0], waiting=1)], [wait_c], updated_at=self.now + 600)
        real_save = relay.save
        calls = [0]
        def fail_second_save(path, obj):
            calls[0] += 1
            if calls[0] == 2:
                raise OSError("disk full")
            return real_save(path, obj)
        with patch.object(relay, "save", side_effect=fail_second_save):
            self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 1)
        self.assertEqual(self.send.call_count, 2)
        # Reload persisted receipts (which recorded 'dispatching' pre-handoff) -> next wake promotes to 'uncertain' and NEVER resends!
        persisted = relay.read_json(self.receipts)
        self.assertEqual(relay.dispatch(self.folder, persisted, self.send, is_alive=lambda: True), 0)
        self.assertEqual(self.send.call_count, 2)

        # Threshold change does NOT replay an uncertain tool stall!
        clock = [self.now]
        tool = {
            "hostId": "r1", "hostName": "Box", "sessionId": "t1", "project": "T",
            "status": "running", "waitingForUser": False, "startedAt": clock[0],
            "phase": "execute", "activity": "Run command", "plan": None,
        }
        self._write_snapshot([dict(hosts[0], running=1, waiting=0)], [tool], updated_at=clock[0])
        with patch.object(relay, "millis", side_effect=lambda: clock[0]):
            relay.dispatch(self.folder, persisted, self.send, is_alive=lambda: True)
            self.send.side_effect = subprocess.TimeoutExpired("helper", 8)
            for _ in range(5):
                clock[0] += 60_000
                relay.dispatch(self.folder, persisted, self.send, is_alive=lambda: True)
            self.assertEqual(self.send.call_count, 3)
            self.send.side_effect = None
            # Lower threshold from 5 -> 3 -> uncertain entry must NOT replay!
            self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="3")
            clock[0] += 60_000
            relay.dispatch(self.folder, persisted, self.send, is_alive=lambda: True)
            clock[0] += 60_000
            relay.dispatch(self.folder, persisted, self.send, is_alive=lambda: True)
            clock[0] += 60_000
            relay.dispatch(self.folder, persisted, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 3)

    def test_setup_reload_v1_to_v2_and_rollback(self):
        self.home.mkdir(parents=True, exist_ok=True)
        self.check.mkdir(parents=True, exist_ok=True)
        self.plist.parent.mkdir(parents=True, exist_ok=True)
        old_receipts = {"since": self.now - 1000, "seen": {}, "pluginTest": self.now - 2000, "lastSent": self.now - 500}
        relay.save(self.receipts, old_receipts)
        v1_bytes = plistlib.dumps(setup.specification_v1(self.folder))
        self.plist.write_bytes(v1_bytes)

        with patch.object(os, "umask"), patch.object(subprocess, "run"), \
                patch.object(os, "getuid", return_value=self.file.parent.stat().st_uid):
            self.assertEqual(setup.owned_info()[:2], ("v1", self.key))
            # Single bootstrap failure -> recovers old v1 plist and reports recovery.
            calls = []
            def fail_once(*args, **kwargs):
                calls.append(args)
                if args[0] == "print":
                    return 0
                if args[0] == "bootstrap" and len([c for c in calls if c[0] == "bootstrap"]) == 1:
                    raise subprocess.CalledProcessError(1, "launchctl")
                return 0
            with patch.object(setup, "ctl", side_effect=fail_once):
                with self.assertRaisesRegex(RuntimeError, "已恢复旧版启动项"):
                    setup.reload_job()
            self.assertEqual(self.plist.read_bytes(), v1_bytes)

            # Double bootstrap failure -> explicitly reports recovery ALSO failed!
            def fail_both(*args, **kwargs):
                if args[0] == "print":
                    return 0 if kwargs.get("check") is False and len(calls) < 10 else 1
                if args[0] == "bootstrap":
                    if kwargs.get("check", True):
                        raise subprocess.CalledProcessError(1, "launchctl")
                    return 1
                return 0
            with patch.object(setup, "ctl", side_effect=fail_both):
                with self.assertRaisesRegex(RuntimeError, "未能完整恢复"):
                    setup.reload_job()

            # Successful reload upgrades v1 -> v2 and keeps receipts intact.
            with patch.object(setup, "ctl", return_value=0):
                setup.reload_job()
            self.assertEqual(setup.owned_info()[:2], ("v2", self.key))
            spec = plistlib.loads(self.plist.read_bytes())
            self.assertEqual(spec["StartInterval"], 60)
            self.assertIn(str(relay.snapshot_path()), spec["WatchPaths"])
            after = relay.read_json(self.receipts)
            self.assertEqual(after["since"], old_receipts["since"])
            self.assertEqual(after["pluginTest"], old_receipts["pluginTest"])

            # Rollback BOTH plist and receipts when receipts save fails after v2 bootstrap!
            self.plist.write_bytes(v1_bytes)
            relay.save(self.receipts, old_receipts)
            old_rec_bytes = self.receipts.read_bytes()
            with patch.object(setup, "ctl", return_value=0), \
                    patch.object(relay, "save", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(RuntimeError, "已恢复旧版启动项和回执"):
                    setup.reload_job()
            self.assertEqual(self.plist.read_bytes(), v1_bytes)
            self.assertEqual(self.receipts.read_bytes(), old_rec_bytes)

            # Unloaded original job + new bootstrap succeeded + save failed + new bootout failed -> MUST NOT report success!
            print_calls = []
            def track_fail_unload(*args, **kwargs):
                if args[0] == "print":
                    rc = 1 if not print_calls else 0
                    print_calls.append(rc)
                    return rc
                if args[0] == "bootout":
                    return 1
                return 0
            with patch.object(setup, "ctl", side_effect=track_fail_unload), \
                    patch.object(relay, "save", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(RuntimeError, "未能完整恢复"):
                    setup.reload_job()
            self.assertEqual(self.plist.read_bytes(), v1_bytes)
            self.assertEqual(self.receipts.read_bytes(), old_rec_bytes)

    def test_paused_eviction_protection_tool_reconnect_and_plugin_queue_prepersist(self):
        self._enable_v2_manifest(remoteWaiting=True, stuckMinutes="3")
        self.check.mkdir(parents=True, exist_ok=True)
        h_r1 = {"id": "r1", "name": "Farm1", "platform": "linux", "online": True, "waiting": 127}
        h_r2 = {"id": "r2", "name": "Farm2", "platform": "linux", "online": True, "waiting": 1}
        # 127 baseline on r1 + 1 alerted A on r2 -> r2 goes offline (paused) -> B arrives on r1 -> A must NOT be evicted or re-alerted!
        base_127 = [{
            "hostId": "r1", "hostName": "Farm1", "sessionId": f"b-{i}", "project": "P",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now, "phase": "permission", "activity": "Run command",
        } for i in range(127)]
        wait_a = {
            "hostId": "r2", "hostName": "Farm2", "sessionId": "A", "project": "A",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now, "phase": "permission", "activity": "Run command",
        }
        wait_b = {
            "hostId": "r1", "hostName": "Farm1", "sessionId": "B", "project": "B",
            "status": "waiting", "waitingForUser": True, "waitingKind": "permission",
            "startedAt": self.now, "phase": "permission", "activity": "Run command",
        }
        self._write_snapshot([h_r1, h_r2], base_127)
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self._write_snapshot([h_r1, h_r2], base_127 + [wait_a])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 1)  # A alerted
        # r2 offline -> A paused; B arrives -> capacity full (128), A is NOT evicted!
        self._write_snapshot([h_r1, dict(h_r2, online=False)], base_127 + [wait_b])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        # B ends, r2 reconnects with A still waiting -> A is NOT re-alerted!
        self._write_snapshot([h_r1, h_r2], base_127 + [wait_a])
        relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 1)

        # Remote tool stall alerted -> host offline -> reconnects with same sig -> NOT re-alerted!
        clock = [self.now]
        tool = {
            "hostId": "r2", "hostName": "Farm2", "sessionId": "t-rec", "project": "T",
            "status": "running", "waitingForUser": False, "startedAt": clock[0],
            "phase": "execute", "activity": "Run command", "plan": None,
        }
        self._write_snapshot([h_r1, h_r2], [tool], updated_at=clock[0])
        with patch.object(relay, "millis", side_effect=lambda: clock[0]):
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
            for _ in range(3):
                clock[0] += 60_000
                relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
            self.assertEqual(self.send.call_count, 2)
            # All hosts offline -> then r2 reconnects with empty snapshot (read twice!) -> then same tool returns -> NO duplicate!
            clock[0] += 60_000
            self._write_snapshot([dict(h_r1, online=False), dict(h_r2, online=False)], [], updated_at=clock[0])
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
            clock[0] += 60_000
            self._write_snapshot([h_r1, dict(h_r2, online=True, running=0, waiting=0, unread=0)], [], updated_at=clock[0])
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
            relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
            clock[0] += 60_000
            self._write_snapshot([h_r1, dict(h_r2, online=True, running=1, waiting=0, unread=0)], [tool], updated_at=clock[0])
            for _ in range(4):
                clock[0] += 60_000
                relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True)
        self.assertEqual(self.send.call_count, 2)

        # Ordinary plugin queue post-send receipt save failure -> queueDispatching prevents duplicate on next wake!
        real_save = relay.save
        ev = self.event(77)
        relay.save(self.file, {relay.KEY: [ev]})
        calls = [0]
        def fail_post_save(path, obj):
            calls[0] += 1
            if calls[0] == 2:
                raise OSError("disk full")
            return real_save(path, obj)
        with patch.object(relay, "save", side_effect=fail_post_save):
            self.assertEqual(relay.dispatch(self.folder, self.state, self.send, is_alive=lambda: True), 1)
        self.assertEqual(self.send.call_count, 3)
        persisted = relay.read_json(self.receipts)
        self.assertIn(ev["id"], persisted["queueDispatching"])
        self.assertEqual(relay.dispatch(self.folder, persisted, self.send, is_alive=lambda: True), 0)
        self.assertEqual(self.send.call_count, 3)
