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
const urlRe = /(?:https?|file):\/\/\S+/gi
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

async function completionDuration(title, at) {
  // 渠道没有会话 ID。只比较未经裁切、脱敏的完整名称，列表可能截断时放弃匹配。
  if (!title || title.length >= 200 || !title.trim()) return
  try {
    if (await kettu.call("settings.get", "completionDuration") === false) return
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
        !Number.isSafeInteger(last.endedAt) || last.endedAt > at || at - last.endedAt > 15000 ||
        !Number.isSafeInteger(last.durationMs) || last.durationMs <= 0 || last.durationMs > 7 * 86400000) return
    return last.durationMs
  } catch {
    // 摘要权限不可用或旧版接口失败时，照常转发完成通知。
  }
}

function enqueue(kind, title, text) {
  return serialize(async () => {
    const show = await kettu.call("settings.get", "preview") !== false
    const sound = await kettu.call("settings.get", "sound") !== false
    const id = await kettu.call("random.bytes", 16)
    const entry = {id, at: Date.now(), kind, sound}
    if (show && kind !== "test") {
      if (kind === "planLimits") {
        entry.title = quotaTitle(title, 42)
        entry.body = quotaBody(text, 72)
      } else {
        entry.title = preview(title, 42)
        if (kind === "turnEnded" || kind === "routines") entry.body = preview(text, 56)
        if (kind === "turnEnded" && entry.title) {
          const duration = await completionDuration(title, entry.at)
          if (duration) entry.durationMs = duration
        }
      }
    }
    await update(entry, !show)
  })
}

async function silent(kind, session, body) {
  const id = await kettu.call("random.bytes", 16)
  await update({id, at: Date.now(), kind, sound: false, title: preview(session.title, 42), body})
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

async function activity(s) {
  if (!mainSession(s)) return
  const {id, turnStartedAt: start, plan} = s
  let turn = turns.get(id)
  if (turn && start != null && start < turn.start) return
  if (await kettu.call("settings.get", "preview") === false) {
    waitingAgents.delete(id)
    return forget(id)
  }
  // Kettu may clear turnStartedAt while the subagents are still running.
  await backgroundActivity(s)
  if (s.state === "awaiting_permission" && turn && start === turn.start) return cancelWait(turn)
  if (s.state !== "running" || !Number.isSafeInteger(start) || start <= 0) return forget(id)
  if (turn?.start !== start) {
    forget(id)
    if (turns.size >= 64) forget(turns.keys().next().value)
    turn = {start}
    turns.set(id, turn)
  }
  if (s.doing === "waiting_model" && await kettu.call("settings.get", "modelWait") !== false) {
    watchModel(id, turn)
  } else cancelWait(turn)

  if (!plan || !Number.isSafeInteger(plan.done) || !Number.isSafeInteger(plan.total) ||
      plan.total <= 0 || plan.done < 0 || plan.done > plan.total) return
  const progress = `${plan.done}/${plan.total}`
  if (turn.progress === progress || (turn.sentAt !== undefined && Date.now() - turn.sentAt < 10000) ||
      await kettu.call("settings.get", "planProgress") === false) return
  const step = preview(plan.step, 32)
  await silent("progress", s, [`已完成 ${progress} 步`, step].filter(Boolean).join(" · "))
  turn.progress = progress
  turn.sentAt = Date.now()
}

kettu.on("session.activityChanged", ({session}) => serialize(() => activity(session)).catch(() => {}))

kettu.on("settings.changed", ({key, value}) => {
  if (value !== false) return
  return serialize(async () => {
    if (key === "preview" || key === "backgroundAgents") waitingAgents.clear()
    for (const [id, turn] of turns) {
      if (key === "preview") forget(id)
      if (key === "modelWait") cancelWait(turn)
    }
    if (key === "preview") await update(null, true)
  })
})

kettu.on("channel.notice", notice => {
  if (notice.channel === "island" && kinds.includes(notice.kind)) {
    return enqueue(notice.kind, notice.title, notice.text)
  }
})

kettu.on("action.run", async ({action, locale}) => {
  if (action !== "test") return
  await enqueue("test")
  return {notice: /^zh/i.test(locale) ? "已提交测试，请查看屏幕顶部" : "Test queued. Check the top of your screen."}
})
