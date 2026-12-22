<script setup>
import { computed, reactive } from 'vue'
import { useEval } from '../composables/useEval'

const { state, start, stop } = useEval()
const expanded = reactive({})

const overall = computed(() => state.summary?.overall?.['总体'] || null)
const isTopo = computed(() => state.summary?.bank === 'topology')
const goalLabel = computed(() => isTopo.value ? '自动要点全中率' : '完全正确率')
const covLabel = computed(() => isTopo.value ? '约束要点满足率' : '要点覆盖率')
const goalHint = computed(() => isTopo.value
  ? '全部要点命中 + 未触发禁止项 + 必要依赖无 fail'
  : '规定要点全部命中')
const covHint = computed(() => '命中要点数 / 全部要点数')
const coverage = computed(() => state.summary?.coverage || {})

const typeRows = computed(() => Object.entries(state.summary?.by_type || {}))
const topoRows = computed(() => {
  if (isTopo.value) return Object.entries(state.summary?.by_topology || state.summary?.by_class || {})
  return Object.entries(state.summary?.by_class || {})
})
const classTitle = computed(() => isTopo.value ? '按拓扑编号' : '按知识主题')

const retrievalMetrics = computed(() => {
  const o = overall.value || {}
  return [
    { key: 'Hit@1', label: 'Hit@1', val: o['Hit@1'], kind: 'pct', desc: '目标拓扑卡片出现在检索第 1 位的比例' },
    { key: 'Hit@3', label: 'Hit@3', val: o['Hit@3'], kind: 'pct', desc: '目标拓扑卡片出现在检索前 3 位的比例' },
    { key: 'Hit@5', label: 'Hit@5', val: o['Hit@5'], kind: 'pct', desc: '目标拓扑卡片出现在检索前 5 位的比例' },
    { key: 'MRR', label: 'MRR', val: o['MRR'], kind: 'num', desc: '首个命中位置的倒数均值' },
    { key: '证据召回率', label: '证据召回率', val: o['证据召回率'], kind: 'pct', desc: '规定要点在 top-5 检索片段中出现的比例' },
    { key: '要点有据率', label: '要点有据率', val: o['要点有据率'], kind: 'pct', desc: 'RAG 命中的要点中能在检索片段中找到依据的比例' },
    { key: '引用有效率', label: '引用有效率', val: o['引用有效率'], kind: 'pct', desc: 'RAG 答案中 [n] 引用编号在检索结果范围内的比例' },
  ]
})

function pct(v) { return ((Number(v) || 0) * 100).toFixed(1) + '%' }
function num(v) { return (Number(v) || 0).toFixed(3) }
function metricVal(m) { return m.kind === 'num' ? num(m.val) : pct(m.val) }
function pp(a, b) {
  const d = ((Number(a) || 0) - (Number(b) || 0)) * 100
  return (d >= 0 ? '+' : '') + d.toFixed(1) + ' pp'
}
function barWidth(v) { return Math.max(0, Math.min(100, (Number(v) || 0) * 100)) + '%' }
function rateOf(row, whose) {
  if (!row) return 0
  return row[whose + ' 自动要点全中率'] ?? row[whose + ' 全中率'] ?? 0
}
function covOf(row, whose) {
  if (!row) return 0
  return row[whose + ' 覆盖率'] ?? 0
}
function allCount(row, whose) { return row ? (row[whose + ' 自动要点全中'] ?? row[whose + ' 全中'] ?? 0) : 0 }
function shortQ(q) { return (q || '').split('\n')[0].slice(0, 96) }
function keyOf(it) { return it.id + '-' + it.index }
function toggle(it) { const k = keyOf(it); expanded[k] = !expanded[k] }
function verdict(it) {
  if (it.win === 1) return { text: '胜', cls: 'w-win' }
  if (it.win === -1) return { text: '负', cls: 'w-lose' }
  return { text: '平', cls: 'w-tie' }
}
function depText(s) { return { pass: '通过', fail: '顺序错误', unknown: '无法判断' }[s] || s || '未知' }
function vText(s) { return { pass: '通过', partial: '部分通过', fail: '失败', pending: '待验证' }[s] || '待验证' }
function vClass(s) { return { pass: 'ok', partial: 'partial', fail: 'miss', pending: 'pending' }[s] || 'pending' }
function manualText(it) {
  const m = it.manual_review || {}
  if (!m.reviewed) return '未人工评审（待复核）'
  return m.goal_passed ? '已评审：' + m.goal_passed : '已人工评审'
}
function hitList(it, group) {
  if (group === 'rag') return it.rag_hits || []
  return it.direct_hits || []
}
function missList(it, group) {
  if (group === 'rag') return it.rag_missing_list || (it.rag_missing ? it.rag_missing.split('；').filter(Boolean) : [])
  return it.direct_missing_list || (it.direct_missing ? it.direct_missing.split('；').filter(Boolean) : [])
}
function depsOf(it, group) { return group === 'rag' ? (it.rag_deps || []) : (it.direct_deps || []) }
function depSum(it, group) { return group === 'rag' ? (it.rag_dep_summary || {}) : (it.direct_dep_summary || {}) }
function verifyEvidence(v) { return v && v.evidence ? v.evidence : '' }
</script>

<template>
  <div class="eval-page">
    <div class="panel-head">
      <h2>题库评测</h2>
      <span class="sub">同一道题分别用 RAG 与直答（不联网）回答；自动评分、人工评审与实验验证分开标注</span>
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

      <div v-if="overall" class="result">
        <!-- 第一部分：总体评测 -->
        <section class="card">
          <div class="sec-head">
            <div><h3>总体评测</h3><span class="sec-sub">当前口径：自动要点判定（不等同于实际生效）</span></div>
            <span class="spacer"></span>
            <span class="legend"><i class="sw rag"></i>RAG 检索增强</span>
            <span class="legend"><i class="sw dir"></i>直答（不联网）</span>
            <span class="win-chip"><b>净胜 {{ overall['净胜'] > 0 ? '+' + overall['净胜'] : (overall['净胜'] || 0) }} 题</b><em>胜 {{ overall['RAG 胜'] }} · 平 {{ overall['平'] }} · 负 {{ overall['直答 胜'] }}</em></span>
          </div>

          <div class="metric-grid">
            <div class="metric">
              <div class="metric-top">
                <span class="metric-title">{{ goalLabel }}</span>
                <span class="metric-hint">{{ goalHint }}</span>
                <span class="delta">{{ pp(rateOf(overall, 'RAG'), rateOf(overall, '直答')) }}</span>
              </div>
              <div class="bar-row">
                <span class="bar-label rag">RAG</span>
                <div class="track"><div class="fill ragfill" :style="{ width: barWidth(rateOf(overall, 'RAG')) }"></div></div>
                <span class="bar-num rag">{{ pct(rateOf(overall, 'RAG')) }} <small>{{ allCount(overall, 'RAG') }}/{{ overall['题数'] }}</small></span>
              </div>
              <div class="bar-row">
                <span class="bar-label">直答</span>
                <div class="track"><div class="fill dirfill" :style="{ width: barWidth(rateOf(overall, '直答')) }"></div></div>
                <span class="bar-num dir">{{ pct(rateOf(overall, '直答')) }} <small>{{ allCount(overall, '直答') }}/{{ overall['题数'] }}</small></span>
              </div>
            </div>

            <div class="metric">
              <div class="metric-top">
                <span class="metric-title">{{ covLabel }}</span>
                <span class="metric-hint">{{ covHint }}</span>
                <span class="delta">{{ pp(covOf(overall, 'RAG'), covOf(overall, '直答')) }}</span>
              </div>
              <div class="bar-row">
                <span class="bar-label rag">RAG</span>
                <div class="track"><div class="fill ragfill" :style="{ width: barWidth(covOf(overall, 'RAG')) }"></div></div>
                <span class="bar-num rag">{{ pct(covOf(overall, 'RAG')) }} <small>{{ overall['RAG 要点命中'] }}/{{ overall['要点总数'] }}</small></span>
              </div>
              <div class="bar-row">
                <span class="bar-label">直答</span>
                <div class="track"><div class="fill dirfill" :style="{ width: barWidth(covOf(overall, '直答')) }"></div></div>
                <span class="bar-num dir">{{ pct(covOf(overall, '直答')) }} <small>{{ overall['直答 要点命中'] }}/{{ overall['要点总数'] }}</small></span>
              </div>
            </div>
          </div>

          <div v-if="isTopo" class="stat-strip">
            <div class="stat"><span>必要约束满足率</span><b>{{ pct(overall['RAG 必要约束满足率']) }} / {{ pct(overall['直答 必要约束满足率']) }}</b></div>
            <div class="stat"><span>必要依赖失败（RAG / 直答）</span><b>{{ overall['RAG 必要依赖失败'] ?? 0 }} / {{ overall['直答 必要依赖失败'] ?? 0 }}</b></div>
            <div class="stat"><span>依赖无法判断（RAG / 直答）</span><b>{{ overall['RAG 必要依赖无法判断'] ?? 0 }} / {{ overall['直答 必要依赖无法判断'] ?? 0 }}</b></div>
            <div class="stat"><span>人工评审覆盖率</span><b>{{ pct(coverage['人工评审覆盖率']) }}</b></div>
            <div class="stat"><span>回答级验证覆盖率（RAG / 直答）</span><b>{{ pct(coverage['RAG 回答验证覆盖率']) }} / {{ pct(coverage['直答 回答验证覆盖率']) }}</b></div>
          </div>
          <p class="note">当前结果来自本轮评测；题型：{{ isTopo ? '拓扑场景' : '知识问答' }} · 共 {{ overall['题数'] }} 题 · 平均耗时 RAG {{ ((overall['RAG 平均耗时ms'] || 0) / 1000).toFixed(1) }}s / 直答 {{ ((overall['直答 平均耗时ms'] || 0) / 1000).toFixed(1) }}s</p>
        </section>

        <!-- 第二部分：分类表现 -->
        <section class="card">
          <div class="sec-head">
            <div><h3>分类表现</h3><span class="sec-sub">按题型与{{ isTopo ? '拓扑编号' : '知识主题' }}观察 RAG / 直答自动要点全中率</span></div>
          </div>
          <div class="type-list">
            <div v-for="[name, row] in typeRows" :key="name" class="type-row">
              <div class="type-name">{{ name }}<small>{{ row['题数'] }} 题</small></div>
              <div class="type-bars">
                <div class="bar-row small">
                  <span class="bar-label rag">RAG</span>
                  <div class="track"><div class="fill ragfill" :style="{ width: barWidth(rateOf(row, 'RAG')) }"></div></div>
                  <span class="bar-num rag">{{ pct(rateOf(row, 'RAG')) }}</span>
                </div>
                <div class="bar-row small">
                  <span class="bar-label">直答</span>
                  <div class="track"><div class="fill dirfill" :style="{ width: barWidth(rateOf(row, '直答')) }"></div></div>
                  <span class="bar-num dir">{{ pct(rateOf(row, '直答')) }}</span>
                </div>
              </div>
              <div class="type-delta">{{ pp(rateOf(row, 'RAG'), rateOf(row, '直答')) }}</div>
            </div>
            <div v-if="!typeRows.length" class="muted">本轮没有分类数据</div>
          </div>

          <div class="sub-head"><h4>{{ classTitle }}</h4></div>
          <div class="topo-grid">
            <div v-for="[name, row] in topoRows" :key="name" class="topo-card">
              <div class="topo-id">{{ name }}</div>
              <div class="topo-line"><span>RAG</span><b>{{ pct(rateOf(row, 'RAG')) }}</b></div>
              <div class="topo-line"><span>直答</span><b>{{ pct(rateOf(row, '直答')) }}</b></div>
              <div class="topo-delta">{{ pp(rateOf(row, 'RAG'), rateOf(row, '直答')) }}</div>
            </div>
            <div v-if="!topoRows.length" class="muted">本轮没有分类数据</div>
          </div>
        </section>

        <!-- 第三部分：检索与可信度 -->
        <section class="card">
          <div class="sec-head">
            <div><h3>检索与可信度</h3><span class="sec-sub">检索指标仅针对 RAG；直答不检索，记为“不适用”</span></div>
          </div>
          <div class="retrieval-grid">
            <div v-for="m in retrievalMetrics" :key="m.key" class="retrieval-card">
              <div class="retr-top"><span class="retr-label">{{ m.label }}</span><b class="retr-val">{{ metricVal(m) }}</b></div>
              <div class="retr-desc">{{ m.desc }}</div>
              <div class="retr-direct">直答：不适用</div>
            </div>
          </div>
          <p class="note">引用有效率基于检索片段编号范围校验；RAG 平均引用 {{ overall['RAG 平均引用'] ?? 0 }} 个/条。</p>
        </section>

        <!-- 第四部分：逐题详情 -->
        <section class="card">
          <div class="sec-head">
            <div><h3>逐题详情</h3><span class="sec-sub">点击题目展开完整回答、要点命中、依赖判定、人工评审与实际验证状态</span></div>
          </div>
          <div class="table">
            <div class="tr th">
              <div class="c-id">#</div>
              <div class="c-code">编号</div>
              <div class="c-q">题目</div>
              <div class="c-score">RAG</div>
              <div class="c-score">直答</div>
              <div class="c-verdict">结果</div>
              <div class="c-toggle">详情</div>
            </div>
            <template v-for="it in state.items" :key="keyOf(it)">
              <div class="tr clickable" :class="{ open: expanded[keyOf(it)] }" @click="toggle(it)">
                <div class="c-id">{{ it.index }}</div>
                <div class="c-code">{{ it.question_meta?.topology_id || it.class || '-' }}</div>
                <div class="c-q" :title="it.question">{{ shortQ(it.question) }}</div>
                <div class="c-score"><span class="badge" :class="it.rag_all ? 'ok' : (it.rag_cov > 0 ? 'partial' : 'miss')">{{ pct(it.rag_cov) }}</span></div>
                <div class="c-score"><span class="badge" :class="it.direct_all ? 'ok' : (it.direct_cov > 0 ? 'partial' : 'miss')">{{ pct(it.direct_cov) }}</span></div>
                <div class="c-verdict"><span class="verdict" :class="verdict(it).cls">{{ verdict(it).text }}</span></div>
                <div class="c-toggle">{{ expanded[keyOf(it)] ? '收起' : '展开' }}</div>
              </div>
              <div v-if="expanded[keyOf(it)]" class="detail">
                <div class="detail-block">
                  <h4>题目条件</h4>
                  <p class="q-full">{{ it.question }}</p>
                  <div v-if="it.question_meta?.constraints?.length" class="constraint-line">
                    <span class="mini-label">约束</span>
                    <span v-for="(c, ci) in it.question_meta.constraints" :key="ci" class="chip">{{ c }}</span>
                  </div>
                </div>

                <div class="answer-grid">
                  <div class="answer-pane">
                    <div class="pane-head"><span>RAG 回答</span><span class="pane-meta">要点 {{ it.rag_hit }}/{{ it.points }} · 全中 {{ it.rag_all ? '是' : '否' }}</span></div>
                    <pre>{{ it.rag_answer || '（后端未返回回答文本）' }}</pre>
                  </div>
                  <div class="answer-pane">
                    <div class="pane-head"><span>直答（不联网）</span><span class="pane-meta">要点 {{ it.direct_hit }}/{{ it.points }} · 全中 {{ it.direct_all ? '是' : '否' }}</span></div>
                    <pre>{{ it.direct_answer || '（后端未返回回答文本）' }}</pre>
                  </div>
                </div>

                <div class="detail-two">
                  <div class="detail-block">
                    <h4>命中与遗漏要点</h4>
                    <div class="point-group">
                      <div class="point-title">RAG 命中</div>
                      <div class="chips"><span v-for="h in hitList(it, 'rag')" :key="h" class="chip ok">{{ h }}</span><span v-if="!hitList(it, 'rag').length" class="muted">无</span></div>
                      <div class="point-title">RAG 遗漏</div>
                      <div class="chips"><span v-for="m in missList(it, 'rag')" :key="m" class="chip miss">{{ m }}</span><span v-if="!missList(it, 'rag').length" class="muted">无</span></div>
                      <div class="point-title">直答命中</div>
                      <div class="chips"><span v-for="h in hitList(it, 'direct')" :key="h" class="chip">{{ h }}</span><span v-if="!hitList(it, 'direct').length" class="muted">无</span></div>
                      <div class="point-title">直答遗漏</div>
                      <div class="chips"><span v-for="m in missList(it, 'direct')" :key="m" class="chip miss">{{ m }}</span><span v-if="!missList(it, 'direct').length" class="muted">无</span></div>
                    </div>
                  </div>

                  <div v-if="isTopo" class="detail-block">
                    <h4>必要依赖判定 <small>顺序错误会扣分，无法判断单独记录</small></h4>
                    <div v-for="g in ['rag', 'direct']" :key="g" class="dep-group">
                      <div class="dep-group-title">
                        {{ g === 'rag' ? 'RAG' : '直答' }}
                        <span class="muted">通过 {{ depSum(it, g).pass || 0 }} · 失败 {{ depSum(it, g).fail || 0 }} · 无法判断 {{ depSum(it, g).unknown || 0 }}</span>
                      </div>
                      <div v-if="!depsOf(it, g).length" class="muted">本题无命令顺序依赖</div>
                      <div v-for="(d, di) in depsOf(it, g)" :key="di" class="dep-row">
                        <span class="dep-status" :class="d.status">{{ depText(d.status) }}</span>
                        <span class="dep-pair">{{ d.before }} <b>→</b> {{ d.after }}</span>
                        <span class="muted">{{ d.required ? '必要' : '非必要' }}</span>
                      </div>
                    </div>
                  </div>
                </div>

                <div v-if="isTopo" class="detail-block verify-block">
                  <h4>人工评审与实际验证 <small>自动评分、人工评审、实验验证分开标注</small></h4>
                  <div class="verify-grid">
                    <div class="verify-item">
                      <div class="verify-label">人工评审</div>
                      <div class="verify-value"><span class="badge" :class="it.manual_review?.reviewed ? 'ok' : 'pending'">{{ manualText(it) }}</span></div>
                      <div v-if="it.manual_review?.notes" class="verify-sub">{{ it.manual_review.notes }}</div>
                    </div>
                    <div class="verify-item">
                      <div class="verify-label">参考方案验证</div>
                      <div class="verify-value"><span class="badge" :class="vClass(it.reference_verification?.status)">{{ vText(it.reference_verification?.status) }}</span></div>
                      <div v-if="verifyEvidence(it.reference_verification)" class="verify-sub">证据：{{ verifyEvidence(it.reference_verification) }}</div>
                    </div>
                    <div class="verify-item">
                      <div class="verify-label">RAG 回答验证</div>
                      <div class="verify-value"><span class="badge" :class="vClass(it.rag_verification?.status)">{{ vText(it.rag_verification?.status) }}</span></div>
                      <div v-if="verifyEvidence(it.rag_verification)" class="verify-sub">证据：{{ verifyEvidence(it.rag_verification) }}</div>
                    </div>
                    <div class="verify-item">
                      <div class="verify-label">直答回答验证</div>
                      <div class="verify-value"><span class="badge" :class="vClass(it.direct_verification?.status)">{{ vText(it.direct_verification?.status) }}</span></div>
                      <div v-if="verifyEvidence(it.direct_verification)" class="verify-sub">证据：{{ verifyEvidence(it.direct_verification) }}</div>
                    </div>
                  </div>
                  <p class="verify-note">参考方案验证只证明参考答案在对应环境中有效，不能直接计入 RAG 或直答生成答案的成功数；回答级验证记“待验证”时不计入成功率。</p>
                </div>
              </div>
            </template>
          </div>
        </section>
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
.page-body{flex:1;overflow-y:auto;padding:16px 24px 36px;width:100%;max-width:1180px;margin:0 auto}
.controls{display:flex;align-items:flex-end;gap:14px;flex-wrap:wrap}
.controls label{display:flex;flex-direction:column;gap:4px;font-size:11.5px;color:var(--txt-3)}
.controls select{padding:5px 8px;border:1px solid var(--line-strong);border-radius:5px;background:var(--card);color:var(--txt);font-size:12.5px}
.primary{padding:7px 16px;background:var(--accent);color:#fff;border-radius:5px;font-size:12.5px}
.ghost{padding:7px 16px;border:1px solid var(--err);color:var(--err);border-radius:5px;font-size:12.5px}
.progress{display:flex;align-items:center;gap:10px;margin-top:12px;font-size:11.5px;color:var(--txt-3)}
.bar{flex:1;height:6px;background:var(--bg-2);border-radius:99px;overflow:hidden}
.fill{height:100%;background:var(--accent);transition:width .2s}
.notice{margin-top:10px;padding:7px 10px;border-radius:5px;font-size:12px}
.notice.err{background:rgba(200,40,40,.12);color:var(--err)}
.result{margin-top:16px;display:flex;flex-direction:column;gap:14px}
.card{border:1px solid var(--line);border-radius:8px;padding:14px 18px;background:var(--card)}
.sec-head{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:12px}
.sec-head h3{font-size:14px;font-weight:650;color:var(--txt)}
.sec-sub{font-size:11px;color:var(--txt-3);margin-left:8px}
.legend{display:inline-flex;align-items:center;gap:6px;font-size:11.5px;color:var(--txt-2)}
.sw{width:10px;height:10px;border-radius:2px;display:inline-block}
.sw.rag{background:var(--accent)}
.sw.dir{background:var(--txt-3)}
.win-chip{font-size:12px;color:var(--txt)}
.win-chip b{color:var(--accent);font-size:13px;margin-right:4px}
.win-chip em{font-style:normal;color:var(--txt-3);margin-left:4px}
.metric-grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.metric{border:1px solid var(--line);border-radius:6px;padding:10px 12px;background:var(--card-2);min-width:0}
.metric-top{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:2px}
.metric-title{font-size:12.5px;font-weight:600;color:var(--txt)}
.metric-hint{font-size:10.5px;color:var(--txt-3);flex:1}
.delta{font-size:10.5px;font-weight:600;color:var(--accent);background:var(--accent-bg);padding:1px 6px;border-radius:4px;white-space:nowrap}
.bar-row{display:flex;align-items:center;gap:9px;margin-top:7px}
.bar-row.small{margin-top:4px}
.bar-label{width:30px;flex:0 0 30px;font-size:11px;color:var(--txt-2)}
.bar-label.rag{color:var(--accent);font-weight:600}
.track{flex:1;height:10px;background:var(--bg-2);border-radius:99px;overflow:hidden}
.bar-row.small .track{height:7px}
.fill{height:100%;border-radius:99px;transition:width .3s}
.ragfill{background:var(--accent)}
.dirfill{background:var(--txt-3)}
.bar-num{width:108px;flex:0 0 108px;text-align:right;font-size:12.5px;font-weight:600}
.bar-row.small .bar-num{width:62px;flex:0 0 62px;font-size:11.5px}
.bar-num.rag{color:var(--accent)}
.bar-num.dir{color:var(--txt-2)}
.bar-num small{font-weight:400;font-size:10.5px;color:var(--txt-3);margin-left:4px}
.stat-strip{display:grid;grid-template-columns:repeat(5,1fr);gap:8px;margin-top:14px;padding-top:12px;border-top:1px solid var(--line)}
.stat{min-width:0}
.stat span{display:block;font-size:10.5px;color:var(--txt-3);line-height:1.35}
.stat b{display:block;font-size:12.5px;color:var(--txt);margin-top:2px;white-space:nowrap}
.note{margin:10px 0 0;font-size:11px;color:var(--txt-3)}
.type-list{display:flex;flex-direction:column;gap:8px}
.type-row{display:flex;align-items:center;gap:14px;padding:6px 0;border-bottom:1px solid var(--line)}
.type-row:last-child{border-bottom:0}
.type-name{width:138px;flex:0 0 138px;font-size:12px;font-weight:600;color:var(--txt)}
.type-name small{display:block;font-weight:400;color:var(--txt-3);font-size:10.5px;margin-top:2px}
.type-bars{flex:1;min-width:0}
.type-delta{width:72px;flex:0 0 72px;text-align:right;font-size:12px;font-weight:600;color:var(--accent);white-space:nowrap}
.sub-head{margin:16px 0 8px;padding-top:12px;border-top:1px solid var(--line)}
.sub-head h4{font-size:12.5px;font-weight:600;color:var(--txt)}
.topo-grid{display:grid;grid-template-columns:repeat(6,1fr);gap:8px}
.topo-card{border:1px solid var(--line);border-radius:6px;padding:8px 9px;background:var(--card-2)}
.topo-id{font-size:12px;font-weight:650;color:var(--txt);margin-bottom:4px}
.topo-line{display:flex;justify-content:space-between;font-size:10.5px;color:var(--txt-3);margin-top:2px}
.topo-line b{font-size:11.5px;color:var(--txt);font-weight:600}
.topo-delta{font-size:10.5px;color:var(--accent);font-weight:600;margin-top:4px}
.retrieval-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.retrieval-card{border:1px solid var(--line);border-radius:6px;padding:10px 11px;background:var(--card-2);min-width:0}
.retr-top{display:flex;align-items:baseline;justify-content:space-between;gap:8px}
.retr-label{font-size:11.5px;color:var(--txt-2);font-weight:600}
.retr-val{font-size:18px;color:var(--accent);font-weight:700}
.retr-desc{font-size:10.5px;color:var(--txt-3);line-height:1.45;margin-top:5px;min-height:30px}
.retr-direct{font-size:10.5px;color:var(--txt-3);margin-top:6px;padding-top:5px;border-top:1px dashed var(--line)}
.table{border:1px solid var(--line);border-radius:6px;overflow:hidden;background:var(--card)}
.tr{display:flex;align-items:center;gap:8px;padding:7px 10px;border-bottom:1px solid var(--line);font-size:12px}
.tr:last-child{border-bottom:0}
.th{background:var(--bg-2);color:var(--txt-3);font-size:11px}
.tr.clickable{cursor:pointer}
.tr.clickable:hover{background:var(--card-2)}
.tr.clickable.open{background:var(--card-2);border-bottom-color:transparent}
.c-id{width:26px;flex:0 0 26px;color:var(--txt-3)}
.c-code{width:44px;flex:0 0 44px;color:var(--txt-3);font-size:11px}
.c-q{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.c-score{width:64px;flex:0 0 64px;text-align:center}
.c-verdict{width:40px;flex:0 0 40px;text-align:center}
.c-toggle{width:42px;flex:0 0 42px;text-align:right;font-size:11px;color:var(--accent)}
.badge{font-size:11px;padding:2px 7px;border-radius:3px;display:inline-block;min-width:46px;text-align:center}
.badge.ok{background:rgba(0,135,95,.12);color:var(--accent)}
.badge.partial{background:var(--bg-2);color:var(--txt-2)}
.badge.miss{background:rgba(200,40,40,.10);color:var(--err)}
.badge.pending{background:var(--bg-2);color:var(--txt-3)}
.verdict{font-size:11px;padding:1px 5px;border-radius:3px;border:1px solid var(--line)}
.w-win{color:var(--accent);font-weight:600}
.w-lose{color:var(--err);font-weight:600}
.w-tie{color:var(--txt-3)}
.detail{padding:12px 14px 14px;border-bottom:1px solid var(--line);background:var(--bg)}
.detail h4{font-size:12px;font-weight:650;color:var(--txt);margin-bottom:7px}
.detail h4 small{font-weight:400;color:var(--txt-3);font-size:10.5px;margin-left:6px}
.detail-block{margin-bottom:12px}
.detail-block:last-child{margin-bottom:0}
.q-full{margin:0;font-size:11.5px;color:var(--txt-2);line-height:1.65;white-space:pre-wrap}
.constraint-line{display:flex;flex-wrap:wrap;align-items:center;gap:5px;margin-top:7px}
.mini-label{font-size:10.5px;color:var(--txt-3);margin-right:2px}
.chip{display:inline-block;font-size:10.5px;line-height:1.4;padding:2px 7px;border-radius:4px;background:var(--bg-2);color:var(--txt-2)}
.chip.ok{background:rgba(0,135,95,.10);color:var(--accent)}
.chip.miss{background:rgba(200,40,40,.10);color:var(--err)}
.answer-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:12px}
.answer-pane{border:1px solid var(--line);border-radius:6px;overflow:hidden;background:var(--card);min-width:0}
.pane-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 9px;background:var(--bg-2);font-size:11.5px;font-weight:600;color:var(--txt)}
.pane-meta{font-weight:400;font-size:10.5px;color:var(--txt-3);white-space:nowrap}
.answer-pane pre{margin:0;padding:9px;max-height:260px;overflow:auto;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:11px;line-height:1.55;color:var(--txt-2);white-space:pre-wrap;word-break:break-word}
.detail-two{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-bottom:12px}
.point-group{display:flex;flex-direction:column;gap:4px}
.point-title{font-size:10.5px;color:var(--txt-3);margin-top:4px}
.chips{display:flex;flex-wrap:wrap;gap:5px}
.muted{font-size:10.5px;color:var(--txt-3)}
.dep-group{margin-top:8px}
.dep-group-title{font-size:11.5px;font-weight:600;color:var(--txt);margin-bottom:4px;display:flex;align-items:center;gap:8px}
.dep-row{display:flex;align-items:flex-start;gap:7px;font-size:11px;color:var(--txt-2);padding:4px 0;border-bottom:1px dashed var(--line)}
.dep-row:last-child{border-bottom:0}
.dep-status{flex:0 0 58px;text-align:center;font-size:10px;padding:2px 4px;border-radius:3px;background:var(--bg-2);color:var(--txt-2)}
.dep-status.pass{background:rgba(0,135,95,.12);color:var(--accent)}
.dep-status.fail{background:rgba(200,40,40,.12);color:var(--err)}
.dep-status.unknown{background:var(--bg-2);color:var(--txt-3)}
.dep-pair{flex:1;min-width:0}
.verify-grid{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.verify-item{border:1px solid var(--line);border-radius:6px;padding:8px 9px;background:var(--card);min-width:0}
.verify-label{font-size:10.5px;color:var(--txt-3);margin-bottom:5px}
.verify-value .badge{min-width:0;font-size:10.5px;text-align:left}
.verify-sub{font-size:10.5px;color:var(--txt-3);line-height:1.45;margin-top:5px;word-break:break-all}
.verify-note{font-size:10.5px;color:var(--txt-3);margin:8px 0 0;line-height:1.5}
@media (max-width:820px){
  .metric-grid,.answer-grid,.detail-two{grid-template-columns:1fr}
  .topo-grid{grid-template-columns:repeat(3,1fr)}
  .retrieval-grid,.verify-grid{grid-template-columns:repeat(2,1fr)}
  .stat-strip{grid-template-columns:repeat(2,1fr)}
}
</style>
