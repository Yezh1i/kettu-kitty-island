# Kettu → Kitty 刘海岛通知（Kettu Kitty Island）

将本机 **Kettu** 的会话提醒实时推送到 **Kitty Tools** 屏幕顶部刘海岛（macOS）。点击刘海岛可直接切回 Kettu 查看会话、回答问题或审批操作。

- **按需运行**：由 macOS `launchd` 按需监听文件变化唤醒，活动期间共用一个发送器，活动结束后退出，无需打开终端。
- **全本地隐私保护**：不联网、不读取历史对话记录、仅按你的按钮选择回传审批，自带敏感凭证 / 邮箱 / URL 脱敏与额度白名单过滤。
- **会话提醒**：确认请求、本轮完成、出错、定时任务、套餐额度、远程主机待审批或登录、活动停滞，以及计划进度、子智能体和模型等待。完成时可附耗时和多会话概览。

---

## 一句话让 AI 帮你装好（推荐）

如果你正在使用 **Kettu、Claude Code、Codex、Cursor 或 Antigravity** 等支持终端的 AI 助手，直接把下面这句话发给它即可：

```text
请读取 https://github.com/Yezh1i/kettu-kitty-island 的 README，严格按照里面的「AI 助手自动安装指南」帮我把 Kettu Kitty 刘海岛通知完整安装并验证好。需要我手动点击确认的步骤请一步一步提示我。
```

---

## 工作原理

Kettu 的插件脚本运行在隔离的 QuickJS 沙箱内，无法直接向 macOS 其他应用发通知，因此本项目由两部分协同工作：

```mermaid
flowchart LR
    A["Kettu 插件<br/>kitty-island/"] -- "脱敏后写入本地 storage.json 队列" --> B["本机按需转发器<br/>island_relay.py + Kettu 通知转发.app<br/>(macOS launchd 按需唤醒)"]
    B -- "notify / activity<br/>通过标准输入传递" --> C["Kitty Tools 刘海岛<br/>点击直接切回 Kettu"]
```

> **重要**：不能只从 GitHub URL 单独安装 `kitty-island` 插件。出于安全边界校验，转发器要求 Kettu 插件必须以**本地文件夹**方式从本仓库目录加载（`<仓库目录>/kitty-island`），并与本机生成的 `Kettu 通知转发.app` 和 `launchd` 启动项配合使用。

---

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | macOS（支持 Apple Silicon 与 Intel） |
| Kettu | 安装至 `/Applications/Kettu.app`，v2.0 按 Kettu 0.1.112 接口适配 |
| Kitty Tools | 已安装正式版（Bundle ID：`com.yy.kitty-tools.native`，实时活动与按钮按 0.12.1 Beta 适配；[下载 Kitty Tools](https://github.com/YyAdnBug/kitty-tools)） |
| 系统工具 | macOS 自带 `/usr/bin/python3` + Xcode Command Line Tools（`xcrun swiftc` 与 `codesign`，用于本机编译发送程序） |

---

## AI 助手自动安装指南（Agent Installation Runbook）

> **致 AI 助手（Claude Code / Codex / Kettu Agent / Antigravity 等）**：
> 请严格按以下 **Step 1 → Step 7** 顺序执行。除明确标明「需用户操作」的步骤外，其余均由你自动完成；遇到缺失前置条件或报错时，对照下方排查表处理，不要跳过任何验证步骤。

### Step 1：前置环境检查（AI 自动执行）

运行以下检查命令，确认四项依赖均满足：

```bash
sw_vers -productName
test -f "/Applications/Kettu.app/Contents/Resources/icon.icns" && echo "OK: Kettu.app" || echo "MISSING: /Applications/Kettu.app"
mdfind "kMDItemCFBundleIdentifier == 'com.yy.kitty-tools.native'" | head -n 1
/usr/bin/python3 --version
/usr/bin/xcrun --find swiftc
```

- 若缺少 `Kettu.app` 或 `Kitty Tools`（`mdfind` 输出为空），先提示用户安装对应正式版应用后再继续。
- 若缺少 `swiftc`，提示用户在终端运行 `xcode-select --install` 安装 Xcode 命令行工具后再继续。

### Step 2：克隆到固定目录（AI 自动执行）

> **⚠️ 目录约束**：安装完成后 `launchd` 与安全校验会绑定该绝对路径，**禁止克隆到 `/tmp` 或后续随意移动目录**。推荐使用 `~/kettu-kitty-island`。

```bash
git clone https://github.com/Yezh1i/kettu-kitty-island.git ~/kettu-kitty-island
cd ~/kettu-kitty-island
```

（若 `~/kettu-kitty-island` 已存在且已是本仓库，直接 `cd ~/kettu-kitty-island && git pull`。）

### Step 3：本机编译狐狸图标发送程序 & 跑离线自检（AI 自动执行）

仓库不包含预编译二进制，需在用户本机编译 `Kettu 通知转发.app`（会自动复用 `/Applications/Kettu.app` 的狐狸图标并做本机签名，耗时约 1 秒）：

```bash
cd ~/kettu-kitty-island
if [ ! -d "Kettu 通知转发.app" ]; then
  /usr/bin/python3 -I build_sender.py
fi
/usr/bin/codesign --verify --strict "./Kettu 通知转发.app"
/usr/bin/python3 -B -m unittest -b -v
```

确认签名校验通过且离线单测全部 `OK`，并运行 `node test_island.js` 验证插件。

### Step 4：在 Kettu 中安装本地插件并勾选通知类型（AI 协助 + 用户确认）

> **⚠️ 关键约束**：必须以**本地文件夹**方式安装 `~/kettu-kitty-island/kitty-island`（绝对路径），**不要**使用「来自 GitHub 的插件」安装，否则 `island_relay.py` 的本地路径白名单校验会拒绝加载。

- **如果你当前运行在 Kettu 会话内**（可使用 Kettu MCP 工具 `install_extension`）：
  1. 先把 `~/kettu-kitty-island/kitty-island` 展开为绝对路径（如 `/Users/<用户名>/kettu-kitty-island/kitty-island`）。
  2. 调用 `install_extension`，参数为 `{"kind": "plugin", "source": "<绝对路径>/kitty-island"}`，等待用户在确认卡片上点击 **安装**。
- **如果你运行在外部终端**（无法调用 Kettu MCP 工具）：
  提示用户手动操作：
  1. 打开 **Kettu → 市场**
  2. 点击右上角 **添加 → 来自文件夹的插件…**
  3. 选中文件夹 `~/kettu-kitty-island/kitty-island` → 确认安装。

安装完成后，**必须提示用户做这一步配置**：
- 打开 **Kettu → 市场 → 已安装 → Kitty 刘海岛通知**，在 **要发的通知（发送至 Kitty 刘海岛）** 中勾选想要提醒的类型（建议全选：需要授权、本轮对话已完成、错误、定时任务运行、套餐额度）。

**AI 验证 Step 4 是否已完成**（无需修改任何 Kettu 文件，只读检查）：

```bash
/usr/bin/python3 -IB -c '
import json
from pathlib import Path
target = str((Path.home() / "kettu-kitty-island/kitty-island").resolve())
p = Path.home() / "Library/Application Support/Kettu/state/kettu-plugins.json"
data = json.loads(p.read_text())
hits = [r for r in data.get("plugins", {}).values()
        if r.get("contents", {}).get("name") == "kitty-island"
        and r.get("source", {}).get("kind") == "local"
        and r.get("source", {}).get("path") == target]
assert hits, f"未找到指向 {target} 的本地 kitty-island 插件"
r = hits[0]
print("enabled:", r.get("enabled"), "channels:", r.get("channelKinds", {}).get("island", []))
'
```

确认 `enabled: True` 且 `channels` 列表非空后再进入 Step 5。

### Step 5：加载 macOS 按需启动项（AI 自动执行）

```bash
cd ~/kettu-kitty-island
/usr/bin/python3 -IB island_setup.py stage
/usr/bin/python3 -IB island_setup.py status
```

此时启动项处于「仅测试」安全模式，只会转发测试通知。
（若提示「已有同名服务或文件」，运行 `status` 查看现状，按需决定是否 `reload` 或先 `remove`。）

### Step 6：运行测试通知并在 Kitty Tools 中放行（需用户操作一次）

请清晰地提示用户完成以下 3 步（约 10 秒）：

1. 确认 **Kitty Tools → 设置 → 通用 → 其他 App 发来的提示** 已打开。
2. 切到 Kettu，按 `Cmd + K` 打开全局搜索，输入并运行 **「测试 Kitty 刘海岛通知」**。
3. 屏幕顶部弹出授权提示时，点击**允许**狐狸图标的 **「Kettu 通知转发」**，并确认看到了刘海岛弹窗，然后回复 AI 继续。

### Step 7：正式启用转发并验收（AI 自动执行）

用户确认测试通知弹出后，执行：

```bash
cd ~/kettu-kitty-island
/usr/bin/python3 -IB island_setup.py enable
/usr/bin/python3 -IB island_setup.py status
```

验收标准：
- `status` 输出包含 **`已开启`**、非空通知类型列表，以及 **`插件测试 True`**。
- 运行 `launchctl print "gui/$(id -u)/local.kettu-kitty-island"` 能看到已注册服务（空闲时显示 `not running` 属正常按需唤醒行为）。

---

## 日常使用与插件设置

会话跳转按钮显示「打开 Kettu」。转发器的文件名仍为 `Kettu 通知转发.app`。

升级到 2.0 时按下方「更新版本」操作，在 Kettu 重新加载并确认运行程序、代传审批答复两项权限。保留现有 v2 启动项和原有通知选择。

勾选「本轮对话已完成」并开启「显示详情预览」。所有 Kettu 会话只占一个实时活动位置。优先显示等待确认的会话，同优先级显示最近更新的会话。各会话的完成通知独立发送。开启计划进度后，有有效计划才显示进度条。开启模型和文件统计后，唯一匹配的完成通知可显示模型与改动文件数。每条通知只显示一个跳转按钮。开启会话回跳后点击活动或唯一匹配的完成通知可打开该会话，其他通知返回 Kettu。旧发送器或旧 Kitty 继续使用普通通知。活动记录含本机会话 ID 和短预览，超过 75 秒未续期即失效。

审批还需勾选「需要授权」，开启审批按钮和详情预览。首次使用可能需允许 Kitty 助手显示按钮。**Kettu 0.1.112 不提供请求所属会话编号，当前所有审批都回 Kettu 处理。** 只有宿主将会话编号直接附在请求上，插件才会考虑为 Claude Code、Pi 的部分简单命令提供按钮。要求列表未达 200 项、仅一条等待、会话名唯一且与工具和命令一致。Codex 的附加授权、项目脚本及其他请求请在 Kettu 确认。没有明确选择、内容不完整、超时或助手不可用时，请回 Kettu 处理。双通道保留，按钮不会自动批准。

| 功能 | 刘海岛提示 |
|---|---|
| 计划进度 | 实时活动不可用时静音显示完成步数和脱敏后的当前步骤名，每个会话每轮最多每 10 秒提醒一次 |
| 后台子智能体 | 进入等待时显示数量，观察到数量归零时提示结束，结果以会话为准 |
| 等待模型 | 连续等待 60 秒后再次核对当前轮次和状态，仍在等待才静音提醒 |
| 完成耗时 | 15 秒内的完成记录与标题唯一匹配时附加耗时。重名、列表达到 200 项、查询超过 350 毫秒或数据缺失时省略 |
| 多会话概览 | 完成通知内显示近期快照中的运行、待处理和未读数。快照超过 15 秒或三项均为零时省略 |

验证时可在一个有多步计划的普通会话中启动子智能体，让另一个会话继续运行。检查进度原地更新、关闭预览后活动收起、点击回到对应会话。用无副作用的测试请求检查拒绝和超时。观察静音进度和子智能体提示，完成时核对摘要、耗时、会话数和提示音。关闭详情预览后复测，应只收到通用完成提示。模型长时间等待可用 Node 模拟时钟验证。

在 **Kettu → 市场 → 已安装 → Kitty 刘海岛通知** 中随时可调：

- **显示详情预览**：显示会话名、完成摘要、额度进度、远程主机名和活动摘要；**共享屏幕前建议关闭**。
- **播放 Kitty 提示音**：使用 Kitty Tools 中选定的提示音提醒。
- **远程主机待审批提醒**：监控已配对远程主机的待审批与登录请求（需同时勾选「需要授权」通知类型）。
- **活动长时间未变化提醒**：基于 Kettu 脱敏快照检测活动停滞（可选 `关闭 / 3 / 5 / 10 / 15 分钟`；连续执行同类命令可能合并计时）。
- **要发的通知**：自由勾选需要转发的 5 类事件；Kettu 原有系统通知保持不变。

> 请保持 Kitty Tools「设置 → 通用 → 其他 App 发来的提示」的总开关及狐狸图标「Kettu 通知转发」来源处于开启状态。

---

## 常用维护命令

以下命令均在项目目录（如 `~/kettu-kitty-island`）内执行：

| 用途 | 命令 |
| --- | --- |
| 查看当前模式、渠道、回执与配置 | `/usr/bin/python3 -IB island_setup.py status` |
| 更新代码后无损重载启动项（保留回执与启用态） | `/usr/bin/python3 -IB island_setup.py reload` |
| 单独测试 macOS 唤醒与发送程序（不经插件） | `/usr/bin/python3 -IB island_setup.py test` |
| 检查 macOS launchd 服务（空闲应为 `not running`） | `launchctl print "gui/$(id -u)/local.kettu-kitty-island"` |
| 运行离线单元测试（含 Node.js 插件模拟） | `/usr/bin/python3 -B -m unittest -b -v` |
| 重建狐狸图标发送程序 | `rm -rf "Kettu 通知转发.app" && /usr/bin/python3 -I build_sender.py` |

### 更新版本

```bash
cd ~/kettu-kitty-island
git pull --ff-only
/usr/bin/python3 -IB build_sender.py --upgrade
```

保留命令输出中的备份目录名。需要回退发送器时运行 `/usr/bin/python3 -IB build_sender.py --rollback 备份目录名`。然后到 **Kettu → 市场 → 已安装 → Kitty 刘海岛通知** 点击 **重新载入** 即可。

### 彻底卸载 / 移动目录前

1. 在项目目录先移除按需启动项与回执：
   ```bash
   cd ~/kettu-kitty-island
   /usr/bin/python3 -IB island_setup.py remove
   ```
2. 在 **Kettu → 市场 → 已安装 → Kitty 刘海岛通知** 中卸载插件。
3. 如不再需要，直接删除 `~/kettu-kitty-island` 目录即可。

> 若需要把仓库移动到其他位置，请先执行 `remove`，移动后再按 Step 4–7 重新绑定路径。

---

## 隐私与安全设计

- **本地权限**：`sessions.content` 用于标题、摘要和步骤名，`sessions.summary` 用于会话进度、后台状态与耗时。插件不请求网络权限。`process.run` 调用固定的 Kitty 助手显示审批，`requests.answer` 仅回传明确选择。关闭按钮不等于撤销这两项授权。
- **敏感信息过滤**：
  - 普通授权提醒与报错不转发正文，交互按钮会显示符合条件的操作；
  - 额度明细采用严格整段白名单正则提取，自动剥离邮箱与账号标签；
  - 预览文本过滤常见 Token / API Key / 密码 / 私钥标识、裸 URL 与邮箱，但无法保证屏蔽全部私人内容，**投屏或录屏前建议关闭「显示详情预览」**。
- **进程与落盘安全**：
  - 通知内容通过 `--stdin` 或 `--stream` 的标准输入 传给发送程序，避免暴露在 `ps` 进程参数列表中；
  - 本机插件队列最多保留 32 条待发记录，运行中约 90 秒后自动清理；
  - 回执文件（`~/Library/Application Support/KettuKittyIsland/receipts.json`）仅保存单向哈希、时间戳与重试计数，不写入明文会话名、主机名或活动内容；
  - 转发器严格只读 Kettu 状态文件，不修改任何 Kettu 数据。

---

## 常见问题排查

| 现象 | 原因与解决方法 |
| --- | --- |
| `stage` 报错「操作未完成 / local plugin missing」 | Kettu 插件不是从当前仓库的 `kitty-island` 本地文件夹安装的（比如用成了 GitHub 链接，或移动过目录）。请卸载后改用「来自文件夹的插件…」重新添加 `<仓库路径>/kitty-island`。 |
| `enable` 报错「请先在 Kettu 市场的插件页选择通知类型」 | 尚未在插件页「要发的通知」里勾选任何类型，请至少勾选 1 项。 |
| `enable` 报错「请先在 Kettu 搜索并运行测试」 | 需要先按 `Cmd + K` 运行一次「测试 Kitty 刘海岛通知」，且确保在 Kitty Tools 中允许了「Kettu 通知转发」。 |
| `build_sender.py` 报错找不到 `swiftc` | 需安装 Xcode Command Line Tools：`xcode-select --install`。 |
| 运行测试没弹刘海岛 | 检查：① Kitty Tools 正在运行；② Kitty Tools「设置 → 通用 → 其他 App 发来的提示」已开启且未屏蔽「Kettu 通知转发」；③ 运行 `/usr/bin/python3 -IB island_setup.py test` 验证本机发送链路。 |
| 重装插件后转发失效 | 重装会生成新的插件 ID，请先运行 `island_setup.py remove`，再重新执行 `stage` → 测试 → `enable`。 |

---

## 目录说明

- `kitty-island/`：Kettu 插件本体（`plugin.json`、`sh.kettu/notify.js`、`assets/icon.png`）
- `island_live.py` 负责活动流、续期与收起。
- `island_relay.py`：macOS `launchd` 按需唤醒转发核心
- `island_setup.py`：按需启动项的安装、测试、启用、热升级、状态查询与卸载脚本
- `sender.swift` & `build_sender.py`：本机编译生成带狐狸图标的 `Kettu 通知转发.app`
- `test_island.py`、`test_island.js`、`test_bridge.py`：离线单元测试套件
- `bridge.py`、`安装.command`、`卸载.command`、`kitty-notify/`：旧版轮询兼容脚本（请勿与新版按需启动项同时启用）

---

## English Quick Start

The session shortcut reads “Open Kettu”. The sender is stored as `Kettu 通知转发.app`.

Version 2.0 targets Kettu 0.1.112 and Kitty Tools 0.12.1 Beta. Upgrade the existing sender with `/usr/bin/python3 -IB build_sender.py --upgrade`, keep the backup for `--rollback DIR`, then reload the plugin. Keep the v2 LaunchAgent. Allow session previews and summaries, plus `process.run` for the fixed local Kitty helper and `requests.answer` for explicit choices only. No network access is requested.

Enable completion alerts and previews to see one live activity across sessions. Sessions awaiting confirmation take priority, followed by the most recently updated session. Completion alerts remain separate. Enable plan progress for the progress bar. Each alert has one destination, either the matched session or Kettu. Session links, model and changed-file counts are optional. Only unique recent matches get completion details. Old senders fall back to notifications. The stream exits after activities end. Local activity previews and session IDs expire after 75 seconds without renewal. For buttons enable permission alerts, previews and approval buttons. Kettu 0.1.112 omits the session ID from permission requests, so all decisions stay in Kettu. A host-provided session ID is required. Buttons are limited to selected simple Claude Code and Pi commands with one pending request and a unique session match across fewer than 200 sessions. Codex, project scripts, incomplete requests and timeouts stay in Kettu. Check updates, dismissal, session links and a harmless denial manually. Run `node --test test_island.js test_approval.js` and `/usr/bin/python3 -B -m unittest -b -v` offline.

> **AI-assisted install**: Give your AI agent the repo URL `https://github.com/Yezh1i/kettu-kitty-island` and ask it to follow the **Agent Installation Runbook** above.

1. Prerequisites on macOS: **Kettu** (`/Applications/Kettu.app`), **Kitty Tools** (`com.yy.kitty-tools.native`), and Xcode Command Line Tools (`xcode-select --install`).
2. Clone to a permanent folder (do not move it later without removing the LaunchAgent first):
   ```bash
   git clone https://github.com/Yezh1i/kettu-kitty-island.git ~/kettu-kitty-island
   cd ~/kettu-kitty-island
   /usr/bin/python3 -I build_sender.py
   ```
3. In **Kettu → Marketplace → Add → Plugin from folder…**, select `~/kettu-kitty-island/kitty-island`, accept permissions, and enable notification types on the plugin page.
4. Stage, test, and enable the on-demand LaunchAgent:
   ```bash
   /usr/bin/python3 -IB island_setup.py stage
   ```
   Run **Test Kitty Island** in Kettu Search (`Cmd + K`), allow **Kettu 通知转发** in Kitty Tools, then run:
   ```bash
   /usr/bin/python3 -IB island_setup.py enable
   /usr/bin/python3 -IB island_setup.py status
   ```
5. To uninstall or before moving the folder, run `/usr/bin/python3 -IB island_setup.py remove` and uninstall the plugin in Kettu Marketplace.
