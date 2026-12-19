<script setup>
import { computed } from 'vue'
import { renderMarkdown } from '../markdown'

const props = defineProps({ msg: { type: Object, required: true } })
const emit = defineEmits(['open-sources'])

const isUser = computed(() => props.msg.role === 'user')
const html = computed(() => renderMarkdown(props.msg.text || ''))
const meta = computed(() => props.msg.meta || {})

// 点击正文里的 [n] 角标 → 打开来源并高亮
function onClick(e) {
  const cite = e.target.closest('.cite')
  if (cite) emit('open-sources', { sources: meta.value.sources || [], index: Number(cite.dataset.n) })
  const copy = e.target.closest('[data-copy]')
  if (copy) {
    const code = copy.parentElement.querySelector('code').innerText
    navigator.clipboard.writeText(code).then(() => {
      copy.textContent = '已复制'
      setTimeout(() => (copy.textContent = '复制'), 1200)
    })
  }
}

function copyAnswer() {
  navigator.clipboard.writeText(props.msg.text || '')
}
</script>

<template>
  <div class="msg">
    <div class="avatar" :class="{ ai: !isUser }">{{ isUser ? '我' : 'N' }}</div>
    <div class="content">
      <div v-if="isUser" class="bubble-user">{{ msg.text }}</div>

      <template v-else>
        <div class="who">网络知识助手<span v-if="meta.time"> · {{ meta.time }}</span></div>
        <div class="answer" v-html="html" @click="onClick"></div>
        <div class="meta-row">
          <span v-if="meta.elapsed" class="mini">{{ meta.elapsed }}</span>
          <button v-if="meta.sources?.length" class="mini" @click="emit('open-sources', { sources: meta.sources })">
            来源 {{ meta.sources.length }}
          </button>
          <button class="mini" @click="copyAnswer">复制</button>
        </div>
      </template>
    </div>
  </div>
</template>
