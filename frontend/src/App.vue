<script setup>
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import { init, use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'

use([LineChart, GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, CanvasRenderer])

const experiment = ref(null)
const intentText = ref('')
const lastPreview = ref(null)
const summary = ref(null)
const pressureWorkers = ref(6)
const busy = ref('')
const error = ref('')
const previewError = ref('')
const connected = ref(false)
const timeline = ref(null)
const workflowTitle = ref(null)
const trialTitle = ref(null)
const history = []
let chart
let timer
let observer
let polling = false
let revision = 0

const decisions = {
  CLARIFY_INTENT: '需要确认调度目标',
  PROTECT_DEADLINE: '建议提高定时任务优先级',
  DOWNGRADE_BACKGROUND: '建议降低后台优先级',
  UPGRADE_BACKGROUND: '建议提高后台优先级',
  RESTORE_BACKGROUND: '建议恢复后台优先级',
  NO_OP: '保持现状',
  INSUFFICIENT_DATA: '采样不足',
}
const priorityLabels = { Idle: '空闲', 'Below Normal': '低于普通', Normal: '普通', 'Above Normal': '高于普通' }
const checkLabels = { met: '已达成', not_met: '未达成', unknown: '尚无法判断' }
const restoredTrialMessages = {
  completed: '试跑完成，已恢复优先级。',
  cancelled: '试跑已取消，已恢复优先级。',
  failed: '试跑未取得可对照的数据，已恢复优先级。',
}
const pending = {
  start: '正在启动实验…', pressure: '正在启动后台压力…',
  release: '正在解除后台压力…', preview: 'Agent 正在分析…', trial: '正在应用试跑策略…', stop: '正在停止负载…',
}
const agents = { deepseek: 'DeepSeek', langgraph: 'LangGraph 本地规则', rules: '本地规则' }
const comparisonStages = { baseline: '无压力基线', pressure: '后台施压', recovery: '解除压力后' }
const phaseMarkers = { pressure: '开始施压', recovery: '解除压力' }
const processRoles = { foreground: '前台动画', background: '后台批处理', periodic: '定时任务' }

const proposal = computed(() => lastPreview.value)
const trial = computed(() => experiment.value?.trial ?? summary.value?.trial)
const trialRunning = computed(() => trial.value?.status === 'running')
const canTrial = computed(() => proposal.value?.analysis_id && proposal.value.intent && !proposal.value.clarification
  && proposal.value.targets.length && samplesReady.value
  && experiment.value?.phase === proposal.value.evidence.phase && !requiredTaskExited.value
  && !trialRunning.value && trial.value?.restored !== false && trial.value?.analysis_id !== proposal.value.analysis_id)
const targets = computed(() => new Map(proposal.value?.targets.map(row => [row.pid, row]) ?? []))
const priorityChanges = computed(() => {
  const changes = proposal.value?.targets.map(({ priority, suggested_priority }) =>
    `${priorityLabels[priority] ?? priority} → ${priorityLabels[suggested_priority] ?? suggested_priority}`,
  ) ?? []
  return [...new Set(changes)].join('、')
})
const comparison = computed(() => experiment.value?.comparison ?? summary.value?.comparison)
const metricsSource = computed(() => experiment.value ?? summary.value)
const requiredTaskExited = computed(() => experiment.value?.processes.some(row => row.role !== 'background' && !row.running))
const sampling = computed(() => experiment.value && !experiment.value.window_ready && !requiredTaskExited.value)
const samplesReady = computed(() => experiment.value?.foreground_p95_ms != null && experiment.value?.periodic_tasks != null)
const showIntent = computed(() => !requiredTaskExited.value && experiment.value?.phase !== 'recovery')
const canAnalyze = computed(() => showIntent.value && connected.value && !busy.value && !trialRunning.value
  && Boolean(intentText.value.trim()) && (experiment.value?.phase !== 'pressure' || samplesReady.value))
const sampledSeconds = computed(() => {
  const { observed_at, window_started_at, window_seconds } = experiment.value
  const seconds = (Date.parse(observed_at) - Date.parse(window_started_at)) / 1000
  return Math.max(0, Math.min(window_seconds, Math.floor(seconds)))
})

const stage = computed(() => {
  const round = experiment.value
  if (!round) return summary.value ? '本轮实验已结束' : 'CPU 调度分析'
  if (requiredTaskExited.value) return '实验任务已退出'
  if (round.phase === 'idle') {
    return samplesReady.value ? '基线采样完成' : '正在采集基线'
  }
  if (round.phase === 'recovery') return round.foreground_p95_ms == null ? '正在采集恢复数据' : '三阶段对照已完成'
  return samplesReady.value ? '后台施压中' : '正在采集施压数据'
})

const stageHint = computed(() => {
  const round = experiment.value
  if (!connected.value) return '等待实验服务连接。请确认 start.cmd 启动窗口仍在运行。'
  if (!round) {
    if (!summary.value) return '输入一句话分析本机负载，或启动模拟验证调度策略。'
    return '负载已停止。下方保留本轮结果。'
  }
  if (requiredTaskExited.value) return '前台动画或定时任务已退出。请结束本轮再试。'
  if (round.phase === 'idle') return samplesReady.value
    ? `开始施压时会记录基线，并启动 ${pressureWorkers.value} 个后台进程。`
    : '等待前台动画和定时任务的基线数据。'
  if (round.phase === 'pressure') return samplesReady.value
    ? '输入调度意图，按当前负载分析可用策略。'
    : '等待高压采样，完成后即可调用 Agent。'
  return sampling.value ? '后台批处理已停止，正在采集恢复数据。' : '查看解除压力后的指标变化。'
})

function formatMetric(value, unit, empty = '未采集') {
  return value == null ? empty : `${value} ${unit}`
}

function formatMisses(sample, empty = '—') {
  return sample?.periodic_tasks ? `${sample.periodic_misses} / ${sample.periodic_tasks} 次` : empty
}

function formatChange({ baseline_p95_ms: baseline, foreground_p95_ms: current }) {
  if (!baseline || current == null) return '—'
  const percent = Math.round((current / baseline - 1) * 1000) / 10
  return `${percent > 0 ? '+' : ''}${percent}%`
}

function clearProposal() {
  lastPreview.value = null
  previewError.value = ''
}

function analyzeIntent() {
  if (canAnalyze.value) action('preview', { intent: intentText.value.trim() })
}

function runTrial() {
  if (canTrial.value && connected.value && !busy.value) {
    action('trial', { analysis_id: proposal.value.analysis_id })
  }
}

async function request(path, body) {
  const response = await fetch(`/api/experiment${path}`, body === undefined ? undefined : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (response.status === 204) return null
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new Error(typeof data?.detail === 'string' ? data.detail : `请求失败（${response.status}）`)
  }
  return response.json()
}

function update(snapshot) {
  const previous = experiment.value
  if (!snapshot && previous) {
    summary.value = {
      periodic_interval_seconds: previous.periodic_interval_seconds,
      periodic_deadline_ms: previous.periodic_deadline_ms,
      comparison: {
        baseline: previous.comparison?.baseline ?? { foreground_p95_ms: previous.baseline_p95_ms },
        pressure: previous.comparison?.pressure ?? history.findLast(point => point.phase === 'pressure' && point.foreground_p95_ms != null),
        recovery: previous.comparison?.recovery ?? history.findLast(point => point.phase === 'recovery' && point.foreground_p95_ms != null),
      },
      preview: lastPreview.value,
      trial: previous.trial?.status === 'running' ? null : previous.trial,
    }
    lastPreview.value = null
  } else if (snapshot && snapshot.id !== previous?.id) {
    history.length = 0
    summary.value = null
    lastPreview.value = null
    previewError.value = ''
  } else if (snapshot && (snapshot.phase === 'pressure' && previous.phase === 'idle' || snapshot.baseline_p95_ms !== previous.baseline_p95_ms)) {
    lastPreview.value = null
  }
  if (!snapshot && !previous) return
  if (snapshot && !history.some(point => point.observed_at === snapshot.observed_at)) {
    history.push({ ...snapshot, phaseChanged: snapshot.phase !== previous?.phase })
    if (history.length > 120) history.shift()
  }
  experiment.value = snapshot
  updateChart()
}

function updateChart() {
  chart?.setOption({
    series: [
      {
        data: history.map(point => [point.observed_at, point.foreground_p95_ms]),
        markLine: {
          symbol: 'none', label: { formatter: '{b}' },
          data: history.filter(point => point.phaseChanged && phaseMarkers[point.phase]).map(point => ({
            name: phaseMarkers[point.phase], xAxis: point.phase_started_at ?? point.observed_at,
          })),
        },
      },
      { data: history.map(point => [point.observed_at, point.background_tasks_per_second]) },
    ],
  })
}

async function poll() {
  if (busy.value || polling) return
  polling = true
  const currentRevision = revision
  try {
    const result = await request('')
    if (currentRevision !== revision) return
    update(result)
    connected.value = true
  } catch {
    if (currentRevision === revision) connected.value = false
  } finally {
    polling = false
  }
}

async function action(name, body = {}) {
  revision += 1
  busy.value = name
  const actionError = name === 'preview' ? previewError : error
  actionError.value = ''
  if (name === 'preview') lastPreview.value = null
  try {
    if (name === 'pressure' && experiment.value?.baseline_p95_ms == null) {
      update(await request('/baseline', {}))
    }
    const result = await request(`/${name}`, body)
    connected.value = true
    if (name === 'preview') {
      if (result.evidence.id === experiment.value?.id && body.intent === intentText.value.trim()) lastPreview.value = result
    } else {
      update(result)
      await nextTick()
      if (name === 'trial') trialTitle.value?.focus()
      else workflowTitle.value?.focus({ preventScroll: true })
    }
  } catch (cause) {
    actionError.value = cause instanceof TypeError ? '无法连接实验服务，请稍后重试。' : cause.message
  } finally {
    busy.value = ''
  }
}

function resizeChart() {
  if (!timeline.value.clientWidth) return
  if (chart) {
    chart.resize()
    return
  }
  chart = init(timeline.value)
  chart.setOption({
    color: ['#087d69', '#435bd0'],
    tooltip: { trigger: 'axis' },
    legend: { bottom: 4 },
    grid: { top: 40, bottom: 65, left: 60, right: 70 },
    xAxis: { type: 'time' },
    yAxis: [{ type: 'value', name: '毫秒' }, { type: 'value', name: '任务/秒' }],
    series: [
      { name: '前台 P95 延迟', type: 'line', yAxisIndex: 0, showSymbol: false },
      { name: '后台吞吐量', type: 'line', yAxisIndex: 1, showSymbol: false, lineStyle: { type: 'dashed' } },
    ],
  })
  updateChart()
}

onMounted(() => {
  observer = new ResizeObserver(resizeChart)
  observer.observe(timeline.value)
  poll()
  timer = setInterval(poll, 1000)
})

onUnmounted(() => {
  clearInterval(timer)
  observer?.disconnect()
  chart?.dispose()
})
</script>

<template>
  <main>
    <header>
      <div>
        <h1>SysPilot 实验看板</h1>
        <p>观察前台动画、后台批处理和定时任务如何争用 CPU。</p>
      </div>
      <span class="status" :class="{ online: connected }">{{ connected ? '实验服务已连接' : '实验服务未连接' }}</span>
    </header>

    <section class="panel workflow" aria-labelledby="workflow-title">
      <h2 id="workflow-title" ref="workflowTitle" tabindex="-1" aria-live="polite">{{ stage }}</h2>
      <p>{{ stageHint }}</p>
      <div v-if="sampling" class="sampling">
        <progress :value="sampledSeconds" :max="experiment.window_seconds" aria-label="当前阶段采样进度"></progress>
        <span>{{ sampledSeconds }} / {{ experiment.window_seconds }} 秒</span>
      </div>
      <form v-if="showIntent" class="intent-form" @submit.prevent="analyzeIntent">
        <label for="scheduling-intent">调度意图</label>
        <div class="intent-entry">
          <input id="scheduling-intent" v-model="intentText" type="text" maxlength="300"
            placeholder="例如 保存必须准时，界面尽量流畅" :disabled="busy || trialRunning" @input="clearProposal">
          <button type="submit" :disabled="!canAnalyze">分析意图</button>
        </div>
      </form>
      <div class="controls">
        <template v-if="!experiment">
          <button class="secondary" :disabled="busy || !connected" @click="action('start')">启动模拟</button>
        </template>
        <template v-else>
          <template v-if="!requiredTaskExited">
            <template v-if="experiment.phase === 'idle'">
              <button class="secondary" :disabled="busy || !connected || !samplesReady || trialRunning"
                @click="action('pressure', { workers: pressureWorkers })">开始施压</button>
            </template>
            <template v-else-if="experiment.phase === 'pressure'">
              <button class="quiet" :disabled="busy || !connected" @click="action('release')">解除压力</button>
            </template>
          </template>
          <button :class="{ quiet: !requiredTaskExited && experiment.phase !== 'recovery' }"
            :disabled="busy || !connected" @click="action('stop')">结束实验</button>
        </template>
      </div>
      <p v-if="busy && busy !== 'preview'" role="status">{{ pending[busy] }}</p>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
      <details v-if="experiment?.phase === 'idle' && !requiredTaskExited" class="more">
        <summary>压力设置</summary>
        <label>后台负载
          <select v-model="pressureWorkers" :disabled="busy || !connected">
            <option :value="6">高压（6 个进程）</option>
            <option :value="3">标准（3 个进程）</option>
          </select>
        </label>
      </details>
    </section>

    <section v-show="experiment || summary || proposal || busy === 'preview' || previewError" class="panel" aria-labelledby="metrics-title">
      <h2 id="metrics-title">{{ summary ? '本轮结果' : experiment ? '实验指标' : '系统观察' }}</h2>
      <dl v-if="experiment" class="metrics">
        <div class="foreground-metric" :style="{ '--response-color': experiment.foreground_response?.color }">
          <dt>前台延迟（P95）</dt>
          <dd>{{ formatMetric(experiment.foreground_p95_ms, 'ms', '采样中') }}</dd>
          <span v-if="experiment.foreground_response && experiment.foreground_p95_ms != null" class="response-label"
            title="按本轮无压力基线评估，延迟持续变化时才换色">{{ experiment.foreground_response.label }}</span>
        </div>
        <div><dt>后台吞吐量</dt><dd>{{ formatMetric(experiment.background_tasks_per_second, '任务/秒', '采样中') }}</dd></div>
        <div><dt>定时任务超时</dt><dd :class="{ missed: experiment.periodic_misses > 0 }">{{ formatMisses(experiment, '采样中') }}</dd></div>
      </dl>
      <section v-if="proposal || busy === 'preview' || previewError"
        class="strategy" aria-labelledby="strategy-title">
        <div class="strategy-header">
          <h3 id="strategy-title">Agent 分析</h3>
          <span v-if="proposal" class="note">{{ agents[proposal.engine] }}</span>
        </div>
        <p v-if="previewError" role="alert" class="error">{{ previewError }}</p>
        <div role="status" aria-atomic="true" class="strategy-result">
          <p v-if="busy === 'preview'" class="note">{{ pending.preview }}</p>
          <template v-else-if="proposal">
            <p v-if="proposal.intent?.summary" class="strategy-decision"><strong>理解为</strong> {{ proposal.intent.summary }}</p>
            <p v-if="proposal.clarification">{{ proposal.clarification }}</p>
            <template v-else>
              <p v-if="proposal.evidence.phase !== 'system'" class="strategy-decision"><strong>{{ decisions[proposal.decision] }}</strong></p>
              <p v-if="priorityChanges">{{ proposal.targets[0].role === 'periodic' ? '定时任务' : `${proposal.targets.length} 个后台进程` }} · {{ priorityChanges }}</p>
              <p class="note">{{ proposal.reason }}</p>
            </template>
            <p v-if="proposal.ai_status" class="note">{{ proposal.ai_status }}</p>
            <p v-if="!proposal.clarification && proposal.evidence.phase === 'system'" class="note">
              CPU {{ formatMetric(proposal.evidence.system_cpu_percent, '%') }} · 内存 {{ formatMetric(proposal.evidence.system_memory_percent, '%') }} ·
              {{ proposal.evidence.busy_cores }} / {{ proposal.evidence.logical_cpus }} 个核心负载达到 85%。
            </p>
            <p v-else-if="!proposal.clarification" class="note">
              分析时，前台 P95 {{ formatMetric(proposal.evidence.foreground_p95_ms, 'ms') }}（较基线 {{ formatChange(proposal.evidence) }}），
              后台 {{ formatMetric(proposal.evidence.background_tasks_per_second, '任务/秒') }}，定时任务超时 {{ formatMisses(proposal.evidence) }}。
            </p>
          </template>
        </div>
        <div v-if="canTrial" class="strategy-options">
          <button :disabled="busy || !connected" @click="runTrial">试跑策略</button>
        </div>
      </section>
      <section v-if="trial" class="comparison" aria-labelledby="trial-title">
        <h3 id="trial-title" ref="trialTitle" tabindex="-1">策略试跑</h3>
        <p v-if="trialRunning" role="status">正在采样，约 5 秒后恢复优先级。</p>
        <p v-else-if="trial.report" role="status" class="trial-verdict">{{ trial.report.summary }}</p>
        <p v-else-if="trial.restored" role="status">{{ restoredTrialMessages[trial.status] }}</p>
        <p v-if="trial.intent?.summary && trial.analysis_id !== proposal?.analysis_id" class="note">
          试跑目标 · {{ trial.intent.summary }}
        </p>
        <ul v-if="trial.actions?.length" class="trial-actions note" aria-label="已应用的优先级调整">
          <li v-for="item in trial.actions" :key="`${item.role}-${item.before}-${item.after}`">
            {{ item.role === 'periodic' ? '定时任务' : `${item.count} 个后台进程` }} · {{ priorityLabels[item.before] ?? item.before }} → {{ priorityLabels[item.after] ?? item.after }}
          </li>
        </ul>
        <p v-if="!trialRunning && trial.restored === false" role="alert" class="error">部分优先级未恢复。请结束实验清理负载。</p>
        <p v-if="!trialRunning && trial.restored && trial.report" class="note">已恢复优先级。</p>
        <details v-if="trial.after || trial.report?.checks?.length" class="more">
          <summary>验证详情</summary>
          <ul v-if="trial.report?.checks?.length" class="trial-checks">
            <li v-for="check in trial.report.checks" :key="check.label">
              {{ check.label }} · {{ checkLabels[check.status] }}
            </li>
          </ul>
          <div v-if="trial.after" class="table-scroll">
            <table aria-labelledby="trial-title">
              <thead><tr><th>指标</th><th>调整前</th><th>调整后</th></tr></thead>
              <tbody>
                <tr><th scope="row">前台 P95</th><td>{{ formatMetric(trial.before.foreground_p95_ms, 'ms') }}</td><td>{{ formatMetric(trial.after.foreground_p95_ms, 'ms') }}</td></tr>
                <tr><th scope="row">后台吞吐量</th><td>{{ formatMetric(trial.before.background_tasks_per_second, '任务/秒') }}</td><td>{{ formatMetric(trial.after.background_tasks_per_second, '任务/秒') }}</td></tr>
                <tr><th scope="row">定时任务超时</th><td>{{ formatMisses(trial.before) }}</td><td>{{ formatMisses(trial.after) }}</td></tr>
              </tbody>
            </table>
          </div>
        </details>
      </section>
      <section v-if="comparison" class="comparison" aria-labelledby="comparison-title">
        <h3 id="comparison-title">三阶段对照</h3>
        <div class="table-scroll">
          <table aria-labelledby="comparison-title">
            <thead>
              <tr><th>阶段</th><th>前台 P95</th><th>后台吞吐量</th><th>定时任务超时</th></tr>
            </thead>
            <tbody>
              <tr v-for="(label, key) in comparisonStages" :key="key">
                <th scope="row">{{ label }}</th>
                <td>{{ formatMetric(comparison[key]?.foreground_p95_ms, 'ms', '—') }}</td>
                <td>{{ formatMetric(comparison[key]?.background_tasks_per_second, '任务/秒', '—') }}</td>
                <td :class="{ missed: comparison[key]?.periodic_misses > 0 }">{{ formatMisses(comparison[key]) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="metricsSource?.periodic_deadline_ms" class="note">
          定时任务每 {{ metricsSource.periodic_interval_seconds }} 秒触发一次，截止时间为 {{ metricsSource.periodic_deadline_ms }} ms。数值为超时次数 / 已到期次数。
        </p>
      </section>
      <p v-if="summary?.preview" class="summary-preview">
        最近预览 · {{ decisions[summary.preview.decision] }}。{{ summary.preview.clarification || summary.preview.reason }}
      </p>
      <details v-show="experiment || summary" class="more">
        <summary>趋势详情</summary>
        <p v-if="experiment && experiment.foreground_p95_ms != null" class="note">
          前台完成速率 {{ formatMetric(experiment.foreground_tasks_per_second, '任务/秒') }}。P95 表示约 95% 的任务在该耗时以内完成。
        </p>
        <div ref="timeline" class="timeline" role="img" aria-label="前台 P95 延迟与后台吞吐量时间线，当前数值及基线对比见上方指标。"></div>
      </details>
    </section>

    <details v-if="experiment" class="panel more">
      <summary>进程详情</summary>
      <div class="table-scroll">
        <table>
          <thead><tr><th>角色</th><th>名称</th><th>PID</th><th>创建时间</th><th>逻辑核心</th><th>CPU</th><th>原始优先级</th><th>读回优先级</th><th>建议</th><th>状态</th></tr></thead>
          <tbody>
            <tr v-for="row in experiment.processes" :key="`${row.pid}-${row.created_at}`"
              :class="{ target: row.running && targets.get(row.pid)?.created_at === row.created_at }">
              <td>{{ processRoles[row.role] ?? row.role }}</td><td>{{ row.name }}</td><td>{{ row.pid }}</td>
              <td>{{ new Date(row.created_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 3 }) }}</td><td>{{ row.core }}</td>
              <td>{{ row.cpu_percent == null ? '—' : `${row.cpu_percent.toFixed(1)}%` }}</td>
              <td>{{ row.original_priority }}</td><td>{{ row.priority ?? '—' }}</td>
              <td>{{ row.running && targets.get(row.pid)?.created_at === row.created_at ? targets.get(row.pid).suggested_priority : '—' }}</td>
              <td>{{ row.running ? '运行中' : '已退出' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="note">进程 CPU 占用按单核满载 100% 显示。</p>
    </details>
  </main>
</template>

<style>
:root { font-family: system-ui, 'Microsoft YaHei', sans-serif; color: #192433; background: #f1f5f5; }
body { margin: 0; }
main { width: min(1120px, calc(100% - 40px)); margin: 36px auto; }
header { display: flex; justify-content: space-between; align-items: start; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }
h1 { margin: 0; font-size: clamp(1.65rem, 4vw, 2.35rem); }
h2 { margin: 0 0 14px; font-size: 1.15rem; }
h3 { margin: 0; font-size: 1.05rem; }
p { color: #4b596b; margin: 8px 0; }
.status { border-radius: 18px; padding: 7px 12px; background: #eceff2; color: #4b596b; }
.status.online { background: #d9f4eb; color: #075f51; }
.workflow h2 { margin-bottom: 6px; }
.intent-form { margin-top: 14px; }
.intent-form label { display: block; margin-bottom: 6px; font-weight: 600; }
.intent-entry { display: flex; flex-wrap: wrap; gap: 8px; }
.intent-entry input { flex: 1 1 18rem; min-width: 0; }
.controls { margin-top: 14px; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
button, select, input { box-sizing: border-box; font: inherit; min-height: 40px; padding: 8px 12px; border: 1px solid #cbd5df; border-radius: 7px; }
button { background: #087565; color: white; border-color: #087565; cursor: pointer; }
button.secondary, select, input { background: #fff; color: #253244; border-color: #cbd5df; }
button.quiet:enabled { background: transparent; border-color: transparent; color: #4b596b; text-decoration: underline; text-underline-offset: 3px; }
button:disabled, select:disabled, input:disabled { background: #edf1f2; color: #4b596b; border-color: #dce5e7; cursor: default; }
:focus-visible { outline: 2px solid #435bd0; outline-offset: 3px; }
.sampling { display: flex; align-items: center; gap: 10px; margin-top: 12px; color: #4b596b; font-variant-numeric: tabular-nums; }
.sampling progress { width: min(14rem, 60%); accent-color: #087565; }
.error { color: #a91b38; }
.panel { margin-bottom: 16px; padding: 20px; border: 1px solid #dce5e7; border-radius: 12px; background: white; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 155px), 1fr)); gap: 10px; margin: 0; }
.metrics div { display: grid; align-content: start; gap: 6px; padding: 13px; border-radius: 8px; background: #f3f7f7; }
.metrics dt, .note { font-size: .87rem; color: #4b596b; }
.metrics dd { margin: 0; font-size: 1.15rem; font-weight: 700; font-variant-numeric: tabular-nums; }
.metrics .foreground-metric { border-inline-start: 4px solid var(--response-color, #dce5e7); transition: border-color .2s ease; }
.response-label { display: flex; align-items: center; gap: 6px; color: #4b596b; font-size: .87rem; }
.response-label::before { content: ''; width: .65rem; height: .65rem; border-radius: 50%; background: var(--response-color); transition: background .2s ease; }
@media (prefers-reduced-motion: reduce) {
  .metrics .foreground-metric, .response-label::before { transition: none; }
}
.comparison { margin-top: 16px; }
.comparison tbody th { font-weight: 600; }
.comparison td { font-variant-numeric: tabular-nums; }
.missed { color: #a91b38; font-weight: 700; }
.more { margin-top: 12px; }
.more > summary { color: #4b596b; cursor: pointer; font-weight: 600; }
.more > label { display: flex; align-items: center; gap: 8px; margin-top: 8px; }
.strategy { margin-top: 14px; padding: 14px; border: 1px solid #dce5e7; border-radius: 8px; background: #f7faf9; }
.strategy-header { display: flex; align-items: baseline; gap: 10px; }
.strategy-options { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; }
.strategy-result p { margin-bottom: 0; }
.strategy-decision strong { color: #192433; }
.trial-verdict { color: #192433; font-weight: 600; }
.trial-actions, .trial-checks { margin: 8px 0; padding-inline-start: 1.4rem; }
.summary-preview { margin-top: 12px; }
.timeline { height: 315px; margin-top: 12px; }
.table-scroll { overflow: auto; }
table { width: 100%; border-collapse: collapse; white-space: nowrap; }
th, td { text-align: left; padding: 9px; border-bottom: 1px solid #e5ebec; }
th { color: #435266; font-size: .85rem; }
.target { background: #e5f7ee; }
@media (max-width: 560px) {
  main { width: calc(100% - 24px); margin: 20px auto; }
  .panel { padding: 14px; }
  .timeline { height: 260px; }
}
</style>
