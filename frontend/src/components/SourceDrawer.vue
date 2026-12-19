<script setup>
import { ref, watch } from 'vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  sources: { type: Array, default: () => [] },
  highlight: { type: Number, default: 0 },
})
const emit = defineEmits(['close'])

const expanded = ref(new Set())

function toggle(i) {
  const next = new Set(expanded.value)
  next.has(i) ? next.delete(i) : next.add(i)
  expanded.value = next
}

// 从角标跳进来时，自动展开并滚动到那一条
watch(
  () => [props.highlight, props.sources],
  () => {
    if (!props.highlight) return
    const i = props.highlight - 1
    const next = new Set(expanded.value)
    next.add(i)
    expanded.value = next
    setTimeout(() => document.getElementById('src-' + props.highlight)?.scrollIntoView({ block: 'center', behavior: 'smooth' }), 50)
  },
  { deep: true },
)
</script>

<template>
  <section class="drawer" :class="{ hidden: !open }">
    <div class="drawer-head">
      <h3>参考来源</h3>
      <span v-if="sources.length">{{ sources.length }} 条</span>
      <span class="spacer"></span>
      <button class="icon-btn" title="关闭" @click="emit('close')">✕</button>
    </div>

    <div class="drawer-body">
      <div v-if="!sources.length" class="empty-src">提问后这里会显示命中的原文片段</div>
      <div
        v-for="(s, i) in sources"
        :key="s.id || i"
        class="src-card"
        :class="{ open: expanded.has(i) }"
        :id="'src-' + (i + 1)"
      >
        <div class="src-top" @click="toggle(i)">
          <div class="src-num">{{ i + 1 }}</div>
          <div style="min-width: 0">
            <div class="src-title">{{ s.file }}</div>
            <div class="src-sub">
              <span class="tag">{{ s.vendor || '通用' }}</span>
              <span class="tag">{{ s.doc_type }}</span>
              <span class="tag">第 {{ s.page }} 页</span>
              <span v-if="s.is_command" class="tag cmd">命令块</span>
              <span v-if="s.heading_path" style="flex-basis: 100%">{{ s.heading_path }}</span>
            </div>
          </div>
        </div>
        <div class="src-body"><pre>{{ s.text }}</pre></div>
      </div>
    </div>
  </section>
</template>
