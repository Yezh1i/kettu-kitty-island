"""macOS 发送器隔离测试。真实 AppKit 事件循环，出站 NSWorkspace 只用替身。"""
import os
import plistlib
import select
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import build_sender as builder


SID = "87654321-1a2b-3c4d-abcd-1234567890ab"
BUNDLE = "bundleId=sh.kettu.app"
LINK = "openUrl=" + quote("kettukittyisland://session/" + SID, safe="")
NOTIFY = "kittytools://notify?title=test&body=ok&level=success&duration=5&"
ACTIVITY = "kittytools://activity?id=" + "a1" * 16
RUNNING = ACTIVITY + "&state=running&title=test&body=ok&"
END = ACTIVITY + "&state=end"


# 在测试编译单元里遮蔽 AppKit.NSWorkspace，绝不把合成活动或回跳送给真实应用。
WORKSPACE = r"""
import AppKit
@MainActor final class NSWorkspace {
    static let shared = NSWorkspace()
    typealias OpenConfiguration = AppKit.NSWorkspace.OpenConfiguration
    func urlForApplication(withBundleIdentifier id: String) -> URL? {
        precondition(id == "com.yy.kitty-tools.native")
        return URL(fileURLWithPath: "/Applications/TestKitty.app")
    }
    func open(_ urls: [URL], withApplicationAt app: URL, configuration: OpenConfiguration,
              completionHandler: @escaping @Sendable (NSRunningApplication?, Error?) -> Void) {
        precondition(!configuration.addsToRecentItems && urls.count == 1)
        let url = urls[0]
        if url.scheme == "kettu" {
            precondition(!NSApp.isActive && NSApp.activationPolicy() == .prohibited)
            precondition(app.path == "/Applications/Kettu.app" && configuration.activates)
            let marker = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("jump")
            try! Data((String(getpid()) + " " + url.absoluteString).utf8).write(to: marker, options: .atomic)
        } else {
            precondition(url.scheme == "kittytools" && !configuration.activates)
            precondition(app.path == "/Applications/TestKitty.app")
        }
        if url.query?.contains("title=hang") == true { return }
        completionHandler(url.query?.contains("title=fail") == true ? nil : .current, nil)
        completionHandler(nil, nil) // 不能给下一行多回一次 ERR
    }
}
"""


@unittest.skipUnless(sys.platform == "darwin", "需要 AppKit")
class SenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.scheme = "senderprobe" + uuid.uuid4().hex
        cls.probe = cls.root / "Probe.app"
        cls.binary = cls.probe / "Contents/MacOS/Probe"
        cls.binary.parent.mkdir(parents=True)
        info = dict(builder.METADATA, CFBundleIdentifier="local." + cls.scheme, CFBundleExecutable="Probe",
                    CFBundleURLTypes=[dict(CFBundleTypeRole="Viewer", CFBundleURLSchemes=[cls.scheme])])
        (cls.probe / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        source = (builder.ROOT / "sender.swift").read_text()
        (cls.root / "main.swift").write_text(source.replace("kettukittyisland://", cls.scheme + "://"))
        (cls.root / "Mock.swift").write_text(WORKSPACE)
        subprocess.run(["/usr/bin/xcrun", "swiftc", "-swift-version", "6", "-warnings-as-errors",
                        "-target", os.uname().machine + "-apple-macosx15.0",
                        "main.swift", "Mock.swift", "-o", str(cls.binary)], cwd=cls.root, check=True)
        subprocess.run(["/usr/bin/codesign", "--sign", "-", str(cls.probe)], check=True)

    def stream(self):
        proc = subprocess.Popen([str(self.binary), "--stream"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, bufsize=0)
        def cleanup():
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
        self.addCleanup(cleanup)
        return proc

    def read_reply(self, proc):
        self.assertTrue(select.select([proc.stdout], [], [], 4)[0], "未及时 flush")
        return proc.stdout.readline()

    def test_frames(self):
        both = BUNDLE + "&" + LINK
        good = [END, NOTIFY + BUNDLE + "&sound=1", RUNNING + LINK + "&progress=0",
                RUNNING + both + "&progress=1", RUNNING + BUNDLE + "&progress=0.35",
                NOTIFY + LINK, NOTIFY + both + "&sound=1"]
        bad = [END + "&title=test", END + "&" + BUNDLE, END + "&state=end",
               END.replace("a1", "A1"), END.replace("a1", "a"), END.replace("end", "done"),
               RUNNING + BUNDLE + "&sound=1", NOTIFY + BUNDLE + "&sound=0",
               NOTIFY + BUNDLE + "&duration=1", NOTIFY.replace("success", "other") + BUNDLE,
               NOTIFY.replace("duration=5", "duration=inf") + BUNDLE,
               NOTIFY.replace("title=test", "title=%FF") + BUNDLE, NOTIFY + "bundleId",
               NOTIFY.replace("notify", "bad@notify") + BUNDLE, NOTIFY + BUNDLE + "#",
               NOTIFY.replace("test", "fail") + BUNDLE, NOTIFY + BUNDLE + "&url=evil",
               RUNNING.replace("title=test&", "") + LINK, RUNNING.replace("body=ok&", "") + BUNDLE]
        for prefix in (NOTIFY, RUNNING):
            bad.extend(prefix + item for item in (
                "", both.replace("sh.kettu.app", "sh.other"), both + "&" + LINK,
                both + "&" + BUNDLE, both + "%3Fquery", BUNDLE + "&openUrl=https://example.org/",
                LINK.replace(SID, "invalid"), LINK + "%2F", LINK + "%23fragment",
                LINK.replace("kettukittyisland", "kettu"), LINK.replace("session", "user%40session")))
        bad.extend(RUNNING + BUNDLE + "&progress=" + p for p in ("NaN", "inf", "-1", "1.1", "0x1", ""))
        lines = [s.replace("kettukittyisland", self.scheme).encode() for s in good + bad]
        lines.extend([b"", b"\xff", b"x" * 10000, END.encode()])
        proc = self.stream()
        stdout, _ = proc.communicate(b"\r\n".join(lines), timeout=6)
        self.assertEqual(stdout, b"OK\n" * len(good) + b"ERR\n" * (len(bad) + 3) + b"OK\n")
        self.assertEqual(proc.returncode, 0)

    def test_once_and_legacy(self):
        both = NOTIFY + BUNDLE + "&" + LINK.replace("kettukittyisland", self.scheme)
        for args, body, code in [(["--stdin"], NOTIFY + BUNDLE, 0), ([NOTIFY + BUNDLE], "", 0),
                                 (["--stdin"], both, 0), ([both], "", 64),
                                 (["--stdin"], "bad", 64), ([END], "", 64), (["--foo"], "", 64)]:
            result = subprocess.run([str(self.binary), *args], input=body.encode(),
                                    capture_output=True, timeout=4)
            self.assertEqual((result.returncode, result.stdout), (code, b""))

    def test_timeout_is_never_retryable(self):
        hang = (NOTIFY.replace("test", "hang") + BUNDLE + "\n").encode()
        for mode in ("--stream", "--stdin"):
            with self.subTest(mode=mode):
                start = time.monotonic()
                result = subprocess.run([str(self.binary), mode], input=hang,
                                        capture_output=True, timeout=9)
                self.assertGreaterEqual(time.monotonic() - start, 5.9)
                self.assertEqual((result.returncode, result.stdout), (1, b""))

    @unittest.skipUnless(builder.KETTU.is_dir(), "回跳检查需要本机 Kettu 包标识")
    def test_launch_services_cold_then_stream(self):
        marker = self.root / "jump"

        def jump():
            marker.unlink(missing_ok=True)
            subprocess.run(["/usr/bin/open", "-a", str(self.probe), self.scheme + "://session/" + SID],
                           timeout=5, check=True)
            deadline = time.monotonic() + 4
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            pid, target = marker.read_text().split()
            self.assertEqual(target, "kettu://session/" + SID)
            return int(pid)

        cold = jump()
        proc = self.stream()
        proc.stdin.write((END + "\n").encode())
        self.assertEqual(self.read_reply(proc), b"OK\n")
        self.assertNotEqual(cold, proc.pid)
        self.assertEqual(jump(), proc.pid)
        proc.stdin.write(b"invalid\n")
        self.assertEqual(self.read_reply(proc), b"ERR\n")
        start = time.monotonic()
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=4), 0)
        self.assertGreaterEqual(time.monotonic() - start, 0.75)


@unittest.skipUnless(sys.platform == "darwin" and builder.KETTU.is_dir(), "需要 macOS 和 Kettu 图标")
class BuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.template = Path(temp.name).resolve() / "template.app"
        builder._compile(cls.template)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.target = self.root / (builder.NAME + ".app")
        self.info = self.target / "Contents/Info.plist"
        for name, value in (("ROOT", self.root), ("_compile", lambda path: shutil.copytree(self.template, path))):
            replacement = patch.object(builder, name, value)
            replacement.start()
            self.addCleanup(replacement.stop)
        builder.build()
        self.original = self.target.stat().st_ino

    def test_localized_jump_name(self):
        info = plistlib.loads(self.info.read_bytes())
        self.assertEqual(info["CFBundleDisplayName"], self.target.stem)
        for language in ("zh-Hans", "en"):
            strings = self.target / "Contents/Resources" / (language + ".lproj") / "InfoPlist.strings"
            self.assertEqual(plistlib.loads(strings.read_bytes())["CFBundleDisplayName"], "Kettu")

    def test_upgrade_and_rollback(self):
        previous = plistlib.loads(self.info.read_bytes())
        previous.pop("CFBundleURLTypes")
        previous.pop("LSBackgroundOnly")
        previous.update(CFBundleShortVersionString="1.0", CFBundleVersion="1")
        self.check_upgrade_and_rollback(previous)

    def test_upgrade_from_2_0_0_and_rollback(self):
        previous = plistlib.loads(self.info.read_bytes())
        previous.update(CFBundleShortVersionString="2.0.0", CFBundleVersion="2")
        self.check_upgrade_and_rollback(previous)

    def check_upgrade_and_rollback(self, previous):
        self.info.write_bytes(plistlib.dumps(previous))
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(self.target)], check=True)
        with self.assertRaises(SystemExit):
            builder.build()
        builder.build(upgrade=True)
        self.assertNotEqual(self.original, self.target.stat().st_ino)
        metadata = plistlib.loads(self.info.read_bytes())
        self.assertEqual(metadata["CFBundleShortVersionString"], "2.0.1")
        self.assertEqual(metadata["CFBundleVersion"], "3")
        self.assertEqual(metadata["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["kettukittyisland"])
        self.assertEqual((self.target / "Contents/Resources/icon.icns").read_bytes(),
                         (builder.KETTU / "Contents/Resources/icon.icns").read_bytes())
        backup, = self.root.glob(".sender-*")
        builder.rollback(backup.name)
        self.assertEqual(self.original, self.target.stat().st_ino)
        self.assertEqual(plistlib.loads(self.info.read_bytes()), previous)
        builder._verify(self.target, new=False)

    def test_failed_verification_restores_original(self):
        verify = builder._verify

        def reject_installed(bundle, *, new):
            verify(bundle, new=new)
            if new and bundle == self.target:
                raise SystemExit("模拟替换后验签失败")

        with patch.object(builder, "_verify", reject_installed), self.assertRaisesRegex(SystemExit, "模拟"):
            builder.build(upgrade=True)
        self.assertEqual(self.original, self.target.stat().st_ino)
        self.assertEqual(list(self.root.glob(".sender-*")), [])
        verify(self.target, new=True)

    def test_busy_symlink_and_wrong_identity(self):
        with builder._locked(self.target), self.assertRaisesRegex(SystemExit, "使用中"):
            builder.build(upgrade=True)
        self.assertEqual(self.original, self.target.stat().st_ino)
        self.assertEqual(list(self.root.glob(".sender-*")), [])
        with self.assertRaises(SystemExit):
            builder.rollback(".sender-abc/../elsewhere")
        old = self.root / "old"
        self.target.rename(old)
        self.target.symlink_to(old, target_is_directory=True)
        with self.assertRaises(SystemExit):
            builder.build(upgrade=True)
        self.target.unlink()
        old.rename(self.target)
        self.info.write_bytes(plistlib.dumps(dict(builder.METADATA, CFBundleIdentifier="other")))
        with self.assertRaisesRegex(SystemExit, "身份"):
            builder.build(upgrade=True)
        self.assertEqual(self.original, self.target.stat().st_ino)
