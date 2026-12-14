// Exercise the actual package against a local, permission-limited Kettu API.
const assert = require("node:assert/strict")
const {readFileSync} = require("node:fs")
const vm = require("node:vm")
const root = __dirname + "/kitty-island/"
const config = JSON.parse(readFileSync(root + "plugin.json")).extensions["sh.kettu"]
assert.deepEqual(config.permissions, ["sessions.content"])
assert.equal(config.channels[0].id, "island")
assert.deepEqual(config.settings.map(s => s.key), ["preview", "sound", "remoteWaiting", "stuckMinutes"])
const events = {}
const prefs = {preview: true, sound: true, remoteWaiting: true, stuckMinutes: "5"}
let queue = null, seq = 0, now = Date.now(), timer
const kettu = {
  on(name, fn) { events[name] = fn },
  async call(name, key, data) {
    if (name === "random.bytes") return (++seq).toString(16).padStart(key * 2, "0")
    if (name === "settings.get") return prefs[key]
    assert.equal(key, "islandQueueV1")
    if (name === "storage.get") return queue
    assert.equal(name, "storage.set")
    queue = JSON.parse(JSON.stringify(data))
  }
}
vm.runInNewContext(readFileSync(root + config.script, "utf8"), {
  kettu, Date: {now: () => now},
  setTimeout(fn) {timer = fn; return 1}, clearTimeout() {timer = null}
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
  now += 91000
  await timer()
  assert.deepEqual(queue, [])
  console.log(JSON.stringify({islandQueueV1: sample}))
}
main().catch(err => { console.error(err); process.exitCode = 1 })
