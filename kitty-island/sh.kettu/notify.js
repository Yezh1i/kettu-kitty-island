// 完成通知只来自渠道。转发器还会按 turnEnded 勾选状态和最新设置复核活动提醒。
const kinds = ["permission", "turnEnded", "error", "routines", "planLimits"]
const activityKinds = ["progress", "agentsWaiting", "agentsDone", "modelWait"]
const turns = new Map()
const waitingAgents = new Set()
const lifetime = 90000
const activityLifetime = 15000
const storageKey = "islandQueueV1"
const secretRe = /(?:bearer\s+|sk-[\w-]{8}|gh[pousr]_|github_pat_|-----BEGIN .*PRIVATE KEY|(?:[\w-]*secret[\w-]*|password|passwd|[\w-]*token[\w-]*|(?:api|access|private)[\s_-]*key|密码|密钥|令牌)[\s"'`*~_:：=]{0,6}[:=：])/i
const emailRe = /[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi
const urlRe = /[a-z][a-z0-9+.-]*:\/\/\S+/gi
const zhTime = "(?:(?:今天|明天|周[一二三四五六日天]|星期[一二三四五六日天]|\\d{1,2}\\s*月\\s*\\d{1,2}\\s*日|\\d{1,2}[/-]\\d{1,2})\\s*)?(?:\\d{1,2}:\\d{2}(?:\\s*[AP]M)?|\\d+\\s*(?:分钟|小时|天)后?)"
const enTime = "(?:(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Wed|Thu|Fri|Sat|Sun|Today|Tomorrow|January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\\s+)?(?:\\d{1,2}:\\d{2}(?:\\s*[AP]M)?|\\d+\\s*(?:min|mins|minute|minutes|hr|hrs|hour|hours|day|days|[smhd])|\\d{1,2}[/-]\\d{1,2}(?:\\s+\\d{1,2}:\\d{2})?)"
const zhWin = "(?:\\d+\\s*(?:小时|天|周|月|分钟)|每日|每周|每月|年度|会话|套餐)"
const enWin = "(?:\\d+[-\\s]?(?:hour|day|week|month|minute)s?|daily|weekly|monthly|annual|session|plan)"
const scopeModel = "(?:Claude|Codex|Gemini|OpenAI|Anthropic|GPT|Opus|Sonnet|Haiku|Pro|Flash|Mini|Max)(?:[-\\s]?[0-9.]+)?"
// 严格整段模板白名单：无自由账号文本槽位，仅允许明确时间、时长、窗口和已知模型名。
const quotaExactRes = [
  new RegExp(`^(?:将于\\s*)?${zhTime}\\s*重置$`, "i"),
  new RegExp(`^resets(?:\\s+(?:at|in|on))?\\s+${enTime}$`, "i"),
  /^(?:可以继续用了|you can carry on|carry on|go on)$/i,
  new RegExp(`^(?:${zhWin}(?:\\s*[·•\\-]\\s*${scopeModel})?\\s*)?(?:限额|额度)(?:已用\\s*\\d+%|剩余\\s*\\d+%|已用完(?:[，,]\\s*(?:将于\\s*)?${zhTime}\\s*重置)?|已重置)$`, "i"),
  new RegExp(`^(?:${enWin}(?:\\s*[·•\\-]?\\s*${scopeModel})?\\s+)?limit\\s+(?:\\d+%\\s+(?:used|left)|reached(?:\\s*,\\s*resets(?:\\s+(?:at|in|on))?\\s+${enTime})?|reset)$`, "i"),
]
const quotaLikeRe = /(?:限额|额度|\blimit\b)/i
let pending = Promise.resolve()
let cleanup

function serialize(work) {
  const job = pending.then(work)
  pending = job.catch(() => {})
  return job
}

function clip(text, limit) {
  const chars = Array.from(text)
  return chars.length <= limit ? text : chars.slice(0, limit - 1).join("").trimEnd() + "…"
}

function hasSecret(text) {
  return secretRe.test(text)
}

function stripMarkdown(line) {
  return line.replace(/!?\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]/g, " ")
    .replace(/^\s*(?:#{1,6}|>|[-+*])\s+|\*\*|__|~~|\x60/g, "")
    .replace(/\*([^*\n]+)\*/g, "$1")
    .replace(/(^|[^A-Za-z0-9])_([^_\n]+)_(?=[^A-Za-z0-9]|$)/g, "$1$2")
}

function scrub(line) {
  const unmd = stripMarkdown(line)
  if (hasSecret(unmd)) return ""
  const clean = unmd.replace(urlRe, "…")
    .replace(emailRe, "")
    .replace(/\s+/g, " ")
    .replace(/^[\s·•]+|[\s·•]+$/g, "")
    .trim()
  return hasSecret(clean) ? "" : clean
}

function preview(value, limit) {
  if (typeof value !== "string" || hasSecret(value)) return ""
  const line = value.split(/[\n\r]/).find(s => s.trim()) || ""
  if (/^\s*(?:\x60{3}|~~~)/.test(line)) return ""
  const clean = scrub(line)
  return clean ? clip(clean, limit) : ""
}

function isSafeQuotaSegment(clean) {
  return quotaExactRes.some(re => re.test(clean))
}

function quotaBody(value, limit) {
  if (typeof value !== "string" || hasSecret(value)) return ""
  const line = value.split(/[\n\r]/).find(s => s.trim()) || ""
  if (/^\s*(?:\x60{3}|~~~)/.test(line)) return ""
  const kept = []
  for (const part of line.split(/\s*[·•]\s*/)) {
    const raw = part.trim()
    if (!raw) continue
    emailRe.lastIndex = 0
    urlRe.lastIndex = 0
    if (hasSecret(raw) || emailRe.test(raw) || urlRe.test(raw)) continue
    const clean = scrub(raw)
    emailRe.lastIndex = 0
    urlRe.lastIndex = 0
    if (!clean || emailRe.test(clean) || urlRe.test(clean)) continue
    if (isSafeQuotaSegment(clean)) kept.push(clean)
  }
  const joined = kept.join(" · ")
  return joined ? clip(joined, limit) : ""
}

function quotaTitle(value, limit) {
  const clean = preview(value, limit)
  if (!clean) return ""
  // 额度标题强制完整符合白名单模板；校验不通过时返回空串，回退到固定安全标题。
  return isSafeQuotaSegment(clean) ? clean : ""
}

async function update(entry, hide = false) {
  const current = await kettu.call("storage.get", storageKey)
  const rows = Array.isArray(current) ? current.slice(-32) : []
  const now = Date.now()
  const isActivity = r => activityKinds.includes(r.kind)
  const expires = r => r.at + (isActivity(r) ? activityLifetime : lifetime)
  if (entry) rows.push(entry)
  const fresh = rows.filter(r => r && Number.isSafeInteger(r.at) && r.at <= now && expires(r) > now)
  // 活动最多占八格。满队列先淘汰活动，不能挤掉原通知。
  const activity = fresh.filter(isActivity)
  const drop = hide ? activity.length : Math.max(0, activity.length - 8, fresh.length - 32)
  const removed = new Set(activity.slice(0, drop))
  let kept = fresh.filter(r => !removed.has(r)).slice(-32)
  if (hide) kept = kept.map(({id, at, kind, sound}) => ({id, at, kind, sound}))
  if (entry || rows.length !== kept.length || (hide && kept.length)) {
    await kettu.call("storage.set", storageKey, kept)
  }
  if (cleanup !== undefined) clearTimeout(cleanup)
  if (kept.length) {
    const delay = Math.max(100, Math.min(...kept.map(expires)) - now + 100)
    cleanup = setTimeout(() => serialize(() => update(null)).catch(() => {}), delay)
  }
}

function mainSession(s) {
  return s?.origin === "user" && s.parentId == null && !s.archived && typeof s.id === "string" && s.id.length > 0
}

function sessionUUID(value) {
  return typeof value === "string" && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(value)
}

function safeModel(value) {
  // 只接受短模型标识，拒绝地址、账号、自由文本及凭证。
  return typeof value === "string" && /^[a-z0-9][a-z0-9._-]{0,47}$/i.test(value) &&
    !hasSecret(value) ? value : ""
}

async function flags(...keys) {
  const values = await Promise.all(keys.map(key => kettu.call("settings.get", key)))
  return Object.fromEntries(keys.map((key, i) => [key, values[i] !== false]))
}

async function completionDetails(title, at) {
  // 渠道没有会话 ID。只比较未经裁切、脱敏的完整名称，列表可能截断时放弃匹配。
  if (!title || title.length >= 200 || !title.trim()) return
  try {
    const options = await flags("completionDuration", "sessionLinks", "fileStats", "showModel")
    if (!Object.values(options).some(Boolean)) return
    const limit = 200
    let timer
    const timeout = new Promise(resolve => { timer = setTimeout(() => resolve({}), 350) })
    const {sessions} = await Promise.race([
      kettu.call("sessions.list", {origins: ["user"], limit}), timeout
    ]).finally(() => clearTimeout(timer))
    if (!Array.isArray(sessions) || sessions.length >= limit) return
    const name = title.replace(/\s*[·•]\s*(已完成|completed|done)\s*$/i, "")
    if (!name.trim()) return
    const matches = sessions.filter(s => mainSession(s) && (s.title === title || s.title === name))
    if (matches.length !== 1) return
    const s = matches[0], last = s.lastTurn
    if (s.state !== "ready" || s.turnStartedAt != null || last?.outcome !== "end_turn" ||
        !Number.isSafeInteger(last.endedAt) || last.endedAt > at || at - last.endedAt > 15000) return
    const fields = {}
    if (options.completionDuration && Number.isSafeInteger(last.durationMs) &&
        last.durationMs > 0 && last.durationMs <= 7 * 86400000) fields.durationMs = last.durationMs
    if (options.sessionLinks && sessionUUID(s.id)) fields.sessionId = s.id
    if (options.fileStats && Number.isSafeInteger(last.changedFiles) && last.changedFiles >= 0 && last.changedFiles <= 99999) {
      fields.changedFiles = last.changedFiles
    }
    const model = safeModel(s.model)
    if (options.showModel && model) fields.model = model
    return fields
  } catch {
    // 摘要权限不可用或旧版接口失败时，照常转发完成通知。
  }
}

function enqueue(kind, title, text) {
  const at = Date.now()
  return serialize(async () => {
    const show = await kettu.call("settings.get", "preview") !== false
    const sound = await kettu.call("settings.get", "sound") !== false
    const id = await kettu.call("random.bytes", 16)
    const entry = {id, at, kind, sound}
    if (show && kind !== "test") {
      if (kind === "planLimits") {
        entry.title = quotaTitle(title, 42)
        entry.body = quotaBody(text, 72)
      } else {
        entry.title = preview(title, 42)
        if (kind === "turnEnded" || kind === "routines") entry.body = preview(text, 56)
        if (kind === "turnEnded" && entry.title) {
          Object.assign(entry, await completionDetails(title, at))
        }
      }
    }
    await update(entry, !show)
  })
}

async function silent(kind, session, body) {
  const id = await kettu.call("random.bytes", 16)
  const entry = {id, at: Date.now(), kind, sound: false, title: preview(session.title, 42), body}
  // 即使关闭点击回跳，转发器仍需按会话抑制已挂岛的旧版提醒。
  if (sessionUUID(session.id)) entry.sessionId = session.id
  await update(entry)
}

function cancelWait(turn) {
  if (turn?.timer !== undefined) {
    clearTimeout(turn.timer)
    delete turn.timer
  }
}

function forget(id) {
  cancelWait(turns.get(id))
  turns.delete(id)
}

function watchModel(id, turn) {
  if (turn.timer !== undefined || turn.reminded) return
  const timer = turn.timer = setTimeout(async () => {
    try {
      if (turn.timer !== timer) return
      const s = await kettu.call("sessions.get", id)
      // 复核期间仍可收到活动事件，入队前再次校验定时器身份。
      await serialize(async () => {
        if (turn.timer !== timer || !mainSession(s) || s.id !== id || s.state !== "running" ||
            s.turnStartedAt !== turn.start || s.doing !== "waiting_model") return
        if (await kettu.call("settings.get", "preview") === false ||
            await kettu.call("settings.get", "modelWait") === false) return
        await silent("modelWait", s, "已等待至少 1 分钟")
        turn.reminded = true
      })
    } catch {
      // 会话消失或查询失败时不猜测状态，也不记录错误原文。
    } finally {
      if (turn.timer === timer) delete turn.timer
    }
  }, 60000)
}

async function backgroundActivity(s) {
  const {id, background} = s
  const count = background === null ? 0 : background?.subagents
  const waiting = s.state === "running" && s.doing === "waiting_background" &&
    Number.isSafeInteger(count) && count > 0
  if (!waiting && !waitingAgents.has(id)) return
  if (await kettu.call("settings.get", "backgroundAgents") === false) {
    waitingAgents.delete(id)
    return
  }
  if (waiting && !waitingAgents.has(id)) {
    await silent("agentsWaiting", s, `${count} 个子智能体仍在运行`)
    if (waitingAgents.size >= 64) waitingAgents.delete(waitingAgents.values().next().value)
    waitingAgents.add(id)
  } else if (count === 0 && waitingAgents.delete(id)) {
    await silent("agentsDone", s, "点击返回 Kettu 查看结果")
  }
}

const liveKey = "islandLiveV2"
const live = new Map()
const ended = new Map()
const phases = new Map(Object.entries({
  thinking: "思考中", execute: "执行命令", read: "读取中", search: "搜索中", fetch: "获取内容",
  edit: "编辑中", writing: "撰写中", compacting: "压缩上下文", approval: "等待授权",
  question: "等待回答", working: "工作中", waiting_background: "等待后台任务", waiting_model: "等待模型响应"
}))
let renewal, lastPublished

function validPlan(plan) {
  return plan && Number.isSafeInteger(plan.done) && Number.isSafeInteger(plan.total) &&
    plan.total > 0 && plan.done >= 0 && plan.done <= plan.total
}

function timestamp(value) {
  return Number.isSafeInteger(value) && value > 0 && value <= Date.now()
}

function liveItem(s) {
  const waiting = s.state === "awaiting_permission" || s.doing === "approval" || s.doing === "question"
  if (s.state !== "running" && s.state !== "awaiting_permission") return
  const start = s.turnStartedAt
  if (start == null ? !waiting && s.doing !== "waiting_background" : !timestamp(start)) return
  const phase = waiting && s.doing !== "question" ? "等待授权" : phases.get(s.doing) || "工作中"
  const item = {sessionId: s.id, at: Date.now(), title: preview(s.title, 42) || "Kettu",
    waiting, phase, model: safeModel(s.model)}
  if (start != null) item.startedAt = start
  const {plan, background} = s
  if (validPlan(plan)) {
    item.progress = plan.done / plan.total
    const step = preview(plan.step, 32)
    item.step = [plan.done + "/" + plan.total + " 步", step].filter(Boolean).join(" · ")
  }
  if (Number.isSafeInteger(background?.subagents) && background.subagents > 0) {
    item.agents = background.subagents + " 个子智能体"
  }
  return item
}

function liveRow(item, options) {
  const {sessionId, at, title, startedAt, phase, step, model, agents, progress} = item
  const body = [phase, options.planProgress && step, options.showModel && model,
    options.backgroundAgents && agents].filter(Boolean).join(" · ")
  const row = {sessionId, at, title, body}
  if (startedAt != null) row.startedAt = startedAt
  if (options.planProgress && progress != null) row.progress = progress
  return row
}

async function publishLive() {
  for (const [id, item] of live) {
    if (Date.now() - item.at >= 75000 || !timestamp(item.at)) live.delete(id)
  }
  if (live.size && renewal === undefined) {
    renewal = setTimeout(renewLive, 30000)
  } else if (!live.size && renewal !== undefined) {
    clearTimeout(renewal)
    renewal = undefined
  }
  const options = live.size && await flags("planProgress", "showModel", "backgroundAgents")
  // 最新事件优先，同级续租不改变顺序。前三项结束时从其余活动中补位。
  const rows = [...live.values()].reverse().sort((a, b) => Number(b.waiting) - Number(a.waiting))
    .slice(0, 3).map(item => liveRow(item, options))
  const json = JSON.stringify(rows)
  if (json === lastPublished) return
  await kettu.call("storage.set", liveKey, rows)
  lastPublished = json
}

async function renewLive() {
  const timerId = renewal
  // 查询在串行写队列之外执行，迟到的结果不能覆盖新活动或复活已结束的轮次。
  const checks = [...live].map(async ([id, item]) => {
    let timer
    try {
      const timeout = new Promise(resolve => { timer = setTimeout(resolve, 2000) })
      const s = await Promise.race([kettu.call("sessions.get", id), timeout])
      if (s === undefined) return
      const next = mainSession(s) && s.id === id && liveItem(s)
      return {id, item, next}
    } catch {
      // 暂时无法读取不续租。转发器也会单独校验 75 秒时限。
    } finally {
      clearTimeout(timer)
    }
  })
  const results = await Promise.all(checks)
  return serialize(async () => {
    if (renewal !== timerId) return
    renewal = undefined
    const options = await flags("preview", "liveActivities")
    if (!options.preview || !options.liveActivities) live.clear()
    for (const result of results) {
      if (!result) continue
      const {id, item, next} = result
      if (live.get(id) !== item) continue
      if (next && next.startedAt === item.startedAt) live.set(id, next)
      else {
        live.delete(id)
        forget(id)
        waitingAgents.delete(id)
      }
    }
    await publishLive()
  }).catch(() => {})
}

async function trackLive(s) {
  if (!sessionUUID(s.id)) return
  const item = liveItem(s)
  live.delete(s.id)
  if (item && await kettu.call("settings.get", "liveActivities") !== false) {
    if (live.size >= 64) live.delete(live.keys().next().value)
    live.set(s.id, item)
  }
  await publishLive()
}

function oldEvent(s, ending = false) {
  const current = live.get(s.id)?.startedAt ?? turns.get(s.id)?.start
  const start = s.turnStartedAt
  if (timestamp(start) && start <= (ended.get(s.id) || 0)) return true
  // 新轮的活动快照可能仍带着上一轮 lastTurn，不能用它判定当前活动过期。
  const active = !ending && (s.state === "running" || s.state === "awaiting_permission")
  const clock = active ? start ?? s.updatedAt : s.lastTurn?.endedAt ?? start ?? s.updatedAt
  return current != null && timestamp(clock) && clock < current
}

async function endActivity(s) {
  if (!s?.id || oldEvent(s, true)) return
  const {id} = s
  const end = s.lastTurn?.endedAt
  const start = live.get(id)?.startedAt ?? turns.get(id)?.start ?? s.turnStartedAt
  const cutoff = timestamp(end) ? end : start
  if (timestamp(cutoff)) {
    if (ended.size >= 128) ended.delete(ended.keys().next().value)
    ended.set(id, Math.max(ended.get(id) || 0, cutoff))
  }
  forget(id)
  waitingAgents.delete(id)
  live.delete(id)
  if (sessionUUID(id)) await publishLive()
}

async function activity(s) {
  if (s?.archived && (live.has(s.id) || turns.has(s.id))) return endActivity(s)
  if (!mainSession(s) || oldEvent(s)) return
  const {id, turnStartedAt: start, plan} = s
  let turn = turns.get(id)
  if (await kettu.call("settings.get", "preview") === false) {
    live.clear()
    await publishLive()
    waitingAgents.delete(id)
    return forget(id)
  }
  await trackLive(s)
  if (turn && timestamp(start) && turn.start !== start) waitingAgents.delete(id)
  // Kettu may clear turnStartedAt while the subagents are still running.
  await backgroundActivity(s)
  if (s.state === "awaiting_permission" && turn && start === turn.start) return cancelWait(turn)
  if (s.state !== "running" || !timestamp(start)) return forget(id)
  if (turn?.start !== start) {
    forget(id)
    if (turns.size >= 64) forget(turns.keys().next().value)
    turn = {start}
    turns.set(id, turn)
  }
  if (s.doing === "waiting_model" && await kettu.call("settings.get", "modelWait") !== false) {
    watchModel(id, turn)
  } else cancelWait(turn)

  if (!validPlan(plan)) return
  const progress = `${plan.done}/${plan.total}`
  if (turn.progress === progress || (turn.sentAt !== undefined && Date.now() - turn.sentAt < 10000) ||
      await kettu.call("settings.get", "planProgress") === false) return
  const step = preview(plan.step, 32)
  await silent("progress", s, [`已完成 ${progress} 步`, step].filter(Boolean).join(" · "))
  turn.progress = progress
  turn.sentAt = Date.now()
}

kettu.on("session.activityChanged", ({session}) => serialize(() => activity(session)).catch(() => {}))
kettu.on("session.turnEnded", ({session}) => serialize(() => endActivity(session)).catch(() => {}))

kettu.on("settings.changed", ({key, value}) => {
  if (value === false && (key === "preview" || key === "approvalButtons") && typeof cancelAsks === "function") {
    cancelAsks()
  }
  if (value !== false) return
  return serialize(async () => {
    if (key === "preview" || key === "backgroundAgents") waitingAgents.clear()
    for (const [id, turn] of turns) {
      if (key === "preview") forget(id)
      if (key === "modelWait") cancelWait(turn)
    }
    if (key === "preview" || key === "liveActivities") live.clear()
    if (["preview", "liveActivities", "planProgress", "showModel", "backgroundAgents"].includes(key)) {
      await publishLive()
    }
    if (key === "preview") await update(null, true)
  })
})

kettu.on("channel.notice", notice => {
  if (notice.channel === "island" && kinds.includes(notice.kind)) {
    const queued = enqueue(notice.kind, notice.title, notice.text)
    if (notice.kind === "permission" && typeof askPermission === "function") {
      Promise.resolve().then(() => askPermission(notice)).catch(() => {})
    }
    return queued
  }
})

kettu.on("action.run", async ({action, locale}) => {
  if (action !== "test") return
  await enqueue("test")
  return {notice: /^zh/i.test(locale) ? "已提交测试，请查看屏幕顶部" : "Test queued. Check the top of your screen."}
})

// BEGIN KITTY ASK V2
// Kettu 0.1.112 把请求编号生成为 p<宿主随机前缀>-<递增序号>。
// 只记序号，重复、乱序、并发一律留给原渠道，不保存审批内容。
let askPrefix, activeAsk
let lastAskNumber = 0
const askSeconds = 30
const askCommands = new Set([
  "pwd", "ls", "ls -l", "ls -la", "ls -a", "whoami", "uname -a",
  "git status", "git status -s", "git status --short", "git status --porcelain",
  "git diff", "git diff --stat", "git diff --check", "git diff --cached",
  "git branch", "git branch --show-current", "git log -1", "git log --oneline",
  "git rev-parse HEAD", "git --version", "node --version", "python3 --version",
])

function cancelAsks() {
  // process.run 不返回进程句柄。占住此槽直至结束，迟到的选择永不复用。
  if (activeAsk) activeAsk.cancelled = true
}

function askFields(notice) {
  const {title, text, request} = notice
  const {id, kind, tool, command, paths, sessionId} = request
  // 0.1.112 的 channel.notice 省略会话 ID，且私有 Bot 后代可能不可见。
  // 必须由宿主直接绑定请求与会话。禁止用标题、命令或列表唯一性代替绑定。
  if (typeof sessionId !== "string" || !sessionUUID(sessionId)) return
  // requestFacts 可截取 4000 字、20 个路径，也可能用标题代替命令。
  // 只接收已知短命令和空路径；再核对从原始输入生成的通知、活动详情。
  if (Object.keys(notice).length !== 5 || Object.keys(request).length !== 6 || kind !== "execute" ||
      !Array.isArray(paths) || paths.length !== 0 || !askCommands.has(command) ||
      (tool !== command && tool !== "Bash" && tool !== "bash") ||
      (text !== "想运行 " + command && text !== "Wants to run " + command)) return
  if (typeof title !== "string" || title.length > 36 ||
      !/^[A-Za-z0-9\u4e00-\u9fff]+(?:[ _-][A-Za-z0-9\u4e00-\u9fff]+)*$/.test(title) ||
      /[A-Za-z0-9]{16}|token|secret|password|passwd|bearer|credential|(?:api|private|access)[ _-]?key|密码|密钥|令牌|凭证|验证码/i.test(title) ||
      hasSecret(title) || hasSecret(command)) return
  return {id, title, tool, command, sessionId}
}

async function askContext(ask) {
  // 再次核对可见会话；重名、列表可能截断或上下文不全均放弃。
  const {sessions} = await kettu.call("sessions.list", {
    origins: ["user", "subagent", "routine", "task", "bot_main", "bot_work"], includeArchived: true, limit: 200
  })
  if (!Array.isArray(sessions) || sessions.length >= 200) return
  const matches = sessions.filter(s => s.title === ask.title)
  if (matches.length !== 1) return
  const s = matches[0], a = s.activity
  // 不能单靠同名、同命令关联。原会话即使已改名也仍占一个等待位。
  // 若旧请求已消失，宿主会按原 request.id 拒绝提交。
  if (sessions.some(other => other !== s && (other.waiting !== 0 ||
      other.state === "awaiting_permission" || other.attention === "permission"))) return
  // Codex 的 commandApproval 可能另附 networkApprovalContext / additionalPermissions，
  // 这些内容不在渠道中。仅接收已核对的普通 shell 工具来源。
  if (s.id !== ask.sessionId || s.origin !== "user" || s.parentId !== null || s.archived !== false ||
      (s.agent !== "claude-code" && s.agent !== "pi") ||
      typeof s.id !== "string" || !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(s.id) ||
      s.state !== "awaiting_permission" || s.attention !== "permission" || s.waiting !== 1 ||
      !Number.isSafeInteger(s.turnStartedAt) || s.turnStartedAt <= 0 ||
      a?.kind !== "execute" || !a.entry || typeof a.entry !== "string" ||
      !Number.isSafeInteger(a.startedAt) || a.startedAt < s.turnStartedAt || a.startedAt > Date.now() ||
      a.title !== ask.tool || a.detail !== ask.command) return
  return JSON.stringify([s.id, s.agent, s.turnStartedAt, a.entry, a.startedAt, s.mode, s.project])
}

async function askEnabled() {
  return await kettu.call("settings.get", "preview") === true &&
    await kettu.call("settings.get", "approvalButtons") === true
}

function askDecision(result) {
  if (result?.timedOut !== false || result.signal !== null || result.stderr !== "" ||
      result.stdoutCut !== 0 || result.stderrCut !== 0 ||
      !Number.isSafeInteger(result.durationMs) || result.durationMs < 0 ||
      result.durationMs >= askSeconds * 1000) return
  if (result.exitCode === 0 && result.stdout === "allow\n") return "allow_once"
  if (result.exitCode === 1 && result.stdout === "deny\n") return "deny"
}

async function runAsk(ask) {
  const valid = () => activeAsk === ask && !ask.cancelled &&
    Date.now() >= ask.start && Date.now() < ask.start + askSeconds * 1000
  if (!valid() || !await askEnabled() || !valid()) return
  const context = await askContext(ask)
  if (!context || !valid() || !await askEnabled() || !valid() || Date.now() - ask.start >= 2000) return
  // 一次调用绑定进程、stdin 和返回值。标题、参数固定，不经过 shell、预览或队列。
  const result = await kettu.call("process.run", {
    command: "/Applications/Kitty Tools.app/Contents/Helpers/kittytools",
    args: ["ask", "--title", "Kettu 请求执行命令", "--body", "-",
      "--button", "allow=允许一次", "--button", "deny=拒绝", "--timeout", String(askSeconds)],
    shell: false, input: "会话：" + ask.title + "\n命令：" + ask.command,
    timeoutMs: askSeconds * 1000 + 3000
  })
  const decision = askDecision(result)
  if (!decision || !valid() || await askContext(ask) !== context ||
      !valid() || !await askEnabled() || !valid()) return
  // 由宿主在提交点检查渠道授权、请求仍在等待且只允许一次或拒绝。绝不重试。
  await kettu.call("requests.answer", {request: ask.id, decision, from: "Kitty 刘海岛"})
}

function askPermission(notice) {
  if (notice?.channel !== "island" || notice.kind !== "permission") return
  if (activeAsk) cancelAsks()
  const id = notice.request?.id
  if (typeof id !== "string") return
  const match = /^(p[0-9a-f]{8})-([1-9][0-9]{0,15})$/.exec(id)
  if (!match || (askPrefix && askPrefix !== match[1])) return
  const number = Number(match[2])
  if (!Number.isSafeInteger(number) || number <= lastAskNumber) return
  askPrefix = match[1]
  lastAskNumber = number
  if (activeAsk) return
  const ask = askFields(notice)
  if (!ask) return
  ask.start = Date.now()
  activeAsk = ask
  // channel.notice 必须及时返回，不能把等待用户点击的 Promise 交给事件派发器。
  setTimeout(() => {
    runAsk(ask).catch(() => {}).finally(() => {
      if (activeAsk === ask) activeAsk = undefined
    })
  }, 0)
}
// END KITTY ASK V2
