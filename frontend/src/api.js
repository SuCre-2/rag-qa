/** 后端接口封装（同源 Cookie 认证，无需手动带 token） */

const HTTP_FALLBACK = {
  400: '请求参数有误，请检查后重试',
  401: '登录已失效，请重新登录',
  403: '没有权限执行该操作',
  404: '请求的资源不存在',
  409: '数据冲突，请刷新后重试',
  413: '上传内容过大',
  429: '请求过于频繁，请稍后再试',
  500: '服务器内部错误，请稍后重试',
  502: '服务暂时不可用，请稍后重试',
  503: '服务正在启动或暂不可用，请稍后重试',
  504: '服务器响应超时，请稍后重试',
}

/** 将浏览器/网络的英文错误翻译成用户能看懂的中文 */
export function humanizeError(e, fallback = '操作失败，请稍后重试') {
  if (e?.name === 'AbortError') return e
  const raw = String(e?.message || e || '')
  if (/failed to fetch|networkerror|load failed|fetch failed|err_connection|err_network|econnrefused|econnreset|network request failed/i.test(raw)) {
    return new Error('无法连接到服务器，请确认后端服务已启动后重试')
  }
  if (/timeout|timed out|aborterror/i.test(raw)) {
    return new Error('请求超时，请稍后重试')
  }
  if (/unexpected token|json/i.test(raw)) {
    return new Error('服务器返回的数据格式异常，请稍后重试')
  }
  if (/^HTTP \d{3}$/i.test(raw)) {
    return new Error(fallback)
  }
  return e instanceof Error ? e : new Error(fallback)
}

async function parseHttpError(res, fallback) {
  let data = null
  try { data = await res.json() } catch { /* ignore */ }
  const detail = data && (data.detail || data.message)
  let msg = ''
  if (typeof detail === 'string' && detail.trim()) {
    // 常见 FastAPI/网关英文错误做中文兜底
    msg = /^(Internal Server Error|Not Found|Method Not Allowed|Bad Request|Unauthorized|Forbidden)$/i.test(detail)
      ? HTTP_FALLBACK[res.status] || fallback
      : detail
  } else if (Array.isArray(detail)) {
    msg = '请求参数格式不正确，请检查输入'
  } else {
    msg = HTTP_FALLBACK[res.status] || `${fallback}（HTTP ${res.status}）`
  }
  const err = new Error(msg)
  err.status = res.status
  return err
}

export async function req(path, opts = {}) {
  let res
  try {
    res = await fetch(path, {
      credentials: 'same-origin',
      headers: opts.body && !(opts.body instanceof FormData) ? { 'Content-Type': 'application/json' } : undefined,
      ...opts,
    })
  } catch (e) {
    throw humanizeError(e, '网络请求失败')
  }
  let data = null
  try { data = await res.json() } catch { /* 非 JSON */ }
  if (!res.ok) {
    throw await parseHttpError(res, '请求失败')
  }
  return data
}

export const api = {
  me: () => req('/api/auth/me'),
  login: (username, password) => req('/api/auth/login', {
    method: 'POST', body: JSON.stringify({ username, password }),
  }),
  logout: () => req('/api/auth/logout', { method: 'POST' }),
  changePassword: (old_password, new_password) => req('/api/auth/change-password', {
    method: 'POST', body: JSON.stringify({ old_password, new_password }),
  }),

  stats: () => req('/api/stats'),

  listConversations: () => req('/api/conversations'),
  createConversation: (title = '新对话') => req('/api/conversations', {
    method: 'POST', body: JSON.stringify({ title }),
  }),
  getConversation: (id) => req(`/api/conversations/${id}`),
  deleteConversation: (id) => req(`/api/conversations/${id}`, { method: 'DELETE' }),

  listDocuments: () => req('/api/documents'),
  deleteDocument: (source) => req(`/api/documents?source=${encodeURIComponent(source)}`, { method: 'DELETE' }),
  reingestDocument: (source) => req('/api/documents/reingest', {
    method: 'POST', body: JSON.stringify({ source }),
  }),
  uploadDocument: (file, vendor, doc_type) => {
    const fd = new FormData()
    fd.append('file', file)
    fd.append('vendor', vendor)
    fd.append('doc_type', doc_type)
    return req('/api/documents/upload', { method: 'POST', body: fd })
  },

  listUsers: () => req('/api/admin/users'),
  createUser: (username, password, role) => req('/api/admin/users', {
    method: 'POST', body: JSON.stringify({ username, password, role }),
  }),
  updateUser: (id, patch) => req(`/api/admin/users/${id}`, {
    method: 'PATCH', body: JSON.stringify(patch),
  }),
}

async function readSSE(res, onEvent) {
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const parts = buffer.split('\n\n')
    buffer = parts.pop()
    for (const part of parts) {
      const line = part.trim()
      if (!line.startsWith('data:')) continue
      try {
        onEvent(JSON.parse(line.slice(5)))
      } catch { /* 忽略坏事件 */ }
    }
  }
}

/** 流式问答：逐事件回调 */
export async function askStream(payload, onEvent) {
  try {
    let res
    try {
      res = await fetch('/api/ask', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      })
    } catch (e) {
      throw humanizeError(e, '发送问题失败')
    }
    if (!res.ok) throw await parseHttpError(res, '发送问题失败')
    await readSSE(res, onEvent)
  } catch (e) {
    throw humanizeError(e, '发送问题失败')
  }
}


/** 通用 SSE 请求（评测等流式接口） */
export async function streamSSE(path, payload, onEvent, signal) {
  try {
    let res
    try {
      res = await fetch(path, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload || {}), signal,
      })
    } catch (e) {
      throw humanizeError(e, '请求失败')
    }
    if (!res.ok) throw await parseHttpError(res, '请求失败')
    await readSSE(res, onEvent)
  } catch (e) {
    throw humanizeError(e, '请求失败')
  }
}
