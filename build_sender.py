"""用本机 Kettu 的 icns 生成独立的通知发送程序。"""
import plistlib
import shutil
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parent
NAME = "Kettu 通知转发"
IDENTIFIER = "local.kettu-kitty-bridge.sender"


def build():
    target = ROOT / (NAME + ".app")
    if target.is_symlink() or target.exists():
        raise SystemExit(f"目标已存在，未覆盖：{target}")
    kettu = Path("/Applications/Kettu.app/Contents")
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        bundle = Path(temp) / target.name
        contents = bundle / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Resources").mkdir()
        metadata = {
            "CFBundleName": NAME, "CFBundleDisplayName": NAME,
            "CFBundleExecutable": "KettuNotifier", "CFBundleIdentifier": IDENTIFIER,
            "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0",
            "CFBundlePackageType": "APPL", "CFBundleIconFile": "icon.icns",
            "LSUIElement": True,
        }
        (contents / "Info.plist").write_bytes(plistlib.dumps(metadata))
        shutil.copyfile(kettu / "Resources/icon.icns", contents / "Resources/icon.icns")
        subprocess.run(["/usr/bin/xcrun", "swiftc", "-O", str(ROOT / "sender.swift"),
                        "-o", str(contents / "MacOS/KettuNotifier")], check=True)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(bundle)], check=True)
        bundle.rename(target)
    print(target)


if __name__ == "__main__":
    build()
