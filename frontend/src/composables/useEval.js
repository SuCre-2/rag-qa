/** 评测全局状态：模块级单例，切换页面/卸载评测组件时测试继续运行 */
import { reactive } from 'vue'
import { streamSSE } from '../api'

const state = reactive({
  bank: 'all',
  count: 15,
  running: false,
  done: 0,
  total: 0,
  items: [],
  summary: null,
  error: '',
})
let controller = null

async function start() {
  if (state.running) return
  state.running = true
  state.error = ''
  state.items = []
  state.summary = null
  state.done = 0
  state.total = 0
  controller = new AbortController()
  try {
    await streamSSE('/api/eval/run', {
      count: Number(state.count),
      bank: state.bank,
      sampling: state.bank === 'all' ? 'random' : 'stratified',
    }, (ev) => {
      if (ev.type === 'start') {
        state.total = ev.total
      } else if (ev.type === 'item') {
        state.items.push({ ...ev.data, index: ev.index })
        state.items.sort((a, b) => a.index - b.index)
        state.done = state.items.length
      } else if (ev.type === 'summary') {
        state.summary = ev
      } else if (ev.type === 'error') {
        state.error = ev.message || '评测失败'
      }
    }, controller.signal)
  } catch (e) {
    if (e.name !== 'AbortError') state.error = e.message || '评测失败'
  } finally {
    state.running = false
    controller = null
  }
}

function stop() {
  if (controller) controller.abort()
  controller = null
  state.running = false
}

export function useEval() {
  return { state, start, stop }
}
