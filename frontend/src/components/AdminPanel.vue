<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'

const props = defineProps({
  open: { type: Boolean, default: false },
  user: { type: Object, default: null },
})
const emit = defineEmits(['close'])

const tab = ref('docs')
const docs = ref([])
const users = ref([])
const loading = ref(false)
const msg = ref('')
const err = ref('')

const vendor = ref('general')
const docType = ref('手册')
const file = ref(null)
const fileInput = ref(null)
const uploading = ref(false)

let timer = null

async function loadDocs() {
  try {
    const d = await api.listDocuments()
    docs.value = d.documents || []
    applyDefaultCollapse()
  } catch (e) { err.value = e.message }
}

async function loadUsers() {
  try {
    const d = await api.listUsers()
    users.value = d.users || []
  } catch (e) { err.value = e.message }
}

async function refresh() {
  loading.value = true
  await Promise.all([loadDocs(), props.user?.role === 'admin' ? loadUsers() : Promise.resolve()])
  loading.value = false
}

function anyProcessing() {
  return docs.value.some((d) => ['pending', 'parsing', 'embedding'].includes(d.status))
}

function startPolling() {
  stopPolling()
  timer = setInterval(async () => {
    if (!props.open || tab.value !== 'docs') return
    if (anyProcessing()) await loadDocs()
  }, 2000)
}
function stopPolling() {
  if (timer) { clearInterval(timer); timer = null }
}

watch(() => props.open, (v) => {
  if (v) { refresh(); startPolling() } else { stopPolling() }
})
onMounted(() => { if (props.open) { refresh(); startPolling() } })

function onFile(e) {
  file.value = e.target.files?.[0] || null
  msg.value = ''
  err.value = ''
}

async function upload() {
  if (!file.value) return
  uploading.value = true
  err.value = ''
  msg.value = ''
  try {
    const r = await api.uploadDocument(file.value, vendor.value, docType.value)
    msg.value = `已提交：${r.file}（任务 #${r.job_id}），后台入库中…`
    file.value = null
    if (fileInput.value) fileInput.value.value = ''
    await loadDocs()
  } catch (e) { err.value = e.message }
  uploading.value = false
}

async function removeDoc(d) {
  if (!confirm(`确定删除「${d.file}」？会同时清理它的全部片段。`)) return
  try {
    await api.deleteDocument(d.source)
    await loadDocs()
  } catch (e) { err.value = e.message }
}

async function reingest(d) {
  if (!confirm(`重新解析并入库「${d.file}」？`)) return
  try {
    await api.reingestDocument(d.source)
    msg.value = `已重新入库：${d.file}`
    await loadDocs()
  } catch (e) { err.value = e.message }
}

const newUser = ref({ username: '', password: '', role: 'user' })
async function addUser() {
  err.value = ''; msg.value = ''
  if (!newUser.value.username.trim()) { err.value = '请填写用户名'; return }
  if (newUser.value.password.length < 6) { err.value = '初始密码至少 6 位'; return }
  try {
    await api.createUser(newUser.value.username, newUser.value.password, newUser.value.role)
    msg.value = `已创建用户：${newUser.value.username}`
    newUser.value = { username: '', password: '', role: 'user' }
    await loadUsers()
  } catch (e) { err.value = e.message }
}
async function toggleDisable(u) {
  try {
    await api.updateUser(u.id, { disabled: !u.disabled })
    await loadUsers()
  } catch (e) { err.value = e.message }
}
async function toggleRole(u) {
  try {
    await api.updateUser(u.id, { role: u.role === 'admin' ? 'user' : 'admin' })
    await loadUsers()
  } catch (e) { err.value = e.message }
}
async function resetPwd(u) {
  const pwd = prompt(`为 ${u.username} 设置新密码（至少 6 位）：`)
  if (!pwd) return
  try {
    await api.updateUser(u.id, { password: pwd })
    msg.value = `已重置 ${u.username} 的密码`
  } catch (e) { err.value = e.message }
}

const statusText = { pending: '排队中', parsing: '解析中', embedding: '编码中', done: '已入库', failed: '失败' }
const CATS = [
  { key: '07-用户上传', label: '用户上传' },
  { key: '08-课程实验', label: '课程实验' },
  { key: '01-Cisco-官方文档', label: 'Cisco 官方文档' },
  { key: '02-Huawei-配置指南', label: '华为配置指南' },
  { key: '03-H3C-配置指导', label: 'H3C 配置指导' },
  { key: '04-教材与笔记', label: '教材与笔记' },
  { key: '05-标准-RFC', label: '标准 RFC' },
  { key: '06-工具与其它', label: '工具与其它' },
]
const collapsed = ref({})

function categoryOf(d) {
  const path = String(d.source || '').replace(/\\/g, '/')
  const m = path.match(/(?:^|\/)(\d{2}-[^/]+)/)
  return m ? m[1] : '其他'
}

const groupedDocs = computed(() => {
  const map = new Map()
  for (const d of docs.value) {
    const k = categoryOf(d)
    if (!map.has(k)) map.set(k, [])
    map.get(k).push(d)
  }
  const labelMap = Object.fromEntries(CATS.map((c) => [c.key, c.label]))
  const order = [...CATS.map((c) => c.key), ...[...map.keys()].filter((k) => !labelMap[k])]
  return order.filter((k) => map.has(k)).map((k) => {
    const items = map.get(k).slice().sort((a, b) => String(a.file || '').localeCompare(String(b.file || ''), 'zh-Hans-CN'))
    return { key: k, label: labelMap[k] || k, items, chunks: items.reduce((sum, d) => sum + (d.chunks || 0), 0) }
  })
})

function applyDefaultCollapse() {
  for (const g of groupedDocs.value) {
    if (!(g.key in collapsed.value)) collapsed.value[g.key] = g.items.length > 15
  }
}
function toggleGroup(k) { collapsed.value[k] = !collapsed.value[k] }
function expandAll() { for (const g of groupedDocs.value) collapsed.value[g.key] = false }
function collapseAll() { for (const g of groupedDocs.value) collapsed.value[g.key] = true }

</script>

<template>
  <div v-if="open" class="mask" @click.self="emit('close')">
    <div class="panel">
      <div class="panel-head">
        <h2>管理后台</h2>
        <div class="tabs">
          <button :class="{ active: tab === 'docs' }" @click="tab = 'docs'">资料管理</button>
          <button :class="{ active: tab === 'users' }" @click="tab = 'users'">用户管理</button>
        </div>
        <span class="spacer"></span>
        <button class="mini" @click="refresh">刷新</button>
        <button class="mini" @click="emit('close')">关闭</button>
      </div>

      <div v-if="msg" class="notice ok">{{ msg }}</div>
      <div v-if="err" class="notice err">{{ err }}</div>

      <!-- 资料管理 -->
      <div v-if="tab === 'docs'" class="panel-body">
        <div class="upload-row">
          <input ref="fileInput" type="file" accept=".pdf,.html,.htm,.md,.markdown,.txt" @change="onFile" />
          <select v-model="vendor">
            <option value="general">通用</option>
            <option value="cisco">Cisco</option>
            <option value="huawei">华为</option>
            <option value="h3c">H3C</option>
          </select>
          <select v-model="docType">
            <option value="手册">手册</option>
            <option value="教材">教材</option>
            <option value="标准">标准</option>
            <option value="指南">指南</option>
            <option value="笔记">笔记</option>
            <option value="实验">实验</option>
          </select>
          <button class="primary" :disabled="!file || uploading" @click="upload">
            {{ uploading ? '上传中…' : '上传并入库' }}
          </button>
        </div>
        <div class="hint-row">
          <p class="hint">支持 PDF / HTML / Markdown / TXT，单文件 ≤ 50 MB。上传后由后台 worker 进程解析、分块、编码并入库。</p>
          <button class="mini" @click="expandAll">展开全部</button>
          <button class="mini" @click="collapseAll">收起全部</button>
        </div>

        <div v-for="g in groupedDocs" :key="g.key" class="doc-group">
          <button class="group-head" @click="toggleGroup(g.key)">
            <span class="caret">{{ collapsed[g.key] ? '▶' : '▼' }}</span>
            <span>{{ g.label }}</span>
            <span class="g-count">{{ g.items.length }} 个文件 · {{ g.chunks }} 个片段</span>
          </button>
          <div v-show="!collapsed[g.key]" class="table">
            <div class="tr th">
              <div class="c-file">文件</div>
              <div class="c-vendor">厂商</div>
              <div class="c-type">类型</div>
              <div class="c-num">片段</div>
              <div class="c-status">状态</div>
              <div class="c-act">操作</div>
            </div>
            <div v-for="d in g.items" :key="d.id" class="tr">
              <div class="c-file" :title="d.source">{{ d.file }}</div>
              <div class="c-vendor">{{ d.vendor }}</div>
              <div class="c-type">{{ d.doc_type }}</div>
              <div class="c-num">{{ d.chunks }}</div>
              <div class="c-status">
                <span class="badge" :class="d.status">{{ statusText[d.status] || d.status }}</span>
                <span v-if="d.error" class="err-tip" :title="d.error">!</span>
              </div>
              <div class="c-act">
                <button class="link" @click="reingest(d)">重建</button>
                <button class="link danger" @click="removeDoc(d)">删除</button>
              </div>
            </div>
          </div>
        </div>
        <div v-if="!docs.length && !loading" class="empty">暂无资料</div>
      </div>

      <!-- 用户管理 -->
      <div v-else class="panel-body">
        <div class="upload-row">
          <input v-model="newUser.username" placeholder="用户名" />
          <input v-model="newUser.password" type="password" placeholder="初始密码（≥6位）" />
          <select v-model="newUser.role">
            <option value="user">普通用户</option>
            <option value="admin">管理员</option>
          </select>
          <button class="primary" @click="addUser">创建用户</button>
        </div>
        <div class="table">
          <div class="tr th">
            <div class="c-id">ID</div>
            <div class="c-file">用户名</div>
            <div class="c-vendor">角色</div>
            <div class="c-status">状态</div>
            <div class="c-act">操作</div>
          </div>
          <div v-for="u in users" :key="u.id" class="tr">
            <div class="c-id">{{ u.id }}</div>
            <div class="c-file">{{ u.username }}<span v-if="user && u.id === user.id" class="me">（我）</span></div>
            <div class="c-vendor">{{ u.role === 'admin' ? '管理员' : '普通用户' }}</div>
            <div class="c-status">
              <span class="badge" :class="u.disabled ? 'failed' : 'done'">{{ u.disabled ? '已禁用' : '正常' }}</span>
            </div>
            <div class="c-act">
              <button class="link" @click="toggleRole(u)">{{ u.role === 'admin' ? '设为用户' : '设为管理员' }}</button>
              <button class="link" @click="resetPwd(u)">重置密码</button>
              <button class="link danger" @click="toggleDisable(u)">{{ u.disabled ? '启用' : '禁用' }}</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.mask{position:fixed;inset:0;background:rgba(0,0,0,.45);z-index:50;display:grid;place-items:center}
.panel{width:min(980px,94vw);height:min(700px,88vh);background:var(--card);border:1px solid var(--line-strong);
  border-radius:8px;display:flex;flex-direction:column;overflow:hidden}
.panel-head{display:flex;align-items:center;gap:12px;padding:12px 16px;border-bottom:1px solid var(--line)}
.panel-head h2{font-size:15px;font-weight:600}
.tabs{display:flex;gap:4px}
.tabs button{padding:5px 12px;border-radius:5px;font-size:12.5px;color:var(--txt-2)}
.tabs button.active{background:var(--bg-2);color:var(--txt);font-weight:600}
.spacer{flex:1}
.mini{padding:4px 10px;border:1px solid var(--line);border-radius:5px;font-size:12px;color:var(--txt-2)}
.mini:hover{border-color:var(--accent);color:var(--txt)}
.notice{margin:10px 16px 0;padding:7px 10px;border-radius:5px;font-size:12px}
.notice.ok{background:rgba(0,135,95,.1);color:var(--accent)}
.notice.err{background:rgba(200,40,40,.12);color:var(--err)}
.panel-body{flex:1;overflow-y:auto;padding:14px 16px}
.upload-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.upload-row input[type=file]{flex:1;min-width:220px;font-size:12px}
.upload-row input:not([type=file]),.upload-row select{padding:6px 8px;border:1px solid var(--line-strong);
  border-radius:5px;background:var(--bg);color:var(--txt);font-size:12px}
.primary{padding:6px 14px;background:var(--accent);color:#fff;border-radius:5px;font-size:12px}
.primary:disabled{opacity:.45;cursor:not-allowed}
.hint{margin:8px 0 14px;font-size:11.5px;color:var(--txt-3)}
.table{border:1px solid var(--line);border-radius:6px;overflow:hidden}
.tr{display:flex;align-items:center;padding:7px 10px;border-bottom:1px solid var(--line);font-size:12px;gap:8px}
.tr:last-child{border-bottom:0}
.th{background:var(--bg-2);color:var(--txt-3);font-size:11px}
.tr:not(.th):hover{background:var(--card-2)}
.c-file{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.c-vendor,.c-type{width:70px;flex:0 0 70px;color:var(--txt-2)}
.c-id{width:36px;flex:0 0 36px;color:var(--txt-3)}
.c-num{width:56px;flex:0 0 56px;text-align:right;color:var(--txt-2)}
.c-status{width:92px;flex:0 0 92px}
.c-act{width:130px;flex:0 0 130px;display:flex;gap:8px;justify-content:flex-end}
.badge{font-size:10.5px;padding:1px 6px;border-radius:3px;background:var(--bg-2);color:var(--txt-2)}
.badge.done{color:var(--accent)}
.badge.failed{color:var(--err)}
.badge.pending,.badge.parsing,.badge.embedding{color:var(--txt-2)}
.err-tip{margin-left:4px;color:var(--err);font-weight:700;cursor:help}
.link{font-size:11.5px;color:var(--txt-2);text-decoration:underline}
.link:hover{color:var(--accent)}
.link.danger:hover{color:var(--err)}
.empty{padding:24px;text-align:center;color:var(--txt-3);font-size:12px}
.me{color:var(--txt-3);font-size:11px;margin-left:4px}
.hint-row{display:flex;align-items:center;gap:8px;margin:8px 0 12px}
.hint-row .hint{margin:0;flex:1}
.doc-group{margin-bottom:10px}
.group-head{display:flex;align-items:center;gap:8px;width:100%;padding:7px 10px;background:var(--bg-2);
  border:1px solid var(--line);border-radius:6px;font-size:12.5px;font-weight:600;color:var(--txt);text-align:left}
.group-head:hover{border-color:var(--accent)}
.caret{width:12px;font-size:10px;color:var(--txt-3)}
.g-count{margin-left:auto;font-weight:400;font-size:11.5px;color:var(--txt-3)}
.doc-group .table{border-top:0;border-top-left-radius:0;border-top-right-radius:0}

</style>
