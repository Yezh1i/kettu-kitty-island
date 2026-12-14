// 同一轮连续请求确认时，轮询可能看不到两次等待之间的短暂恢复。
let pending = Promise.resolve()
function record(session, waiting) {
  if (!session || !session.id || session.archived) return
  // 两个会话可同时触发。将读取和更新串行化，避免覆盖另一个会话的记录。
  const at = waiting ? Date.now() : null
  const job = pending.then(() => update(session.id, at))
  pending = job.catch(() => {})
  return job
}

async function update(id, at) {
  const previous = await kettu.call("storage.get", "waiting")
  const rows = Array.isArray(previous) ? previous : []
  const next = rows.filter(row => row.id !== id)
  if (at !== null) next.push({ id, at })
  if (at !== null || rows.length !== next.length) {
    await kettu.call("storage.set", "waiting", next.slice(-32))
  }
}

kettu.on("session.needsUser", ({ session, reason }) => {
  if (reason === "permission") return record(session, true)
})
kettu.on("session.turnEnded", ({ session }) => record(session, false))
