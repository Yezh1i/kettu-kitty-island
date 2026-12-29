// Exercise the actual package against a local, permission-limited Kettu API.
const assert = require("node:assert/strict")
const {readFileSync} = require("node:fs")
const vm = require("node:vm")
const root = __dirname + "/kitty-island/"
const manifest = JSON.parse(readFileSync(root + "plugin.json"))
const config = manifest.extensions["sh.kettu"]
assert.equal(manifest.version, "2.0.0")
assert.deepEqual(config.permissions, ["sessions.content", "sessions.summary", "process.run", "requests.answer"])
assert.deepEqual(config.events, ["session.activityChanged", "session.turnEnded"])
assert.equal(config.channels[0].id, "island")
const additions = ["liveActivities", "sessionLinks", "fileStats", "showModel", "approvalButtons",
  "planProgress", "backgroundAgents", "modelWait", "completionDuration", "sessionOverview"]
assert.deepEqual(config.settings.map(s => s.key), ["preview", ...additions, "sound", "remoteWaiting", "stuckMinutes"])
for (const s of config.settings.filter(s => additions.includes(s.key))) {
  assert.equal(s.type, "boolean")
  assert.equal(s.default, true)
  for (const locale of ["zh-CN", "en"]) assert.ok(s.title[locale] && s.description[locale])
}
const events = {}
const prefs = Object.fromEntries(config.settings.map(s => [s.key, s.default]))
let live = [], forbiddenCalls = 0
const byId = new Map()
let queue = null, seq = 0, now = Date.now(), nextTimer = 0
let sessions = [], current, lists = 0, gets = 0
const timers = new Map()
async function advance(ms) {
  const end = now + ms
  while (timers.size) {
    const [id, timer] = [...timers].sort((a, b) => a[1].at - b[1].at)[0]
    if (timer.at > end) break
    timers.delete(id)
    now = timer.at
    await timer.fn()
  }
  now = end
}
const kettu = {
  on(name, fn) { events[name] = fn },
  async call(name, key, data) {
    if (name === "process.run" || name === "requests.answer") {
      forbiddenCalls++
      throw new Error("real permission calls forbidden")
    }
    if (name === "random.bytes") return (++seq).toString(16).padStart(key * 2, "0")
    if (name === "settings.get") return prefs[key]
    if (name === "sessions.list") {
      lists++
      assert.equal(key.limit, 200)
      assert.deepEqual([...key.origins], ["user"])
      if (!sessions) throw new Error("summary unavailable")
      if (sessions === "pending") return new Promise(() => {})
      return {sessions}
    }
    if (name === "sessions.get") {
      gets++
      if (byId.has(key)) return byId.get(key)
      if (!current) throw new Error("session unavailable")
      assert.equal(key, current.id)
      return current
    }
    if (key === "islandLiveV2") {
      if (name === "storage.get") return live
      assert.equal(name, "storage.set")
      assert.ok(Array.isArray(data) && data.length <= 3)
      live = JSON.parse(JSON.stringify(data))
      return
    }
    assert.equal(key, "islandQueueV1")
    if (name === "storage.get") return queue
    assert.equal(name, "storage.set")
    queue = JSON.parse(JSON.stringify(data))
  }
}
vm.runInNewContext(readFileSync(root + config.script, "utf8"), {
  kettu, Date: {now: () => now},
  setTimeout(fn, ms) {timers.set(++nextTimer, {fn, at: now + ms}); return nextTimer},
  clearTimeout(id) {timers.delete(id)}
}, {timeout: 1000})

async function main() {
  const send = (kind, title, text) => events["channel.notice"]({channel:"island",kind,title,text})
  await events["channel.notice"]({channel:"other",kind:"permission"})
  await send("untrusted")
  assert.equal(queue, null)
  const kinds = ["turnEnded", "permission", "error", "routines", "planLimits"]
  await Promise.all([
    send("turnEnded", "示例 & 任务", "**完成** [内容](https://example.org)\n不要显示"),
    send("permission", "示例 & 任务", "敏感审批正文"),
    send("error", "示例 & 任务", "错误堆栈"),
    send("routines", "示例 & 任务", "定时任务已完成"),
    send("planLimits", "5 小时限额已用 90%", "alice@example.com · 14:00 重置")
  ])
  assert.deepEqual(queue.map(e => e.kind), kinds)
  assert.equal(queue[0].body, "完成 内容")
  assert.equal(queue[1].body, undefined)
  assert.equal(queue[2].body, undefined)
  assert.equal(queue[4].title, "5 小时限额已用 90%")
  assert.equal(queue[4].body, "14:00 重置")
  assert.ok(queue.every(e => e.sound === true))
  assert.equal(new Set(queue.map(e => e.id)).size, 5)
  const sample = queue
  // Quota account label stripping, keyword collision, free-text rejection, & title guard
  await send("planLimits", "Weekly limit reached", "Personal Account · resets 18:00")
  assert.equal(queue[5].title, "Weekly limit reached")
  assert.equal(queue[5].body, "resets 18:00")
  await send("planLimits", "Weekly Alice limit reached", "resets Alice Limited")
  assert.equal(queue[6].title, "")
  assert.equal(queue[6].body, "")
  await send("planLimits", "Alice Limited", "resets Monica 18:00")
  assert.equal(queue[7].title, "")
  assert.equal(queue[7].body, "")
  await send("planLimits", "Personal Account", "额度已用完，张三重置")
  assert.equal(queue[8].title, "")
  assert.equal(queue[8].body, "")
  await send("planLimits", "5 小时限额已用完", "Alice Limited · 14:00 重置")
  assert.equal(queue[9].body, "14:00 重置")
  // Secret, API Key, client_secret, single-star/underscore split email, and bare URL scrubbing
  await send("turnEnded", "**password**：DEMO", "API Key: DEMO")
  assert.equal(queue[10].title + queue[10].body, "")
  await send("turnEnded", "**client_secret**: DEMO", "AWS_SECRET_ACCESS_KEY=DEMO")
  assert.equal(queue[11].title + queue[11].body, "")
  await send("turnEnded", "联系 alice@*example*.com 和 alice@_example_.com", "见 https://internal.example/a?x=1 passwd=abc")
  assert.equal(queue[12].title, "联系 和")
  assert.equal(queue[12].body, "")
  // preview=false hides both session and planLimits details
  prefs.preview = prefs.sound = false
  await send("turnEnded", "private name", "private body")
  assert.equal(queue[13].sound, false)
  assert.equal(queue[13].title, undefined)
  assert.equal(queue[13].body, undefined)
  await send("planLimits", "私人会话标题", "5 小时限额已用完，14:00 重置")
  assert.equal(queue[14].title, undefined)
  assert.equal(queue[14].body, undefined)
  await events["action.run"]({action:config.actions[0].id,locale:"zh-CN"})
  assert.equal(queue[15].kind, "test")
  await Promise.all(Array.from({length:42}, () => send("error")))
  assert.equal(queue.length, 32)
  await advance(91000)
  assert.deepEqual(queue, [])
  prefs.preview = prefs.sound = true
  await testActivity(send)
  await testDuration(send)
  await testLive(send)
  assert.equal(forbiddenCalls, 0)
  console.log(JSON.stringify({islandQueueV1: sample}))
}
async function testActivity(send) {
  const session = {origin: "user", parentId: null, id: "a", title: "任务 alice@example.com",
    state: "running", turnStartedAt: now - 1000, doing: "working"}
  const emit = changes => events["session.activityChanged"]({session: {...session, ...changes}})
  const plan = {done: 1, total: 4, current: 2, step: "正在验证"}
  const waiting = {doing: "waiting_background", background: {subagents: 2}}
  const model = {doing: "waiting_model"}
  for (const other of [{origin: "routine"}, {origin: "subagent"}, {parentId: "p"}, {archived: true},
    {turnStartedAt: null}, {state: "ready"}, {plan: {done: 5, total: 4}}]) await emit({plan, ...other})
  prefs.planProgress = prefs.backgroundAgents = prefs.modelWait = false
  await emit({...waiting, plan})
  await emit(model)
  assert.deepEqual(queue, [])
  assert.equal(timers.size, 0)
  prefs.planProgress = prefs.backgroundAgents = prefs.modelWait = true
  await Promise.all([emit({plan}), emit({plan})])
  await emit({plan: {...plan, done: 2}})
  assert.equal(queue.length, 1)
  assert.equal(queue[0].kind, "progress")
  assert.equal(queue[0].title, "任务")
  assert.match(queue[0].body, /1\/4/)
  assert.match(queue[0].body, /正在验证/)
  assert.doesNotMatch(JSON.stringify(queue), /example/)
  await advance(10000)
  await emit({plan})
  await emit({plan: {...plan, done: 2, step: "password=demo"}, title: "password=demo"})
  assert.doesNotMatch(queue[1].body, /demo/)
  assert.equal(queue.length, 2)
  assert.equal(queue[1].title, "")
  await emit({doing: "waiting_background", background: {commands: 3, subagents: 0}})
  await emit({background: {subagents: 1}})
  await emit(waiting)
  await emit(waiting)
  await emit({})
  await emit({background: {commands: 1}})
  await emit({background: {subagents: 1}})
  assert.equal(queue.length, 3)
  await emit({background: {subagents: 0}})
  await emit({background: null})
  assert.deepEqual(queue.slice(2).map(r => r.kind), ["agentsWaiting", "agentsDone"])
  assert.doesNotMatch(queue.at(-1).body, /成功/)
  assert.ok(queue.every(r => !r.sound))
  session.turnStartedAt = now
  await emit(waiting)
  await emit({background: null})
  assert.equal(queue.at(-1).kind, "agentsDone")
  assert.equal(queue.length, 6)
  await emit({...waiting, turnStartedAt: null})
  await emit({...waiting, turnStartedAt: null})
  await emit({state: "ready", turnStartedAt: null, background: null})
  assert.deepEqual(queue.slice(6).map(r => r.kind), ["agentsWaiting", "agentsDone"])
  await emit({state: "ready", turnStartedAt: null})
  await advance(16000)
  assert.deepEqual(queue, [])

  await emit(model)
  await advance(30000)
  await emit({})
  await advance(30000)
  assert.equal(gets, 0)
  for (const changed of [{doing: "working"}, {turnStartedAt: now}, {origin: "subagent"}, null]) {
    current = changed && {...session, ...model, ...changed}
    await emit(model)
    await advance(60000)
    assert.deepEqual(queue, [])
  }
  assert.equal(gets, 4)
  current = {...session, ...model, title: "复核后的名称"}
  await emit(model)
  await advance(59000)
  await emit(model)
  assert.equal(gets, 4)
  await advance(1000)
  assert.equal(gets, 5)
  assert.equal(queue.length, 1)
  assert.equal(queue[0].kind, "modelWait")
  assert.equal(queue[0].title, current.title)
  assert.equal(queue[0].sound, false)
  await emit({})
  await emit(model)
  await advance(61000)
  assert.equal(gets, 5)
  assert.deepEqual(queue, [])

  // An old sessions.get may resolve after the next turn has already started.
  let resolveGet
  session.turnStartedAt = now
  const stale = {...session, ...model}
  current = {id: session.id, then(resolve) { resolveGet = resolve }}
  await emit(model)
  const checking = advance(60000)
  await Promise.resolve()
  session.turnStartedAt = now
  await emit({})
  resolveGet(stale)
  await checking
  assert.equal(gets, 6)
  assert.deepEqual(queue, [])

  session.turnStartedAt = now
  await emit(model)
  await emit({plan})
  await send("permission", "隐私测试")
  prefs.preview = false
  await events["settings.changed"]({key: "preview", value: false})
  await emit({...waiting, plan})
  await emit(model)
  await advance(61000)
  assert.equal(gets, 6)
  assert.equal(queue.length, 1)
  assert.equal(queue[0].title, undefined)
  prefs.preview = true
  await Promise.all(Array.from({length: 31}, () => send("error")))
  const original = structuredClone(queue)
  await emit({plan})
  assert.deepEqual(queue, original)
  await advance(91000)
  for (let i = 0; i < 12; i++) await emit({id: "session" + i, plan})
  assert.equal(queue.length, 8)
  await Promise.all(Array.from({length: 32}, () => send("error")))
  assert.equal(queue.length, 32)
  assert.ok(queue.every(r => r.kind === "error"))
  await advance(91000)
}

async function testDuration(send) {
  const lastTurn = {outcome: "end_turn", endedAt: now - 100, durationMs: 12001, changedFiles: 3}
  const match = {origin: "user", id: sid(1), title: "项目", model: "gpt-6.3-astra", state: "ready",
    turnStartedAt: null, lastTurn}
  sessions = [match]
  const before = lists
  prefs.completionDuration = false
  await send("turnEnded", "项目")
  assert.equal(queue.at(-1).durationMs, undefined)
  assert.equal(queue.at(-1).sessionId, match.id)
  assert.equal(queue.at(-1).changedFiles, 3)
  assert.equal(queue.at(-1).model, match.model)
  prefs.completionDuration = true
  prefs.preview = false
  await send("turnEnded", "项目")
  assert.equal(queue.at(-1).durationMs, undefined)
  prefs.preview = true
  await send("routines", "项目")
  assert.equal(lists, before + 1)
  assert.equal(queue.at(-1).sessionId, undefined)
  prefs.sessionLinks = prefs.fileStats = prefs.showModel = false
  await send("turnEnded", "项目")
  assert.equal(queue.at(-1).durationMs, 12001)
  for (const field of ["sessionId", "changedFiles", "model"]) assert.equal(queue.at(-1)[field], undefined)
  prefs.sessionLinks = prefs.fileStats = prefs.showModel = true
  await send("turnEnded", "项目 · 已完成")
  assert.equal(queue.at(-1).durationMs, 12001)
  assert.equal(queue.at(-1).sessionId, match.id)
  sessions = [{...match, model: "sk-123456789", id: "bad", lastTurn: {...lastTurn, changedFiles: -1}}]
  await send("turnEnded", "项目")
  for (const field of ["sessionId", "changedFiles", "model"]) assert.equal(queue.at(-1)[field], undefined)
  sessions = [{...match, lastTurn: {...lastTurn, durationMs: null, changedFiles: 0}}]
  await send("turnEnded", "项目")
  assert.equal(queue.at(-1).changedFiles, 0)
  assert.equal(queue.at(-1).durationMs, undefined)
  sessions = "pending"
  const slow = send("turnEnded", "项目", "保留摘要")
  const approval = send("permission", "审批")
  await new Promise(resolve => setImmediate(resolve))
  await advance(350)
  await Promise.all([slow, approval])
  assert.equal(queue.at(-2).body, "保留摘要")
  assert.equal(queue.at(-2).durationMs, undefined)
  assert.equal(queue.at(-1).kind, "permission")
  for (const rows of [null, [], [match, {...match, id: "b"}], [{...match, title: "项目二"}],
    [{...match, state: "running"}], [{...match, origin: "routine"}],
    [match, ...Array(199).fill({...match, title: "其他"})],
    ...[{durationMs: 0}, {durationMs: 1.5}, {durationMs: "100"}, {outcome: "failed"},
      {endedAt: now - 16000}, {endedAt: now + 1}].map(v => [{...match, lastTurn: {...lastTurn, ...v}}])]) {
    sessions = rows
    await send("turnEnded", "项目", "摘要")
    assert.equal(queue.at(-1).kind, "turnEnded")
    assert.equal(queue.at(-1).body, "摘要")
    assert.equal(queue.at(-1).durationMs, undefined)
    if (!rows || rows.length !== 1 || rows[0].lastTurn?.durationMs === 12001) {
      for (const field of ["sessionId", "changedFiles", "model"]) assert.equal(queue.at(-1)[field], undefined)
    }
  }
}

function sid(n) {
  return "01234567-89ab-4cde-8123-" + String(n).padStart(12, "0")
}

async function testLive(send) {
  await advance(91000)
  current = null
  const emit = session => events["session.activityChanged"]({session})
  const finish = (session, outcome, endedAt = now) => events["session.turnEnded"]({
    session: {...session, state: "ready", turnStartedAt: null, lastTurn: {endedAt, outcome}}, outcome
  })
  const toggle = (key, value) => {
    prefs[key] = value
    return events["settings.changed"]({key, value})
  }
  const first = {id: sid(1), origin: "user", title: "项目 alice@example.org", state: "running",
    turnStartedAt: now - 1000, doing: "edit", model: "gpt-6.3-astra", background: {subagents: 2},
    plan: {done: 1, total: 4, step: "联调 https://private.example"}, activity: {title: "私密命令"}}
  await emit({...first, origin: "subagent"})
  await emit({...first, parentId: sid(2)})
  assert.deepEqual(live, [])
  await emit(first)
  assert.equal(queue.at(-1).sessionId, first.id)
  assert.equal(live[0].progress, 0.25)
  assert.equal(live[0].title, "项目")
  assert.match(live[0].body, /编辑.*1\/4.*联调.*gpt-6.3-astra.*2 个子智能体/)
  assert.doesNotMatch(JSON.stringify(live), /example|私密命令/)
  const endedAt = now
  await finish(first, "end_turn")
  assert.deepEqual(live, [])
  assert.equal(queue.filter(r => r.kind === "turnEnded").length, 0)
  await emit(first)
  assert.deepEqual(live, [])
  await advance(1)
  const second = {...first, turnStartedAt: now, lastTurn: {endedAt, outcome: "end_turn"}}
  await emit(second)
  await emit({...second, doing: "search", plan: {...first.plan, done: 2}})
  assert.equal(live[0].progress, 0.5)
  assert.match(live[0].body, /搜索/)
  await emit({...second, state: "awaiting_permission"})
  await finish(first, "cancelled", endedAt)
  await emit(first)
  assert.equal(live[0].startedAt, second.turnStartedAt)
  assert.match(live[0].body, /等待授权/)
  for (const n of [2, 3, 4]) await emit({...second, id: sid(n), plan: null})
  assert.deepEqual(live.map(r => r.sessionId), [sid(1), sid(4), sid(3)])
  await finish({...second, id: sid(4)}, "error")
  assert.deepEqual(live.map(r => r.sessionId), [sid(1), sid(3), sid(2)])
  for (const n of [2, 3]) await finish({...second, id: sid(n)}, "interrupted")
  await toggle("planProgress", false)
  assert.equal(live[0].progress, undefined)
  assert.doesNotMatch(live[0].body, /联调|步/)
  await toggle("showModel", false)
  byId.set(second.id, {...second, doing: "writing"})
  await advance(30000)
  assert.equal(live[0].at, now)
  assert.match(live[0].body, /撰写/)
  assert.doesNotMatch(live[0].body, /gpt|联调|步/)
  let release
  byId.set(second.id, new Promise(resolve => { release = resolve }))
  const checking = advance(30000)
  await new Promise(resolve => setImmediate(resolve))
  await finish(second, "cancelled")
  await emit({...second, turnStartedAt: now + 1})
  release(second)
  await checking
  assert.deepEqual(live, [])
  await advance(1)
  const third = {...second, turnStartedAt: now, title: "password=hidden", model: "sk-123456789",
    plan: {...first.plan, step: "token=hidden"}}
  await toggle("showModel", true)
  await toggle("planProgress", true)
  await emit(third)
  assert.equal(live.length, 1)
  assert.doesNotMatch(JSON.stringify(live), /hidden|123456789/)
  byId.set(third.id, {...third, state: "failed"})
  await advance(30000)
  assert.deepEqual(live, [])
  await emit(third)
  await toggle("liveActivities", false)
  assert.deepEqual(live, [])
  await toggle("liveActivities", true)
  await emit(third)
  await send("permission", "标题")
  await toggle("preview", false)
  assert.deepEqual(live, [])
  assert.ok(queue.every(r => !r.sessionId && !r.title && !r.body))
  await advance(91000)
  assert.equal(timers.size, 0)
  byId.clear()
}

main().catch(err => { console.error(err); process.exitCode = 1 })
