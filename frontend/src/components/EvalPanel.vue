<script setup>
import { computed } from 'vue'
import { useEval } from '../composables/useEval'

const { state, start, stop } = useEval()

const overall = computed(() => state.summary?.overall?.['总体'] || null)
const bankText = { base: '知识问答题库（60 题）', topology: '拓扑场景题库（60 题）' }
const isTopo = computed(() => state.summary?.bank === 'topology')
const goalLabel = computed(() => isTopo.value ? '自动要点全中率' : '完全正确率')
const covLabel = computed(() => isTopo.value ? '约束要点满足率' : '要点覆盖率')

function pct(x) { return Math.round((x || 0) * 100) + '%' }
function signed(x) { return x > 0 ? '+' + x : String(x || 0) }
function sec(ms) { return ((ms || 0) / 1000).toFixed(1) + 's' }
function ringStyle(v, color) {
  const deg = Math.round(Math.max(0, Math.min(1, v || 0)) * 360)
  return { background: `conic-gradient(${color} ${deg}deg, var(--bg-2) 0deg)` }
}
function pp(a, b) {
  const d = ((a || 0) - (b || 0)) * 100
  return (d >= 0 ? '+' : '') + d.toFixed(1) + 'pp'
}
function verdict(it) {
  if (it.win === 1) return { text: '胜', cls: 'w-win' }
  if (it.win === -1) return { text: '负', cls: 'w-lose' }
  return { text: '平', cls: 'w-tie' }
}
function missTitle(it) {
  const parts = []
  if (it.rag_missing) parts.push('RAG 未命中：' + it.rag_missing)
  if (it.direct_missing) parts.push('直答未命中：' + it.direct_missing)
  return parts.join('\n') || '要点全部命中'
}
</script>

<template>
  <div class="eval-page">
    <div class="panel-head">
      <h2>题库评测</h2>
      <span class="sub">同一道题分别用 RAG 与直答（不联网）回答，按要点/约束自动对照打分</span>
      <span class="spacer"></span>
    </div>

    <div class="page-body">
      <div class="controls">
        <label>题库
          <select v-model="state.bank" :disabled="state.running">
            <option value="base">知识问答 · 60 题</option>
            <option value="topology">拓扑场景 · 60 题</option>
          </select>
        </label>
        <label>题目数量
          <select v-model.number="state.count" :disabled="state.running">
            <option :value="15">15 题</option>
            <option :value="45">45 题</option>
            <option :value="60">60 题</option>
          </select>
        </label>
        <button v-if="!state.running" class="primary" @click="start">开始评测</button>
        <button v-else class="ghost" @click="stop">停止</button>
      </div>

      <div v-if="state.running || state.total" class="progress">
        <div class="bar"><div class="fill" :style="{ width: (state.total ? state.done / state.total * 100 : 0) + '%' }"></div></div>
        <span>{{ state.done }} / {{ state.total }}{{ state.running ? ' · 评测中…' : '' }}</span>
      </div>
      <div v-if="state.error" class="notice err">{{ state.error }}</div>

      <!-- 核心对比 -->
      <div v-if="overall" class="result">
        <div class="compare-card">
          <div class="compare-head">
            <span class="legend"><i class="sw rag"></i>RAG 检索增强</span>
            <span class="legend"><i class="sw dir"></i>直答（不联网）</span>
            <span class="win-chip"><b>净胜 {{ signed(overall['净胜']) }} 题</b><em>胜 {{ overall['RAG 胜'] }} · 平 {{ overall['平'] }} · 负 {{ overall['直答 胜'] }}</em></span>
          </div>
          <div class="ring-row">
            <div class="ring-block">
              <div class="ring-title">{{ goalLabel }} <span class="delta">{{ pp(overall['RAG 全中率'], overall['直答 全中率']) }}</span></div>
              <div class="rings-pair">
                <div class="ring-unit">
                  <div class="ring" :style="ringStyle(overall['RAG 全中率'], 'var(--accent)')">
                    <div class="ring-hole"><span class="ring-val rag">{{ pct(overall['RAG 全中率']) }}</span></div>
                  </div>
                  <div class="ring-cap">RAG · {{ overall['RAG 全中'] }}/{{ overall['题数'] }}</div>
                </div>
                <div class="ring-unit">
                  <div class="ring" :style="ringStyle(overall['直答 全中率'], 'var(--txt-3)')">
                    <div class="ring-hole"><span class="ring-val dir">{{ pct(overall['直答 全中率']) }}</span></div>
                  </div>
                  <div class="ring-cap">直答 · {{ overall['直答 全中'] }}/{{ overall['题数'] }}</div>
                </div>
              </div>
            </div>
            <div class="ring-block">
              <div class="ring-title">{{ covLabel }} <span class="delta">{{ pp(overall['RAG 覆盖率'], overall['直答 覆盖率']) }}</span></div>
              <div class="rings-pair">
                <div class="ring-unit">
                  <div class="ring" :style="ringStyle(overall['RAG 覆盖率'], 'var(--accent)')">
                    <div class="ring-hole"><span class="ring-val rag">{{ pct(overall['RAG 覆盖率']) }}</span></div>
                  </div>
                  <div class="ring-cap">RAG · {{ overall['RAG 要点命中'] }}/{{ overall['要点总数'] }}</div>
                </div>
                <div class="ring-unit">
                  <div class="ring" :style="ringStyle(overall['直答 覆盖率'], 'var(--txt-3)')">
                    <div class="ring-hole"><span class="ring-val dir">{{ pct(overall['直答 覆盖率']) }}</span></div>
                  </div>
                  <div class="ring-cap">直答 · {{ overall['直答 要点命中'] }}/{{ overall['要点总数'] }}</div>
                </div>
              </div>
            </div>
          </div>
        </div>

        <div class="proof">
          <div class="proof-head"><span class="proof-tag">RAG 优势</span></div>
          <div class="proof-grid">
            <div class="proof-item">
              <div class="ring" :style="ringStyle(overall['Hit@5'] || 0, 'var(--accent)')">
                <div class="ring-hole"><span class="ring-val rag">{{ pct(overall['Hit@5'] || 0) }}</span></div>
              </div>
              <div class="ring-label">检索 Hit@5</div>
              <div class="ring-sub">较直答 {{ pp(overall['Hit@5'] || 0, 0) }} · MRR {{ overall['MRR'] ?? 0 }}</div>
            </div>
            <div class="proof-item">
              <div class="ring" :style="ringStyle(overall['证据召回率'], 'var(--accent)')">
                <div class="ring-hole"><span class="ring-val rag">{{ pct(overall['证据召回率']) }}</span></div>
              </div>
              <div class="ring-label">证据召回率</div>
              <div class="ring-sub">较直答 {{ pp(overall['证据召回率'], 0) }}</div>
            </div>
            <div class="proof-item">
              <div class="ring" :style="ringStyle(overall['要点有据率'], 'var(--accent)')">
                <div class="ring-hole"><span class="ring-val rag">{{ pct(overall['要点有据率']) }}</span></div>
              </div>
              <div class="ring-label">要点有据率</div>
              <div class="ring-sub">较直答 {{ pp(overall['要点有据率'], 0) }}</div>
            </div>
            <div class="proof-item">
              <div class="ring" :style="ringStyle(overall['引用有效率'], 'var(--accent)')">
                <div class="ring-hole"><span class="ring-val rag">{{ pct(overall['引用有效率']) }}</span></div>
              </div>
              <div class="ring-label">引用有效率</div>
              <div class="ring-sub">较直答 {{ pp(overall['引用有效率'], 0) }} · 平均 {{ overall['RAG 平均引用'] }} 个/条</div>
            </div>
          </div>
        </div>
        <p class="note">{{ bankText[state.summary.bank] || state.summary.bank }} · 共 {{ overall['题数'] }} 题 · 平均耗时 RAG {{ sec(overall['RAG 平均耗时ms']) }}（检索 {{ overall['RAG 平均检索ms'] }}ms + 生成 {{ overall['RAG 平均生成ms'] }}ms）/ 直答 {{ sec(overall['直答 平均耗时ms']) }}</p>

        <!-- 逐题列表 -->
        <div class="table">
          <div class="tr th">
            <div class="c-id">#</div>
            <div class="c-q">题目</div>
            <div class="c-score">RAG</div>
            <div class="c-score">直答</div>
            <div class="c-verdict">结果</div>
          </div>
          <div v-for="it in state.items" :key="it.id + it.index" class="tr">
            <div class="c-id">{{ it.index }}</div>
            <div class="c-q" :title="it.question + '\n' + missTitle(it)">{{ it.question }}</div>
            <div class="c-score">
              <span class="badge" :class="it.rag_all ? 'ok' : (it.rag_cov > 0 ? 'partial' : 'miss')">{{ pct(it.rag_cov) }}</span>
            </div>
            <div class="c-score">
              <span class="badge" :class="it.direct_all ? 'ok' : (it.direct_cov > 0 ? 'partial' : 'miss')">{{ pct(it.direct_cov) }}</span>
            </div>
            <div class="c-verdict">
              <span class="verdict" :class="verdict(it).cls">{{ verdict(it).text }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.eval-page{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden;background:var(--bg)}
.panel-head{display:flex;align-items:center;gap:10px;padding:12px 24px;border-bottom:1px solid var(--line);background:var(--card)}
.panel-head h2{font-size:15px;font-weight:600}
.sub{font-size:11.5px;color:var(--txt-3)}
.spacer{flex:1}
.page-body{flex:1;overflow-y:auto;padding:16px 24px 32px;width:100%;max-width:1080px;margin:0 auto}
.controls{display:flex;align-items:flex-end;gap:14px;flex-wrap:wrap}
.controls label{display:flex;flex-direction:column;gap:4px;font-size:11.5px;color:var(--txt-3)}
.controls select{padding:5px 8px;border:1px solid var(--line-strong);border-radius:5px;background:var(--card);color:var(--txt);font-size:12.5px}
.primary{padding:7px 16px;background:var(--accent);color:#fff;border-radius:5px;font-size:12.5px}
.ghost{padding:7px 16px;border:1px solid var(--err);color:var(--err);border-radius:5px;font-size:12.5px}
.progress{display:flex;align-items:center;gap:10px;margin-top:12px;font-size:11.5px;color:var(--txt-3)}
.bar{flex:1;height:6px;background:var(--bg-2);border-radius:99px;overflow:hidden}
.bigbar{height:8px;margin-top:8px}
.fill{height:100%;background:var(--accent);transition:width .2s}
.ragfill{background:var(--accent)}
.dirfill{background:var(--txt-3)}
.notice{margin-top:10px;padding:7px 10px;border-radius:5px;font-size:12px}
.notice.err{background:rgba(200,40,40,.12);color:var(--err)}
.result{margin-top:16px}
.compare{display:flex;align-items:center;gap:16px;border:1px solid var(--line);border-radius:8px;
  padding:16px 20px;background:var(--card-2)}
.cmp-col{flex:1;min-width:0}
.cmp-col.right{text-align:right}
.cmp-title{font-size:12px;color:var(--txt-3);margin-bottom:2px}
.big{font-size:32px;font-weight:700;line-height:1.15;color:var(--accent)}
.big.dir{color:var(--txt-2)}
.cmp-sub{font-size:12px;color:var(--txt-3);margin-top:2px}
.mid{flex:0 0 150px;text-align:center;padding:0 10px;border-left:1px solid var(--line);border-right:1px solid var(--line)}
.delta{font-size:17px;font-weight:700;color:var(--txt)}
.mid-sub{font-size:11.5px;color:var(--txt-3);margin-top:3px}
.winbar{display:flex;height:8px;margin-top:10px;border-radius:99px;overflow:hidden;background:var(--bg-2)}
.win-seg{height:100%}
.win-rag{background:var(--accent)}
.win-tie{background:var(--line-strong)}
.win-dir{background:var(--txt-3)}
.winlegend{display:flex;gap:16px;margin-top:6px;font-size:11px;color:var(--txt-3)}
.winlegend .dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:4px}
.winlegend .dot.rag{background:var(--accent)}
.winlegend .dot.tie{background:var(--line-strong)}
.winlegend .dot.dir{background:var(--txt-3)}
.proof{margin-top:14px;border:1px solid rgba(0,135,95,.35);border-radius:8px;padding:12px 16px;background:var(--card-2)}
.proof-head{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--txt-2);margin-bottom:10px}
.proof-tag{font-size:11px;font-weight:600;color:#fff;background:var(--accent);padding:2px 7px;border-radius:4px}
.proof-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
.proof-item{border-left:2px solid var(--accent);padding-left:10px;min-width:0}
.proof-val{font-size:22px;font-weight:700;color:var(--accent);line-height:1.2}
.proof-label{font-size:12px;font-weight:600;color:var(--txt);margin-top:2px}
.proof-desc{font-size:11px;color:var(--txt-3);margin-top:3px;line-height:1.4}
.pbar{height:5px;background:var(--bg-2);border-radius:99px;overflow:hidden;margin-top:6px}
.pbar.direct{height:4px;margin-top:3px}
.pfill{height:100%;background:var(--accent);transition:width .3s}
.pbar.direct .pfill{background:var(--txt-3)}
.note{margin:8px 0 12px;font-size:11px;color:var(--txt-3)}
.table{border:1px solid var(--line);border-radius:6px;overflow:hidden;background:var(--card)}
.tr{display:flex;align-items:center;gap:8px;padding:7px 10px;border-bottom:1px solid var(--line);font-size:12px}
.tr:last-child{border-bottom:0}
.th{background:var(--bg-2);color:var(--txt-3);font-size:11px}
.c-id{width:28px;flex:0 0 28px;color:var(--txt-3)}
.c-q{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.c-score{width:64px;flex:0 0 64px;text-align:center}
.c-verdict{width:44px;flex:0 0 44px;text-align:center}
.badge{font-size:11px;padding:2px 7px;border-radius:3px;display:inline-block;min-width:44px;text-align:center}
.badge.ok{background:rgba(0,135,95,.12);color:var(--accent)}
.badge.partial{background:var(--bg-2);color:var(--txt-2)}
.badge.miss{background:rgba(200,40,40,.10);color:var(--err)}
.verdict{font-size:11px;padding:1px 5px;border-radius:3px;border:1px solid var(--line)}
.w-win{color:var(--accent);font-weight:600}
.w-lose{color:var(--err);font-weight:600}
.w-tie{color:var(--txt-3)}

.compare-card{border:1px solid var(--line);border-radius:8px;padding:14px 18px;background:var(--card)}
.compare-head{display:flex;align-items:center;gap:16px;font-size:12px;color:var(--txt-2);margin-bottom:12px;flex-wrap:wrap}
.legend{display:inline-flex;align-items:center;gap:6px}
.sw{width:10px;height:10px;border-radius:2px;display:inline-block}
.sw.rag{background:var(--accent)}
.sw.dir{background:var(--txt-3)}
.win-chip{margin-left:auto;font-size:12px;color:var(--txt)}
.win-chip b{color:var(--accent);font-size:14px;margin-right:4px}
.win-chip em{font-style:normal;color:var(--txt-3);margin-left:4px}
.metric-block + .metric-block{margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}
.metric-title{font-size:12px;font-weight:600;color:var(--txt);margin-bottom:6px}
.metric-hint{font-weight:400;color:var(--txt-3);font-size:11px;margin-left:4px}
.bar-row{display:flex;align-items:center;gap:10px;margin-top:5px}
.bar-label{width:32px;flex:0 0 32px;font-size:11.5px;color:var(--txt-2)}
.bar-label.rag{color:var(--accent);font-weight:600}
.track{flex:1;height:10px;background:var(--bg-2);border-radius:99px;overflow:hidden}
.fill{height:100%;border-radius:99px;transition:width .3s}
.ragfill{background:var(--accent)}
.dirfill{background:var(--txt-3)}
.bar-num{width:92px;flex:0 0 92px;text-align:right;font-size:13px;font-weight:600}
.bar-num.rag{color:var(--accent)}
.bar-num.dir{color:var(--txt-2)}
.bar-num small{font-weight:400;font-size:11px;color:var(--txt-3);margin-left:5px}
.proof-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;text-align:center}

.ring-row{display:grid;grid-template-columns:1fr 1fr;gap:24px;align-items:start}
.ring-block{min-width:0}
.ring-title{display:flex;align-items:center;justify-content:center;gap:8px;font-size:12px;font-weight:600;color:var(--txt);margin-bottom:12px}
.delta{font-size:10.5px;font-weight:600;color:var(--accent);background:var(--accent-bg);padding:1px 6px;border-radius:4px;white-space:nowrap}
.rings-pair{display:flex;justify-content:center;gap:44px;align-items:flex-start}
.ring-unit{display:flex;flex-direction:column;align-items:center;gap:6px;width:128px}
.ring{width:92px;height:92px;border-radius:50%;display:grid;place-items:center;flex:0 0 92px}
.ring-hole{width:72px;height:72px;border-radius:50%;display:grid;place-items:center;background:var(--card)}
.proof .ring-hole{background:var(--card-2)}
.ring-val{font-size:19px;font-weight:700;line-height:1}
.ring-val.rag{color:var(--accent)}
.ring-val.dir{color:var(--txt-2)}
.ring-cap{font-size:11.5px;color:var(--txt-2);white-space:nowrap}
.ring-cap span{color:var(--txt-3)}
.proof-item{display:flex;flex-direction:column;align-items:center;justify-content:flex-start;border-left:0;padding-left:0;min-width:0}
.proof-item .ring{width:84px;height:84px;flex:0 0 84px}
.proof-item .ring-hole{width:66px;height:66px}
.proof-item .ring-val{font-size:17px}
.ring-label{font-size:12px;font-weight:600;color:var(--txt);margin-top:8px}
.ring-sub{font-size:10.5px;color:var(--txt-3);margin-top:2px;min-height:15px;white-space:nowrap}
</style>
