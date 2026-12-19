<script setup>
import { nextTick, ref, watch } from 'vue'

const props = defineProps({
  modelValue: { type: String, default: '' },
  vendor: { type: String, default: 'all' },
  busy: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue', 'update:vendor', 'send'])

const el = ref(null)

// 输入框随内容长高
watch(
  () => props.modelValue,
  async () => {
    await nextTick()
    if (!el.value) return
    el.value.style.height = 'auto'
    el.value.style.height = Math.min(el.value.scrollHeight, 150) + 'px'
  },
)

function onKeydown(e) {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    emit('send')
  }
}
</script>

<template>
  <div class="composer-wrap">
    <form class="composer" @submit.prevent="emit('send')">
      <textarea
        ref="el"
        rows="1"
        :value="modelValue"
        placeholder="输入问题，Enter 发送，Shift+Enter 换行"
        @input="emit('update:modelValue', $event.target.value)"
        @keydown="onKeydown"
      ></textarea>
      <div class="composer-bar">
        <select class="select" :value="vendor" @change="emit('update:vendor', $event.target.value)">
          <option value="all">全部厂商</option>
          <option value="cisco">Cisco</option>
          <option value="huawei">华为</option>
          <option value="h3c">H3C</option>
          <option value="general">通用</option>
        </select>
        <span class="spacer"></span>
        <button type="submit" class="send" :disabled="busy" title="发送">↑</button>
      </div>
    </form>
    <div class="hint">答案由检索片段生成，点击角标可查看来源原文</div>
  </div>
</template>
