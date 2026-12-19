<script setup>
import { computed, onMounted, ref } from 'vue'
import { useChat } from './composables/useChat'
import { useEval } from './composables/useEval'
import { api } from './api'
import Message from './components/Message.vue'
import Composer from './components/Composer.vue'
import SourceDrawer from './components/SourceDrawer.vue'
import Login from './components/Login.vue'
import AdminPanel from './components/AdminPanel.vue'
import EvalPanel from './components/EvalPanel.vue'

const { state, loadConversations, openConversation, newConversation, deleteConversation, send } = useChat()
const { state: evalState, stop: stopEval } = useEval()

const booted = ref(false)
const input = ref('')
const showSettings = ref(false)
const showAdmin = ref(false)
const view = ref(window.location.hash === '#eval' ? 'eval' : 'chat')
const sidebarOpen = ref(window.innerWidth > 820)
const theme = ref(localStorage.getItem('netrag.theme') || 'workbuddy')
const drawer = ref({ open: false, sources: [], highlight: 0 })
const threadEl = ref(null)

const examples = [
  { k: '配置', q: '思科交换机怎么配置 VLAN 和 Trunk？', t: 'Cisco IOS XE 配置指南' },
  { k: '排障', q: 'OSPF 邻居建立不起来应该怎么排查？', t: '华为 / H3C 路由配置' },
  { k: '跨厂商', q: '思科和华为配置 Trunk 有什么区别？', t: '命令对照' },
  { k: '安全', q: '端口安全怎么限制 MAC 地址数量？', t: '端口安全配置' },
]

const messages = computed(() => state.messages)
const loggedIn = computed(() => !!state.user)
const isAdmin = computed(() => state.user?.role === 'admin')

function applyTheme(name) {
  theme.value = name
  document.documentElement.dataset.theme = name
  localStorage.setItem('netrag.theme', name)
}

function scrollBottom() {
  requestAnimationFrame(() => {
    if (threadEl.value) threadEl.value.scrollTop = threadEl.value.scrollHeight
  })
}

async function submit(text) {
  const question = text ?? input.value
  if (!question.trim() || state.busy) return
  input.value = ''
  scrollBottom()
  const reply = await send(question, { onDelta: scrollBottom })
  scrollBottom()
  if (reply?.meta?.sources?.length) {
    drawer.value = { open: true, sources: reply.meta.sources, highlight: 0 }
  }
}

function openSources({ sources, index = 0 }) {
  drawer.value = { open: true, sources, highlight: index }
}

async function onLoggedIn(user) {
  state.user = user
  await initData()
}

async function initData() {
  try { await loadConversations() } catch { /* ignore */ }
}

async function logout() {
  try { await api.logout() } catch { /* ignore */ }
  stopEval()
  state.user = null
  state.messages = []
  state.conversations = []
  state.currentId = null
  goView('chat')
}

function isMobile() { return window.innerWidth <= 820 }

function goView(v) {
  view.value = v
  try { history.replaceState(null, '', v === 'eval' ? '#eval' : '#') } catch { /* ignore */ }
}

function pickConversation(id) {
  openConversation(id)
  goView('chat')
  if (isMobile()) sidebarOpen.value = false
}

function startNewChat() {
  newConversation()
  goView('chat')
  if (isMobile()) sidebarOpen.value = false
}

function dropConversation(e, id) {
  e.stopPropagation()
  if (confirm('删除这个会话？')) deleteConversation(id)
}

onMounted(async () => {
  applyTheme(theme.value)
  try {
    const d = await api.me()
    state.user = d.user
    if (view.value === 'eval' && state.user?.role !== 'admin') view.value = 'chat'
    await initData()
  } catch {
    state.user = null   // 未登录 → 显示登录页
    view.value = 'chat'
  }
  booted.value = true
})
</script>

<template>
  <div v-if="!booted" class="boot">加载中…</div>
  <Login v-else-if="!loggedIn" @done="onLoggedIn" />

  <div v-else class="app">
    <!-- 侧栏 -->
    <aside :class="{ collapsed: !sidebarOpen }">
      <div class="brand">
        <div class="logo">N</div>
        <div>
          <h1>网络知识问答</h1>
          <p>RAG · 三厂商语料</p>
        </div>
      </div>
      <button class="new-chat" @click="startNewChat">＋ 新建对话</button>
      <div class="section-label">最近会话</div>
      <div class="sessions">
        <div
          v-for="c in state.conversations"
          :key="c.id"
          class="session"
          :class="{ active: c.id === state.currentId }"
          @click="pickConversation(c.id)"
        >
          <span class="st">{{ c.title }}</span>
          <button class="del" title="删除会话" @click="dropConversation($event, c.id)">×</button>
        </div>
        <div v-if="!state.conversations.length" class="no-conv">还没有会话</div>
      </div>
    </aside>

    <!-- 主区 -->
    <main>
      <div class="topbar">
        <button class="icon-btn" :title="sidebarOpen ? '收起侧栏' : '展开侧栏'" @click="sidebarOpen = !sidebarOpen">☰</button>
        <span class="spacer"></span>

        <button v-if="isAdmin && view !== 'eval'" class="top-btn" @click="goView('eval')">
          题库评测<span v-if="evalState.running" class="run-dot" title="评测运行中"></span>
        </button>
        <button v-if="view !== 'chat'" class="top-btn" @click="goView('chat')">← 返回对话</button>
        <button v-if="isAdmin" class="top-btn" @click="showAdmin = true">管理后台</button>
        <span class="user-chip" :title="state.user.username">
          {{ state.user.username }}<em>{{ isAdmin ? '管理员' : '用户' }}</em>
        </span>
        <button class="top-btn" @click="logout">退出</button>

        <button class="icon-btn" @click.stop="showSettings = !showSettings">⚙</button>

        <!-- 设置 -->
        <div v-if="showSettings" class="pop" @click.stop>
          <h4>主题</h4>
          <div class="themes">
            <button class="theme-dot" :class="{ active: theme === 'workbuddy' }" @click="applyTheme('workbuddy')">
              <i style="background:#f5f8f5"></i><span>浅色</span>
            </button>
            <button class="theme-dot" :class="{ active: theme === 'graphite' }" @click="applyTheme('graphite')">
              <i style="background:#1e1e1e"></i><span>石墨</span>
            </button>
            <button class="theme-dot" :class="{ active: theme === 'mocha' }" @click="applyTheme('mocha')">
              <i style="background:#24243a"></i><span>Mocha</span>
            </button>
          </div>

          <h4 style="margin-top: 14px">对照实验</h4>
          <label class="switch">
            <span>关闭检索、不联网（对照组）<small>仅用模型自身知识，不调用联网搜索；仅用于 A/B 对比</small></span>
            <input type="checkbox" :checked="!state.settings.rag" @change="state.settings.rag = !$event.target.checked" />
          </label>

        </div>
      </div>

      <template v-if="view === 'chat'">
      <div class="thread" ref="threadEl">
        <div class="wrap">
          <div v-if="!messages.length" class="hero">
            <div class="eyebrow">网络知识问答 · 知识库已就绪</div>
            <h2>把网络问题问清楚</h2>
            <p>每条结论都标注来源文件与页码，可以逐条核对。</p>
            <div class="cards">
              <div v-for="e in examples" :key="e.q" class="card" @click="submit(e.q)">
                <div class="k">{{ e.k }}</div>
                <div class="q">{{ e.q }}</div>
                <div class="t">{{ e.t }}</div>
              </div>
            </div>
          </div>

          <Message v-for="(m, i) in messages" :key="i" :msg="m" @open-sources="openSources" />
        </div>
      </div>

      <Composer
        v-model="input"
        :vendor="state.settings.vendor"
        :busy="state.busy"
        @update:vendor="state.settings.vendor = $event"
        @send="submit()"
      />
      </template>
      <EvalPanel v-else-if="view === 'eval' && isAdmin" />
    </main>

    <SourceDrawer
      :open="drawer.open"
      :sources="drawer.sources"
      :highlight="drawer.highlight"
      @close="drawer.open = false"
    />

    <AdminPanel :open="showAdmin" :user="state.user" @close="showAdmin = false" />
  </div>
</template>

<style scoped>
.boot{height:100%;display:grid;place-items:center;color:var(--txt-3);font-size:13px}
.session{display:flex;align-items:center;gap:4px}
.session .st{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.session .del{display:none;color:var(--txt-3);font-size:15px;line-height:1;padding:0 4px}
.session:hover .del{display:inline}
.session .del:hover{color:var(--err)}
.no-conv{font-size:11.5px;color:var(--txt-3);padding:6px 9px}
.top-btn{font-size:12px;color:var(--txt-2);padding:4px 8px;border-radius:5px;border:1px solid var(--line)}
.top-btn:hover{color:var(--txt);border-color:var(--accent)}
.top-btn{display:inline-flex;align-items:center;gap:5px}
.run-dot{width:6px;height:6px;border-radius:50%;background:var(--accent);animation:pulse 1.2s infinite}
@keyframes pulse{0%,100%{opacity:.35}50%{opacity:1}}
.user-chip{font-size:12px;color:var(--txt-2);display:inline-flex;align-items:center;gap:5px}
.user-chip em{font-style:normal;font-size:10px;color:var(--txt-3);border:1px solid var(--line);border-radius:3px;padding:0 4px}
</style>
