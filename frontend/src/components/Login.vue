<script setup>
import { ref } from 'vue'
import { api } from '../api'

const emit = defineEmits(['done'])
const username = ref('')
const password = ref('')
const error = ref('')
const loading = ref(false)

async function submit() {
  if (!username.value.trim() || !password.value) return
  loading.value = true
  error.value = ''
  try {
    const d = await api.login(username.value.trim(), password.value)
    emit('done', d.user)
  } catch (e) {
    error.value = e.message || '登录失败'
  } finally {
    loading.value = false
  }
}
</script>

<template>
  <div class="login-page">
    <div class="login-card">
      <div class="login-brand">
        <div class="logo">N</div>
        <div>
          <h1>网络知识问答</h1>
          <p>RAG · 三厂商语料</p>
        </div>
      </div>
      <h2>登录</h2>
      <form @submit.prevent="submit">
        <label>用户名</label>
        <input v-model="username" autocomplete="username" placeholder="输入用户名" autofocus />
        <label>密码</label>
        <input v-model="password" type="password" autocomplete="current-password" placeholder="输入密码" />
        <div v-if="error" class="login-error">{{ error }}</div>
        <button type="submit" class="login-btn" :disabled="loading || !username || !password">
          {{ loading ? '登录中…' : '登录' }}
        </button>
      </form>
      <p class="login-tip">首次使用请用管理员账号登录（初始 admin / Admin@2026，登录后请修改密码）</p>
    </div>
  </div>
</template>

<style scoped>
.login-page{height:100%;display:grid;place-items:center;background:var(--bg);padding:20px}
.login-card{width:360px;max-width:100%;background:var(--card);border:1px solid var(--line);
  border-radius:8px;padding:28px 26px}
.login-brand{display:flex;align-items:center;gap:10px;margin-bottom:22px}
.login-brand .logo{width:30px;height:30px;border-radius:6px;background:var(--accent);color:#fff;
  display:grid;place-items:center;font-weight:600}
.login-brand h1{font-size:14px;font-weight:600}
.login-brand p{font-size:11px;color:var(--txt-3)}
.login-card h2{font-size:16px;font-weight:600;margin-bottom:14px}
.login-card label{display:block;font-size:12px;color:var(--txt-2);margin:10px 0 4px}
.login-card input{width:100%;padding:8px 10px;border:1px solid var(--line-strong);border-radius:5px;
  background:var(--bg);color:var(--txt);font:13px inherit;outline:none}
.login-card input:focus{border-color:var(--accent)}
.login-error{margin-top:10px;font-size:12px;color:var(--err)}
.login-btn{width:100%;margin-top:16px;padding:9px;border-radius:5px;background:var(--accent);
  color:#fff;font-size:13px}
.login-btn:disabled{opacity:.45;cursor:not-allowed}
.login-tip{margin-top:14px;font-size:11px;color:var(--txt-3);line-height:1.6}
</style>
