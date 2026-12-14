#!/usr/bin/python3 -I
"""为当前 macOS 用户安装或移除 Kettu 到 Kitty Tools 的通知转发。"""
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path


label = "local.kettu-kitty-bridge"
library = Path.home() / "Library"
script = library / "Application Support/KettuKittyBridge/bridge.py"
sender = script.with_name("Kettu 通知转发.app")
source = Path(__file__).resolve().with_name(sender.name)
plist = library / "LaunchAgents" / (label + ".plist")
domain = "gui/" + str(os.getuid())
job = domain + "/" + label
args = ["/usr/bin/python3", "-I", str(script), "--all"]


def launchctl(*command, check=True):
    return subprocess.run(["/bin/launchctl", *command], check=check,
                          stdout=subprocess.DEVNULL, stderr=None if check else subprocess.DEVNULL)


def main(uninstall):
    if os.getuid() == 0:
        sys.exit("请用自己的登录账号运行。")
    os.umask(0o077)
    if any(p.is_symlink() for p in (plist, script, script.parent, sender)):
        sys.exit("目标路径中有符号链接，未更改。")
    if sender.exists():
        info = plistlib.loads((sender / "Contents/Info.plist").read_bytes())
        if not plist.exists() or info.get("CFBundleIdentifier") != label + ".sender":
            sys.exit("发现同名的其他应用，未更改。")
    if plist.exists():
        spec = plistlib.loads(plist.read_bytes())
        if spec.get("Label") != label or spec.get("ProgramArguments") != args:
            sys.exit("发现同名的其他登录项，未更改。")
    elif script.exists() or launchctl("print", job, check=False).returncode == 0:
        sys.exit("检测到同名文件或服务，未更改。")

    if uninstall:
        if plist.exists():
            if launchctl("print", job, check=False).returncode == 0:
                launchctl("bootout", job)
            plist.unlink()
            script.unlink(missing_ok=True)
            if sender.exists():
                shutil.rmtree(sender)
            if script.parent.exists() and not any(script.parent.iterdir()):
                script.parent.rmdir()
        print("已移除登录自启和后台转发，保留项目文件。")
        return

    if (plist.parent / "local.kettu-kitty-island.plist").exists():
        sys.exit("插件按需转发已安装，不能同时启用旧版轮询。")
    src = Path(__file__).resolve().with_name("bridge.py").read_bytes()
    compile(src, str(script), "exec")
    if not (source / "Contents/MacOS/KettuNotifier").is_file():
        sys.exit("缺少 Kettu 通知转发.app，请先在项目目录运行 /usr/bin/python3 -I build_sender.py")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(source)], check=True)
    config = plistlib.dumps({"Label": label, "ProgramArguments": args,
                             "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False},
                             "ProcessType": "Background", "ThrottleInterval": 15})
    script.parent.mkdir(parents=True, exist_ok=True)
    plist.parent.mkdir(parents=True, exist_ok=True)
    if launchctl("print", job, check=False).returncode == 0:
        launchctl("bootout", job)
    if sender.exists():
        shutil.rmtree(sender)
    shutil.copytree(source, sender)
    plist.write_bytes(config)
    script.write_bytes(src)
    launchctl("enable", job)
    launchctl("bootstrap", domain, str(plist))
    launchctl("print", job)
    print("已启用登录自启，转发本机 Kettu 所有会话的提醒。")


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--uninstall"]):
        sys.exit("支持的参数为 --uninstall")
    main(bool(sys.argv[1:]))
