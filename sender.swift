import AppKit

// 仅转发本地脚本产生的 Kitty 通知，点击目标固定为 Kettu。
let args = CommandLine.arguments
guard args.count == 2,
      let input = args[1] == "--stdin" ? readLine() : Optional(args[1]),
      let parts = URLComponents(string: input),
      parts.scheme == "kittytools", parts.host == "notify",
      parts.user == nil, parts.password == nil, parts.port == nil,
      parts.path.isEmpty, parts.fragment == nil,
      let items = parts.queryItems, (5...6).contains(items.count),
      Set(items.map(\.name)) == (items.count == 5
          ? ["title", "body", "level", "duration", "bundleId"]
          : ["title", "body", "level", "duration", "bundleId", "sound"]),
      items.allSatisfy({ $0.name != "sound" || $0.value == "1" }),
      items.contains(where: { $0.name == "bundleId" && $0.value == "sh.kettu.app" }),
      let url = parts.url else { exit(64) }

let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let workspace = NSWorkspace.shared
guard let kitty = workspace.urlForApplication(withBundleIdentifier: "com.yy.kitty-tools.native")
else { exit(69) }
let config = NSWorkspace.OpenConfiguration()
config.activates = false
config.addsToRecentItems = false
workspace.open([url], withApplicationAt: kitty, configuration: config) { target, error in
    guard target != nil, error == nil else { exit(1) }
    // Kitty 处理 URL 时需要从仍在运行的发送进程查找应用名称和图标。
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { exit(0) }
}
DispatchQueue.main.asyncAfter(deadline: .now() + 6) { exit(1) }
app.run()
