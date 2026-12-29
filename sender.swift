import AppKit

private let kettuID = "sh.kettu.app"
private let maxBytes = 8192

// 回跳只提取完整 UUID，绝不把传入的 URL 交给系统默认处理程序。
func sessionTarget(_ input: String) -> URL? {
    let prefix = "kettukittyisland://session/"
    guard input.hasPrefix(prefix) else { return nil }
    let id = String(input.dropFirst(prefix.count))
    guard id.utf8.count == 36, let uuid = UUID(uuidString: id),
          uuid.uuidString.lowercased() == id.lowercased() else { return nil }
    return URL(string: "kettu://session/" + id)
}

private func number(_ text: String, in range: ClosedRange<Double>) -> Bool {
    guard text.utf8.allSatisfy({ "0123456789.eE-".utf8.contains($0) }),
          let value = Double(text) else { return false }
    return value.isFinite && range.contains(value)
}

func kittyURL(_ input: String, legacyArgument: Bool = false) -> URL? {
    let notify = input.hasPrefix("kittytools://notify?")
    guard input.utf8.count <= maxBytes,
          notify || (!legacyArgument && input.hasPrefix("kittytools://activity?")),
          let parts = URLComponents(string: input, encodingInvalidCharacters: false),
          parts.fragment == nil, let items = parts.percentEncodedQueryItems else { return nil }

    // 与 Kitty 一样认原始字段名，拒绝重复、空键、缺值、坏编码以及意外的参数组合。
    var fields = [String: String]()
    for item in items {
        guard fields[item.name] == nil, let value = item.value?.removingPercentEncoding,
              !value.utf8.contains(0) else { return nil }
        fields[item.name] = value
    }
    if !notify {
        guard let id = fields.removeValue(forKey: "id"), id.utf8.count == 32,
              id.utf8.allSatisfy({ "0123456789abcdef".utf8.contains($0) })
        else { return nil }
        switch fields.removeValue(forKey: "state") {
        case "end": return fields.isEmpty ? parts.url : nil
        case "running":
            if let p = fields.removeValue(forKey: "progress"), !number(p, in: 0...1) { return nil }
        default: return nil
        }
    } else {
        guard let level = fields.removeValue(forKey: "level"),
              ["info", "success", "warning", "error"].contains(level),
              let duration = fields.removeValue(forKey: "duration"), number(duration, in: 2...30),
              (fields.removeValue(forKey: "sound") ?? "1") == "1" else { return nil }
    }
    guard let title = fields.removeValue(forKey: "title"),
          !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
          fields.removeValue(forKey: "body") != nil else { return nil }
    let bundleID = fields.removeValue(forKey: "bundleId")
    let link = fields.removeValue(forKey: "openUrl")
    guard fields.isEmpty, bundleID != nil || link != nil else { return nil }
    if let bundleID, bundleID != kettuID { return nil }
    if let link, legacyArgument || sessionTarget(link) == nil { return nil }
    return parts.url
}

// 限制单行内存。过长或非 UTF-8 的行只回一次 ERR，保留下行的边界。
private func readFrames(_ handle: (String?) -> Bool) {
    var line = [UInt8]()
    func emit() -> Bool {
        if line.last == 13 { line.removeLast() }
        return handle(line.count <= maxBytes ? String(bytes: line, encoding: .utf8) : nil)
    }
    var buffer = [UInt8](repeating: 0, count: 4096)
    while true {
        let count = read(STDIN_FILENO, &buffer, buffer.count)
        if count < 0 && errno == EINTR { continue }
        if count < 0 { exit(1) }
        if count == 0 {
            if !line.isEmpty { _ = emit() }
            return
        }
        for byte in buffer.prefix(count) {
            if byte == 10 {
                guard emit() else { return }
                line.removeAll(keepingCapacity: true)
            } else if line.count <= maxBytes + 1 {
                line.append(byte)
            }
        }
    }
}

@MainActor
private final class Sender: NSObject, NSApplicationDelegate {
    enum Mode {
        case launch, stream, once(URL)
    }
    private enum Action { case send, jump }

    private let mode: Mode
    private var exitStatus: Int32?
    private var openingSessions = 0

    init(_ mode: Mode) { self.mode = mode }

    func applicationDidFinishLaunching(_ notification: Notification) {
        switch mode {
        case .launch:
            // LaunchServices 可能在 didFinishLaunching 之前交付首个 URL。
            finish(0)
        case .once(let url):
            send(url) { self.finish($0 ? 0 : 1) }
        case .stream:
            DispatchQueue.global(qos: .userInitiated).async {
                readFrames { line in
                    guard let line, let url = kittyURL(line) else { return Self.reply(false) }
                    // 背压只阻塞读管道的线程。主线程始终可以处理 Apple Event 和 open 回调。
                    let done = DispatchSemaphore(value: 0)
                    DispatchQueue.main.async {
                        self.send(url) { ok in
                            guard Self.reply(ok) else { exit(1) }
                            done.signal()
                        }
                    }
                    done.wait()
                    return true
                }
                DispatchQueue.main.async { self.finish(0) }
            }
        }
    }

    nonisolated private static func reply(_ ok: Bool) -> Bool {
        print(ok ? "OK" : "ERR")
        return fflush(nil) == 0
    }

    private func finish(_ status: Int32) {
        // Kitty 需从尚在运行的发送进程获取来源和图标。
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) {
            self.exitStatus = status
            self.exitIfIdle()
        }
    }

    private func exitIfIdle() {
        if let exitStatus, openingSessions == 0 { exit(exitStatus) }
    }

    private func send(_ url: URL, completion: @escaping (Bool) -> Void) {
        guard let kitty = NSWorkspace.shared.urlForApplication(
            withBundleIdentifier: "com.yy.kitty-tools.native"
        ) else {
            if case .once = mode { exit(69) }
            completion(false)
            return
        }
        open(url, with: kitty, action: .send, completion: completion)
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        let kettu = URL(fileURLWithPath: "/Applications/Kettu.app", isDirectory: true)
        guard urls.count == 1, let target = sessionTarget(urls[0].absoluteString),
              kettu.resolvingSymlinksInPath().path == kettu.path,
              Bundle(url: kettu)?.bundleIdentifier == kettuID,
              NSRunningApplication.runningApplications(withBundleIdentifier: kettuID)
                .allSatisfy({ $0.bundleURL?.resolvingSymlinksInPath().path == kettu.path })
        else { return }
        openingSessions += 1
        open(target, with: kettu, action: .jump) { _ in
            self.openingSessions -= 1
            self.exitIfIdle()
        }
    }

    private func open(_ url: URL, with app: URL, action: Action,
                      completion: @escaping (Bool) -> Void) {
        let config = NSWorkspace.OpenConfiguration()
        config.activates = action == .jump
        config.addsToRecentItems = false
        // 超时与迟到的回调只能有一个完成此次请求，不能错位确认下一行。
        var pending = true
        let complete: @MainActor (Bool) -> Void = { ok in
            guard pending else { return }
            pending = false
            completion(ok)
        }
        NSWorkspace.shared.open([url], withApplicationAt: app, configuration: config) { target, error in
            let ok = target != nil && error == nil
            DispatchQueue.main.async { complete(ok) }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) {
            guard pending else { return }
            // 发送已提交但结果未知。流模式以 EOF、单发以状态 1 标记不可重试。
            // 点击回跳不走发送协议，超时仅结束该次回跳。
            if action == .send { exit(1) }
            complete(false)
        }
    }
}

private func invocation() -> Sender.Mode {
    let args = CommandLine.arguments
    if args.count == 1 { return .launch }
    guard args.count == 2 else { exit(64) }
    if args[1] == "--stream" { return .stream }
    if args[1] == "--stdin" {
        var url: URL?
        readFrames { line in
            if let line { url = kittyURL(line) }
            return false
        }
        guard let url else { exit(64) }
        return .once(url)
    }
    // 只为旧调用方保留原有的固定 bundleId 通知参数。
    guard let url = kittyURL(args[1], legacyArgument: true) else { exit(64) }
    return .once(url)
}

private let mode = invocation()
// Kitty 按路径清理活动。先串行化冷启动与脚本启动，再向 AppKit 注册本进程。
// 目录锁与升级程序共用，持有到进程退出，不写锁文件。
private let lockFD = open(Bundle.main.bundleURL.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
guard lockFD >= 0 else { exit(73) }
guard flock(lockFD, LOCK_EX) == 0 else { exit(75) }
private let app = NSApplication.shared
private let sender = Sender(mode)
app.setActivationPolicy(.prohibited)
app.delegate = sender
app.run()
