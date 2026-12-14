// Kettu 插件沙箱内运行。只接收用户在通知渠道里勾选的内容。
const kinds = ["permission", "turnEnded", "error", "routines", "planLimits"]
const lifetime = 90000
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

async function update(entry) {
  const current = await kettu.call("storage.get", storageKey)
  const rows = Array.isArray(current) ? current : []
  const now = Date.now()
  const fresh = rows.filter(r => r && r.at <= now && r.at > now - lifetime)
  if (entry) fresh.push(entry)
  if (entry || rows.length !== fresh.length) {
    await kettu.call("storage.set", storageKey, fresh.slice(-32))
  }
  if (cleanup !== undefined) clearTimeout(cleanup)
  if (fresh.length) {
    const delay = Math.max(100, Math.min(...fresh.map(r => r.at)) + lifetime - now + 100)
    cleanup = setTimeout(() => serialize(() => update(null)).catch(() => {}), delay)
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
      }
    }
    await update(entry)
  })
}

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
