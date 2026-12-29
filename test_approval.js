// 执行完整插件，模拟宿主审批接口。沙箱中无进程、文件、网络或真实 Kettu API。
const {test} = require("node:test")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const vm = require("node:vm")

const read = file => fs.readFileSync(path.join(__dirname, file), "utf8")
const plugin = read("kitty-island/sh.kettu/notify.js")
const tick = () => new Promise(resolve => setImmediate(resolve))
const allow = {exitCode: 0, stdout: "allow\n", stderr: "", signal: null, timedOut: false,
  stdoutCut: 0, stderrCut: 0, durationMs: 3500}
const deny = {...allow, exitCode: 1, stdout: "deny\n"}

function fixture(command = "git status") {
  const title = "本地构建"
  const request = {id: "p0123abcd-1", kind: "execute", tool: command, command, paths: []}
  const notice = {channel: "island", kind: "permission", title, text: "想运行 " + command, request}
  const activity = {entry: "tool-1", title: command, detail: command, kind: "execute", startedAt: 300}
  const session = {id: "ab000000-0000-4000-8000-000000000001", title, activity, origin: "user",
    agent: "claude-code", state: "awaiting_permission", waiting: 1, attention: "permission",
    turnStartedAt: 100, parentId: null, archived: false, mode: "ask", project: "Demo"}
  // 模拟携带宿主绑定的请求。0.1.112 的实际缺字段路径单独验证。
  request.sessionId = session.id
  const f = {notice, request, session, activity, sessions: [session], now: 1000,
    prefs: {approvalButtons: true, preview: true}, runs: [], answers: [], calls: [], timers: [],
    run: () => allow, answer: () => {}, list: () => ({sessions: f.sessions})}
  const sandbox = vm.createContext({
    Date: {now: () => f.now},
    setTimeout(fn, delay) { f.timers.push({fn, delay}) },
    kettu: {on() {}, async call(name, arg) {
      f.calls.push(name)
      if (name === "settings.get") return f.prefs[arg]
      if (name === "sessions.list") return f.list(arg)
      if (name === "process.run") { f.runs.push(structuredClone(arg)); return f.run() }
      if (name === "requests.answer") { f.answers.push(structuredClone(arg)); return f.answer() }
      throw Error("unexpected call")
    }}
  })
  vm.runInContext(plugin, sandbox, {timeout: 1000})
  f.send = (n = notice) => assert.equal(sandbox.askPermission(n), undefined)
  f.cancel = () => sandbox.cancelAsks()
  f.flush = async () => {
    for (const timer of f.timers.splice(0)) {
      assert.equal(timer.delay, 0)
      timer.fn()
    }
    await tick()
  }
  f.start = async () => { f.send(); await f.flush() }
  return f
}

test("同步返回，延迟点击只绑定最初的 request，原文仅通过 stdin", async () => {
  const f = fixture()
  let finish
  f.run = () => new Promise(resolve => { finish = resolve })
  f.send()
  assert.deepEqual(f.calls, [])
  await f.flush()
  assert.deepEqual(f.runs, [{
    command: "/Applications/Kitty Tools.app/Contents/Helpers/kittytools",
    args: ["ask", "--title", "Kettu 请求执行命令", "--body", "-",
      "--button", "allow=允许一次", "--button", "deny=拒绝", "--timeout", "30"],
    shell: false, input: "会话：本地构建\n命令：git status", timeoutMs: 33000
  }])
  assert.deepEqual(f.answers, [])
  f.request.id = "p0123abcd-2"
  f.now += 3500
  finish(allow)
  await tick()
  assert.deepEqual(f.answers, [{request: "p0123abcd-1", decision: "allow_once", from: "Kitty 刘海岛"}])
  assert.equal(f.calls.filter(c => c === "sessions.list").length, 2)
  assert.ok(f.calls.every(c => ["settings.get", "sessions.list", "process.run", "requests.answer"].includes(c)))
})

test("英文拒绝与退出码 1 精确匹配，已答 ID 不可重用", async () => {
  const f = fixture("git diff --stat")
  f.session.agent = "pi"
  f.notice.text = "Wants to run git diff --stat"
  f.run = () => deny
  await f.start()
  await f.start()
  assert.equal(f.runs.length, 1)
  assert.deepEqual(f.answers, [{request: f.request.id, decision: "deny", from: "Kitty 刘海岛"}])
})

test("拒绝组合、截断、不可见字符、凭证、任意参数以及伪装成简单命令的工具", async () => {
  for (const cmd of [null, "", "Bash", "git status ", "git  status", "git status\n", "git\tstatus",
    "git status\rwhoami", "git status\u200b", "git status\u202e", "git status\u2066",
    "git status…", "git status...", "git status && pwd", "git status|cat", "git status;whoami",
    "git status $(pwd)", "git **status**", "echo TOKEN=example", "curl https://example.org",
    "git status" + " ".repeat(3990), "a".repeat(4001)]) {
    const f = fixture(cmd)
    await f.start()
    assert.deepEqual(f.calls, [])
  }
  for (const change of [
    {id: ""}, {id: "p0123abcd-0"}, {id: "p0123abcd-1\n"}, {id: 1}, {id: "p0123abcd-9007199254740992"},
    {kind: "edit"}, {kind: "other"}, {paths: null}, {paths: ["x"]}, {paths: Array(20).fill("x")},
    {tool: "mcp__x__cmd"}, {tool: "执行更多操作"}, {tool: ""}, {questions: []}, {plan: true},
    {additionalPermissions: {}}, {truncated: true}]) {
    const f = fixture()
    Object.assign(f.request, change)
    await f.start()
    assert.deepEqual(f.calls, [])
  }
})

test("渠道、完整文案与合法上下文缺一不可", async () => {
  for (const change of [{channel: "other"}, {kind: "turnEnded"}, {request: null}, {request: {}},
    {text: undefined}, {fullText: "other"}, {question: true}, {text: "Wants to run a command. The agent says git status"},
    {text: "想运行 git diff"}, {text: "想运行 git status\n"}, {text: "想运行 git status…"},
    ...["", " ", null, "a".repeat(37), "带\n换行", "看不见\u200d", "abc…", "api_key",
      "sk-" + "x".repeat(10), "ghp_example", "token pass", "A".repeat(16), "a@example.com"].map(title => ({title}))]) {
    const f = fixture()
    Object.assign(f.notice, change)
    await f.start()
    assert.deepEqual(f.calls, [])
  }
})

test("标题回退、未识别来源、缺原始输入和会话不唯一均不启动助手", async () => {
  for (const change of [{activity: null}, {agent: "codex"}, {agent: "unknown"}, {state: "running"},
    {waiting: 2}, {waiting: 0}, {attention: "none"}, {parentId: "parent"}, {origin: "subagent"},
    {archived: true}, {title: "其他会话"}, {id: null}, {turnStartedAt: null},
    ...[{detail: undefined}, {detail: "git status\nwhoami"}, {detail: "git diff"}, {entry: ""},
      {kind: "edit"}, {title: "other"}, {startedAt: 0}].map(a => ({activity: {...fixture().activity, ...a}}))]) {
    const f = fixture()
    Object.assign(f.session, change)
    await f.start()
    assert.equal(f.runs.length, 0)
  }
  for (const sessions of [null, [], [{title: "本地构建"}], Array(199).fill({title: "其他"})]) {
    const f = fixture()
    f.sessions = sessions?.length ? [f.session, ...sessions] : sessions
    await f.start()
    assert.equal(f.runs.length, 0)
  }
})

test("超时、未选、撤权、旧版和不完整或伪造的输出均无决策", async () => {
  for (const result of [null, {}, ...["busy", "timeout", "blocked", "closed", "unavailable"]
    .map(word => ({...allow, exitCode: 3, stdout: "", stderr: word + "\n"})),
    ...[{exitCode: 64}, {exitCode: 1}, {exitCode: null}, {exitCode: "0"}, {stdout: "deny\n"},
      {stdout: ""}, {stdout: "allow"}, {stdout: " allow\n"}, {stdout: "allow\nallow\n"},
      {stdout: "allow\r\n"}, {stderr: "warning"}, {signal: "SIGTERM"}, {timedOut: true},
      {timedOut: undefined}, {stdoutCut: 1}, {stderrCut: 1}, {stdoutCut: undefined},
      {durationMs: -1}, {durationMs: 30000}].map(change => ({...allow, ...change}))]) {
    const f = fixture()
    f.run = () => result
    await f.start()
    assert.equal(f.runs.length, 1)
    assert.deepEqual(f.answers, [])
  }
})

test("设置、轮次、活动、会话、时钟发生变化和异常均作废", async () => {
  for (const change of [
    f => f.cancel(), f => { f.now += 30000 }, f => { f.now-- },
    f => { f.prefs.preview = false }, f => { f.prefs.approvalButtons = false },
    f => { f.session.id = "ab000000-0000-4000-8000-000000000002" },
    f => { f.session.turnStartedAt++ }, f => { f.session.mode = "auto" },
    f => { f.activity.entry = "tool-2" }, f => { f.activity.detail = "git diff" },
    f => { f.session.state = "ready" }, f => { f.session.waiting++ },
    f => { f.sessions.push(f.session) }, f => { f.list = () => { throw Error() } },
    () => { throw Error("helper unavailable") }
  ]) {
    const f = fixture()
    f.run = () => { change(f); return allow }
    await f.start()
    assert.equal(f.runs.length, 1)
    assert.deepEqual(f.answers, [])
  }
  for (const key of ["preview", "approvalButtons"]) {
    for (const value of [false, null, undefined, 1, "true"]) {
      const f = fixture()
      f.prefs[key] = value
      await f.start()
      assert.equal(f.runs.length, 0)
    }
  }
})

test("排队过久、取消、重复及并发请求绝不借用先前点击", async () => {
  for (const change of [f => f.cancel(), f => { f.now += 2000 }, f => f.send()]) {
    const f = fixture()
    f.send()
    change(f)
    await f.flush()
    assert.deepEqual(f.runs, [])
  }
  for (const id of ["p0123abcd-1", "p0123abcd-2"]) {
    const f = fixture()
    let finish
    f.run = () => new Promise(resolve => { finish = resolve })
    await f.start()
    f.request.id = id
    await f.start()
    finish(allow)
    await tick()
    await f.start()
    assert.equal(f.runs.length, 1)
    assert.deepEqual(f.answers, [])
    f.request.id = "p0123abcd-3"
    f.run = () => deny
    await f.start()
    assert.equal(f.answers[0].decision, "deny")
  }
})

test("会话查询期间撤销设置或取消，绝不把内容交给助手", async () => {
  for (const change of [f => f.cancel(), f => { f.prefs.preview = false },
    f => { f.prefs.approvalButtons = false }, f => { f.now += 2000 }]) {
    const f = fixture()
    f.list = () => { change(f); return {sessions: f.sessions} }
    await f.start()
    assert.equal(f.runs.length, 0)
    assert.equal(f.answers.length, 0)
  }
})

test("回传前最后一次异步检查期间取消或到期，宿主拒绝后不重试", async () => {
  for (const change of [f => f.cancel(), f => { f.now += 30000 }]) {
    const f = fixture()
    Object.defineProperty(f.prefs, "approvalButtons", {
      get() { if (f.runs.length) change(f); return true }
    })
    await f.start()
    assert.deepEqual(f.answers, [])
  }
  const f = fixture()
  f.answer = () => { throw Error("channel revoked or request settled") }
  await f.start()
  await f.start()
  assert.equal(f.answers.length, 1)
})

test("改名后另一同命令会话不能接管审批，检查前后均生效", async () => {
  for (const later of [false, true]) {
    const f = fixture()
    const other = {...f.session, id:"ab000000-0000-4000-8000-000000000002",
      agent:"codex", title:"改名后的原会话"}
    f.list = options => {
      assert.equal(options.includeArchived, true)
      return {sessions: later && !f.runs.length ? [f.session] : [other, f.session]}
    }
    await f.start()
    assert.equal(f.runs.length, Number(later))
    assert.equal(f.answers.length, 0)
  }
  for (const command of ["npm test", "npm run build", "python3 -m unittest"]) {
    const f = fixture(command)
    await f.start()
    assert.equal(f.runs.length, 0)
  }
})

test("0.1.112 缺少宿主绑定及同名同命令错配都不可答", async () => {
  for (const id of [undefined, "ab000000-0000-4000-8000-000000000002"]) {
    const f = fixture()
    if (id) f.request.sessionId = id
    else delete f.request.sessionId
    await f.start()
    assert.equal(f.runs.length, 0)
    assert.equal(f.answers.length, 0)
  }
})
