/** 会话状态：与后端 MySQL 的 conversations/messages 同步 */
import { computed, reactive } from 'vue'
import { api, askStream } from '../api'

const state = reactive({
  conversations: [],     // [{id, title, updated_at}]
  currentId: null,
  messages: [],          // [{role, text, meta:{time, sources, elapsed}}]
  busy: false,
  user: null,
  settings: { topK: 5, temp: 0.2, rag: true, vendor: 'all' },
})

const currentConv = computed(() => state.conversations.find((c) => c.id === state.currentId))

async function loadConversations() {
  const d = await api.listConversations()
  state.conversations = d.conversations || []
  if (state.currentId && !state.conversations.some((c) => c.id === state.currentId)) {
    state.currentId = null
    state.messages = []
  }
}

async function openConversation(id) {
  const d = await api.getConversation(id)
  state.currentId = id
  state.messages = (d.messages || []).map((m) => ({
    role: m.role === 'user' ? 'user' : 'ai',
    text: m.text || '',
    meta: {
      sources: m.sources || [],
      elapsed: m.elapsed_ms ? (m.elapsed_ms / 1000).toFixed(1) + 's' : '',
      time: '',
    },
  }))
}

function newConversation() {
  state.currentId = null
  state.messages = []
}

async function deleteConversation(id) {
  await api.deleteConversation(id)
  state.conversations = state.conversations.filter((c) => c.id !== id)
  if (state.currentId === id) newConversation()
}

/** 发送问题：先插入用户消息，再插入空的助手消息，边流式边填充 */
async function send(text, { onDelta } = {}) {
  const question = (text || '').trim()
  if (!question || state.busy) return
  state.busy = true

  // 首次提问时创建会话
  if (!state.currentId) {
    const c = await api.createConversation(question.slice(0, 20))
    state.conversations.unshift({ id: c.id, title: c.title, updated_at: '' })
    state.currentId = c.id
  }
  const history = state.messages.slice(-6).map((m) => ({
    role: m.role === 'ai' ? 'ai' : 'user',
    text: m.text,
  }))

  state.messages.push({ role: 'user', text: question })
  const reply = {
    role: 'ai',
    text: '',
    meta: {
      time: new Date().toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' }),
      sources: [],
      elapsed: '',
    },
  }
  state.messages.push(reply)
  const live = state.messages[state.messages.length - 1]

  const started = performance.now()
  try {
    await askStream(
      {
        question,
        conversation_id: state.currentId,
        history,
        use_rag: state.settings.rag,
        vendor: state.settings.vendor,
        top_k: state.settings.topK,
        temperature: state.settings.temp,
      },
      (ev) => {
        if (ev.type === 'delta') {
          live.text += ev.text
          onDelta?.()
        } else if (ev.type === 'sources') {
          live.meta.sources = ev.sources
        } else if (ev.type === 'done') {
          live.meta.elapsed = ((performance.now() - started) / 1000).toFixed(1) + 's'
        }
      },
    )
  } catch (err) {
    live.text += `\n\n[请求失败] ${err.message}`
  } finally {
    state.busy = false
    const c = state.conversations.find((x) => x.id === state.currentId)
    if (c && c.title === '新对话') c.title = question.slice(0, 20)
  }
  return live
}

export function useChat() {
  return {
    state, currentConv,
    loadConversations, openConversation, newConversation, deleteConversation, send,
  }
}
