<script setup>
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import { init, use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import ExperimentHistory from './components/ExperimentHistory.vue'
import DecisionFlow from './components/DecisionFlow.vue'
import ProcessSpace from './components/ProcessSpace.vue'

use([LineChart, GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, CanvasRenderer])

const archivePanel = ref(null)
const archiveRevision = ref(0)
const experiment = ref(null)
const processSnapshot = ref(null)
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

const intentPresets = [
  '保存必须准时，界面尽量流畅',
  '优先保证前台动画流畅，降低后台影响',
  '尽量提高后台批处理吞吐量',
]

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
  auto: '正在启动单核自动对照…', start: '正在启动实验…', pressure: '正在启动后台压力…',
  release: '正在解除后台压力…', preview: 'Agent 正在分析…', trial: '正在应用试跑策略…', stop: '正在停止负载…',
}
const agents = { deepseek: 'DeepSeek', langgraph: 'LangGraph 本地规则', rules: '本地规则' }
const comparisonStages = { baseline: '无压力基线', pressure: '后台施压', recovery: '解除压力后' }
const autoStages = { idle: '无压力参考', pressure: '竞争基线', adjusted: '调度后', rollback: '同压力回滚后' }
const automatic = computed(() => experiment.value?.auto ?? summary.value?.auto)
const phaseMarkers = { adjusted: '降低优先级', rollback: '恢复优先级', pressure: '开始施压', recovery: '解除压力' }
const processRoles = { foreground: '前台动画', background: '后台批处理', periodic: '定时任务' }

const memory = computed(() => lastPreview.value?.memory ?? (lastPreview.value ? null : automatic.value?.memory))
const proposal = computed(() => lastPreview.value)
const trial = computed(() => automatic.value ? null : experiment.value?.trial ?? summary.value?.trial)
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
const showIntent = computed(() => !experiment.value?.auto && !requiredTaskExited.value && experiment.value?.phase !== 'recovery')
const canAnalyze = computed(() => showIntent.value && connected.value && !busy.value && !trialRunning.value
  && Boolean(intentText.value.trim()) && (experiment.value?.phase !== 'pressure' || samplesReady.value))
const sampledSeconds = computed(() => {
  const { observed_at, window_started_at, window_seconds } = experiment.value
  const seconds = (Date.parse(observed_at) - Date.parse(window_started_at)) / 1000
  return Math.max(0, Math.min(window_seconds, Math.floor(seconds)))
})

const currentStepIndex = computed(() => {
  if (!experiment.value) return 0
  if (experiment.value.phase === 'idle') return 1
  if (['pressure', 'adjusted', 'kept'].includes(experiment.value.phase)) return 2
  return 3
})

const stage = computed(() => {
  const round = experiment.value
  if (!round) return summary.value ? '本轮实验已结束' : 'CPU 调度分析'
  if (round.auto) return '前台优先 · 自动对照'
  if (requiredTaskExited.value) return '实验任务已退出'
  if (round.phase === 'idle') {
    return samplesReady.value ? '基线采样完成' : '正在采集基线'
  }
  if (round.phase === 'recovery') return round.foreground_p95_ms == null ? '正在采集恢复数据' : '三阶段对照已完成'
  return samplesReady.value ? '后台施压中' : '正在采集施压数据'
})

const stageHint = computed(() => {
  const round = experiment.value
  if (!connected.value) return '等待实验服务连接。请确认启动脚本仍在运行。'
  if (round?.auto) return round.auto.message
  if (!round) {
    if (!summary.value) return '可直接观察下方本机实时进程空间，或输入一句话分析负载、启动模拟验证调度策略。'
    return '负载已停止，下方保留本轮实验结果。'
  }
  if (requiredTaskExited.value) return '前台动画或定时任务已退出，请结束本轮后重新开始。'
  if (round.phase === 'idle') return samplesReady.value
    ? `基线已就绪。点击「开始施压」将启动 ${pressureWorkers.value} 个后台进程制造 CPU 争用。`
    : '正在等待前台动画和定时任务的基线采样数据…'
  if (round.phase === 'pressure') return samplesReady.value
    ? '输入或选择下方调度意图，让 Agent 分析并给出优先级调度策略。'
    : '正在采集高压状态下的指标，完成后即可调用 Agent。'
  return sampling.value ? '后台批处理已停止，正在采集恢复数据…' : '已解除压力，可查看三阶段对照与指标恢复情况。'
})

function applyPreset(text) {
  intentText.value = text
  clearProposal()
}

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

async function fetchProcesses() {
  try {
    const res = await fetch('/api/processes')
    processSnapshot.value = res.ok ? await res.json() : null
  } catch {
    processSnapshot.value = null
  }
}

function confirmAuto() {
  if (window.confirm('仅使用 1 个逻辑核心、2 个后台进程，施压最多 15 秒。若前台 P95 升高至少 20%，允许将这两个进程从普通降为低于普通。改善至少 20% 且吞吐损失不超过 15% 时保留 2 秒，否则立即恢复。随后同压力复测并停止。是否开始？')) {
    action('auto')
  }
}

async function finishedAuto(snapshot) {
  const round = experiment.value
  if (snapshot || !round?.auto) return null
  const report = await request('/auto-result', {})
  return report?.id === round.id ? report : { ...round.auto, message: '实验已结束，未取得最终结果。' }
}

function update(snapshot, report = null) {
  const previous = experiment.value
  if ((!snapshot && previous) || (snapshot?.trial?.saved && snapshot.trial.analysis_id !== previous?.trial?.analysis_id)
    || (snapshot?.trial?.saved && !previous?.trial?.saved)) archiveRevision.value++
  if (!snapshot && previous) {
    summary.value = {
      auto: report,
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
    const [result] = await Promise.all([request(''), fetchProcesses()])
    if (currentRevision !== revision) return
    const report = await finishedAuto(result)
    if (currentRevision !== revision) return
    update(result, report)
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
      update(result, await finishedAuto(result))
      await fetchProcesses()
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
  if (!timeline.value?.clientWidth) return
  if (chart) {
    chart.resize()
    return
  }
  chart = init(timeline.value)
  chart.setOption({
    color: ['#0d9488', '#3b82f6'],
    tooltip: { trigger: 'axis' },
    legend: { bottom: 4 },
    grid: { top: 40, bottom: 65, left: 60, right: 70 },
    xAxis: { type: 'time' },
    yAxis: [{ type: 'value', name: '毫秒' }, { type: 'value', name: '任务/秒' }],
    series: [
      { name: '前台 P95 延迟', type: 'line', yAxisIndex: 0, showSymbol: false, smooth: true },
      { name: '后台吞吐量', type: 'line', yAxisIndex: 1, showSymbol: false, smooth: true, lineStyle: { type: 'dashed' } },
    ],
  })
  updateChart()
}

onMounted(() => {
  observer = new ResizeObserver(resizeChart)
  if (timeline.value) observer.observe(timeline.value)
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
    <header class="top-header">
      <div>
        <div class="brand-row">
          <h1>SysPilot</h1>
          <span class="brand-tag">CPU 争用与进程可视化看板</span>
        </div>
        <p class="subtitle">实时洞察本机高占用进程，直观对比前台动画、后台批处理与定时任务的调度效果。</p>
      </div>
      <span class="status" :class="{ online: connected }">
        <span class="status-dot"></span>
        {{ connected ? '实验服务已连接' : '实验服务未连接' }}
      </span>
    </header>

    <!-- Main Process Space Visualization -->
    <ProcessSpace
      :process-snapshot="processSnapshot"
      :experiment="experiment"
      :proposal="proposal"
      :trial="trial"
      :connected="connected"
    />

    <!-- Workflow & Intent Control Card -->
    <section class="panel workflow" aria-labelledby="workflow-title">
      <div class="workflow-top">
        <div>
          <h2 id="workflow-title" ref="workflowTitle" tabindex="-1" aria-live="polite">{{ stage }}</h2>
          <p class="stage-hint">{{ stageHint }}</p>
        </div>
        <ol class="stepper" aria-label="实验流程">
          <li :class="{ done: currentStepIndex > 0, current: currentStepIndex === 0 }">1. 实时观察</li>
          <li :class="{ done: currentStepIndex > 1, current: currentStepIndex === 1 }">2. 基线采样</li>
          <li :class="{ done: currentStepIndex > 2, current: currentStepIndex === 2 }">3. 施压调度</li>
          <li :class="{ current: currentStepIndex === 3 }">4. 恢复对照</li>
        </ol>
      </div>

      <div v-if="sampling" class="sampling">
        <progress :value="sampledSeconds" :max="experiment.window_seconds" aria-label="当前阶段采样进度"></progress>
        <span>采样进度 {{ sampledSeconds }} / {{ experiment.window_seconds }} 秒</span>
      </div>

      <form v-if="showIntent" class="intent-form" @submit.prevent="analyzeIntent">
        <label for="scheduling-intent">告诉 Agent 你的调度意图</label>
        <div class="intent-entry">
          <input
            id="scheduling-intent"
            v-model="intentText"
            type="text"
            maxlength="300"
            placeholder="例如：保存必须准时，界面尽量流畅"
            :disabled="Boolean(busy) || trialRunning"
            @input="clearProposal"
          >
          <button type="submit" :disabled="!canAnalyze">分析意图</button>
        </div>
        <div class="intent-presets" aria-label="常用调度意图快捷填入">
          <span class="preset-label">试试：</span>
          <button
            v-for="preset in intentPresets"
            :key="preset"
            type="button"
            class="preset-chip"
            :disabled="Boolean(busy) || trialRunning"
            @click="applyPreset(preset)"
          >
            {{ preset }}
          </button>
        </div>
      </form>

      <div class="controls">
        <template v-if="!experiment">
          <button :disabled="Boolean(busy) || !connected" @click="confirmAuto">一键自动对照（单核）</button>
          <button class="secondary" :disabled="Boolean(busy) || !connected" @click="action('start')">启动模拟实验</button>
        </template>
        <template v-else>
          <template v-if="!experiment.auto && !requiredTaskExited">
            <template v-if="experiment.phase === 'idle'">
              <button
                class="primary-alt"
                :disabled="Boolean(busy) || !connected || !samplesReady || trialRunning"
                @click="action('pressure', { workers: pressureWorkers })"
              >
                开始后台施压（{{ pressureWorkers }} 进程）
              </button>
            </template>
            <template v-else-if="experiment.phase === 'pressure'">
              <button class="secondary" :disabled="Boolean(busy) || !connected" @click="action('release')">解除后台压力</button>
            </template>
          </template>
          <button
            class="quiet"
            :disabled="Boolean(busy) || !connected"
            @click="action('stop')"
          >
            {{ experiment.auto ? '紧急停止并恢复' : '结束实验' }}
          </button>
        </template>

        <details v-if="!experiment?.auto && experiment?.phase === 'idle' && !requiredTaskExited" class="pressure-setting">
          <summary>压力设置</summary>
          <label>后台负载
            <select v-model="pressureWorkers" :disabled="Boolean(busy) || !connected">
              <option :value="6">高压（6 个进程）</option>
              <option :value="3">标准（3 个进程）</option>
            </select>
          </label>
        </details>
      </div>

      <p v-if="busy && busy !== 'preview'" role="status" class="busy-msg">{{ pending[busy] }}</p>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
    </section>

    <DecisionFlow
      :round="experiment"
      :auto="proposal || busy === 'preview' || previewError ? null : automatic"
      :plan="proposal ?? (!previewError && !busy ? summary?.preview : null)"
      :trial="trial"
      :busy="busy"
      :error="previewError || error"
      :connected="connected"
      :engines="agents"
      :priorities="priorityLabels"
      :decisions="decisions"
    />

    <section v-if="memory" class="panel" aria-label="策略记忆">
      <h2>策略记忆 · 相似实验</h2>
      <p v-if="memory.count">
        {{ memory.count }} 次相似试验中有 {{ memory.passed }} 次达标。
        前台 P95 改善中位数 {{ memory.gain.toFixed(1) }}%，后台吞吐损失中位数 {{ memory.loss.toFixed(1) }}%。
      </p>
      <p>{{ memory.message }}</p>
      <p class="note">从最近 100 条记录中匹配相同模式、目标、动作、后台进程数和窗口，调整前 P95 与吞吐量各相差不超过 25%。仅供参考。</p>
      <a v-if="memory.reference" href="#experiment-history" @click="archivePanel.search(memory.reference)">查看最近匹配实验 · {{ memory.reference.slice(0, 8) }}</a>
    </section>
    <p v-if="automatic?.saved === false || trial?.saved === false" role="alert" class="error">本轮记录写入失败，请检查本地存储空间和权限。</p>

    <!-- Metrics, Agent Analysis, Trial & Comparison -->
    <section v-show="experiment || summary || proposal || busy === 'preview' || previewError" class="panel" aria-labelledby="metrics-title">
      <h2 id="metrics-title">{{ summary ? '本轮实验结果' : experiment ? '实时实验指标' : '系统观察分析' }}</h2>

      <dl v-if="experiment" class="metrics">
        <div class="foreground-metric" :style="{ '--response-color': experiment.foreground_response?.color }">
          <dt>前台延迟（P95）</dt>
          <dd>{{ formatMetric(experiment.foreground_p95_ms, 'ms', '采样中') }}</dd>
          <span
            v-if="experiment.foreground_response && experiment.foreground_p95_ms != null"
            class="response-label"
            title="按本轮无压力基线评估，延迟持续变化时才换色"
          >
            {{ experiment.foreground_response.label }}
          </span>
        </div>
        <div>
          <dt>后台吞吐量</dt>
          <dd>{{ formatMetric(experiment.background_tasks_per_second, '任务/秒', '采样中') }}</dd>
        </div>
        <div>
          <dt>定时任务超时</dt>
          <dd :class="{ missed: experiment.periodic_misses > 0 }">{{ formatMisses(experiment, '采样中') }}</dd>
        </div>
      </dl>

      <section v-if="proposal || busy === 'preview' || previewError" class="strategy" aria-labelledby="strategy-title">
        <div class="strategy-header">
          <h3 id="strategy-title">Agent 调度分析</h3>
          <span v-if="proposal" class="engine-badge">{{ agents[proposal.engine] }}</span>
        </div>
        <p v-if="previewError" role="alert" class="error">{{ previewError }}</p>
        <div role="status" aria-atomic="true" class="strategy-result">
          <p v-if="busy === 'preview'" class="note">{{ pending.preview }}</p>
          <template v-else-if="proposal">
            <p v-if="proposal.intent?.summary" class="strategy-decision"><strong>意图理解：</strong>{{ proposal.intent.summary }}</p>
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
              分析时：前台 P95 {{ formatMetric(proposal.evidence.foreground_p95_ms, 'ms') }}（较基线 {{ formatChange(proposal.evidence) }}），
              后台 {{ formatMetric(proposal.evidence.background_tasks_per_second, '任务/秒') }}，定时任务超时 {{ formatMisses(proposal.evidence) }}。
            </p>
          </template>
        </div>
        <div v-if="canTrial" class="strategy-options">
          <button :disabled="Boolean(busy) || !connected" @click="runTrial">试跑该策略</button>
        </div>
      </section>

      <section v-if="trial" class="comparison" aria-labelledby="trial-title">
        <h3 id="trial-title" ref="trialTitle" tabindex="-1">策略试跑结果</h3>
        <p v-if="trialRunning" role="status">正在采样验证，约 5 秒后自动恢复优先级…</p>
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
        <p v-if="!trialRunning && trial.restored === false" role="alert" class="error">部分优先级未恢复，请结束实验清理负载。</p>
        <p v-if="!trialRunning && trial.restored && trial.report" class="note">已自动恢复原始优先级。</p>
        <details v-if="trial.after || trial.report?.checks?.length" class="more">
          <summary>查看验证详情</summary>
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
        <h3 id="comparison-title">{{ automatic ? '前台优先 · 同压力对照' : '三阶段对照' }}</h3>
        <template v-if="automatic">
          <p role="status">{{ automatic.message }}</p>
          <p v-if="automatic.pids" class="note">后台 PID {{ automatic.pids.join('、') }} · 普通 → 低于普通</p>
          <p v-if="automatic.verdict" class="trial-verdict">
            前台 P95 改善 {{ automatic.verdict.gain == null ? '无法计算' : automatic.verdict.gain.toFixed(2) + '%' }} ·
            后台吞吐损失 {{ automatic.verdict.loss == null ? '无法计算' : automatic.verdict.loss.toFixed(2) + '%' }}。
            {{ automatic.verdict.reason }}
          </p>
          <p class="note">每阶段采样 3 秒。竞争和调度阶段前台样本各需至少 20 个。以竞争基线为准，改善 ≥ 20% 且损失 ≤ 15% 才短时保留。负损失表示吞吐量提高。</p>
        </template>
        <div class="table-scroll">
          <table aria-labelledby="comparison-title">
            <thead>
              <tr><th>阶段</th><th v-if="automatic">前台样本</th><th>前台 P95</th><th>后台吞吐量</th><th>定时任务超时</th></tr>
            </thead>
            <tbody>
              <tr v-for="(label, key) in (automatic ? autoStages : comparisonStages)" :key="key">
                <th scope="row">{{ label }}</th>
                <td v-if="automatic">{{ automatic.samples[key]?.foreground_samples ?? '—' }}</td>
                <td>{{ formatMetric((automatic?.samples ?? comparison)[key]?.foreground_p95_ms, 'ms', '—') }}</td>
                <td>{{ formatMetric((automatic?.samples ?? comparison)[key]?.background_tasks_per_second, '任务/秒', '—') }}</td>
                <td :class="{ missed: (automatic?.samples ?? comparison)[key]?.periodic_misses > 0 }">{{ formatMisses((automatic?.samples ?? comparison)[key]) }}</td>
              </tr>
            </tbody>
          </table>
        </div>
        <p v-if="metricsSource?.periodic_deadline_ms" class="note">
          定时任务每 {{ metricsSource.periodic_interval_seconds }} 秒触发一次，截止时间为 {{ metricsSource.periodic_deadline_ms }} ms。数值为「超时次数 / 已到期次数」。
        </p>
      </section>

      <p v-if="summary?.preview" class="summary-preview">
        最近预览 · {{ decisions[summary.preview.decision] }}。{{ summary.preview.clarification || summary.preview.reason }}
      </p>

      <details v-show="experiment || summary" class="more">
        <summary>指标趋势图</summary>
        <p v-if="experiment && experiment.foreground_p95_ms != null" class="note">
          前台完成速率 {{ formatMetric(experiment.foreground_tasks_per_second, '任务/秒') }}。P95 表示约 95% 的任务在该耗时以内完成。
        </p>
        <div ref="timeline" class="timeline" role="img" aria-label="前台 P95 延迟与后台吞吐量时间线"></div>
      </details>
    </section>

    <!-- Collapsible Raw Experiment Process Table -->
    <details v-if="experiment" class="panel more">
      <summary>实验进程明细表（{{ experiment.processes.length }} 个受管进程）</summary>
      <div class="table-scroll">
        <table>
          <thead><tr><th>角色</th><th>名称</th><th>PID</th><th>创建时间</th><th>逻辑核心</th><th>单核 CPU</th><th>整机 CPU</th><th>驻留内存</th><th>原始优先级</th><th>读回优先级</th><th>建议</th><th>状态</th></tr></thead>
          <tbody>
            <tr
              v-for="row in experiment.processes"
              :key="`${row.pid}-${row.created_at}`"
              :class="{ target: row.running && targets.get(row.pid)?.created_at === row.created_at }"
            >
              <td>{{ processRoles[row.role] ?? row.role }}</td>
              <td>{{ row.name }}</td>
              <td>{{ row.pid }}</td>
              <td>{{ new Date(row.created_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 3 }) }}</td>
              <td>{{ row.core }}</td>
              <td>{{ row.cpu_percent == null ? '—' : `${row.cpu_percent.toFixed(1)}%` }}</td>
              <td>{{ row.cpu_percent == null || !processSnapshot?.logical_cpus ? '—' : `${(row.cpu_percent / processSnapshot.logical_cpus).toFixed(1)}%` }}</td>
              <td>{{ formatMetric(row.memory_mb, 'MiB', '—') }}</td>
              <td>{{ row.original_priority }}</td>
              <td>{{ row.priority ?? '—' }}</td>
              <td>{{ row.running && targets.get(row.pid)?.created_at === row.created_at ? targets.get(row.pid).suggested_priority : '—' }}</td>
              <td>{{ row.running ? '运行中' : '已退出' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="note">同时展示单核满载（100%）与整机归一化（÷ {{ processSnapshot?.logical_cpus ?? '—' }} 逻辑核心）两种 CPU 口径，与上方「实时进程空间」完全对齐。驻留内存含共享页，各进程数值相加可能重复计数。</p>
    </details>
    <ExperimentHistory ref="archivePanel" :revision="archiveRevision" :decisions="decisions" :priorities="priorityLabels" />
  </main>
</template>

<style>
:root {
  font-family: system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif;
  color: #111827;
  background: #f4f6f9;
}

body {
  margin: 0;
}

main {
  width: min(1060px, calc(100% - 36px));
  margin: 28px auto 48px;
}

.top-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 18px;
}

.brand-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

h1 {
  margin: 0;
  font-size: clamp(1.5rem, 3.5vw, 1.95rem);
  font-weight: 800;
  letter-spacing: -0.02em;
  color: #0f172a;
}

.brand-tag {
  font-size: 0.82rem;
  font-weight: 600;
  color: #0f766e;
  background: #e6f7f5;
  padding: 4px 10px;
  border-radius: 999px;
}

.subtitle {
  margin: 6px 0 0;
  color: #64748b;
  font-size: 0.92rem;
}

h2 {
  margin: 0 0 12px;
  font-size: 1.15rem;
  color: #111827;
}

h3 {
  margin: 0;
  font-size: 1.02rem;
  color: #1e293b;
}

p {
  color: #475569;
  margin: 8px 0;
}

.status {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  border-radius: 999px;
  padding: 7px 14px;
  font-size: 0.85rem;
  font-weight: 600;
  background: #e2e8f0;
  color: #475569;
}

.status.online {
  background: #dcfce7;
  color: #166534;
}

.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: currentColor;
}

.panel {
  margin-bottom: 16px;
  padding: 20px 24px;
  border: 1px solid #e4e9ee;
  border-radius: 16px;
  background: #ffffff;
  box-shadow: 0 2px 10px rgba(15, 23, 42, 0.03);
}

.workflow-top {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
}

.workflow h2 {
  margin-bottom: 4px;
}

.stage-hint {
  margin: 0;
  font-size: 0.9rem;
  color: #64748b;
}

.stepper {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  list-style: none;
  margin: 0;
  padding: 0;
}

.stepper li {
  font-size: 0.78rem;
  padding: 4px 10px;
  border-radius: 999px;
  background: #f1f5f9;
  color: #64748b;
  font-weight: 500;
}

.stepper li.current {
  background: #111827;
  color: #ffffff;
  font-weight: 600;
}

.stepper li.done {
  background: #e6f7f5;
  color: #0f766e;
}

.intent-form {
  margin-top: 16px;
}

.intent-form label {
  display: block;
  margin-bottom: 6px;
  font-size: 0.9rem;
  font-weight: 600;
  color: #1e293b;
}

.intent-entry {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.intent-entry input {
  flex: 1 1 18rem;
  min-width: 0;
}

.intent-presets {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.preset-label {
  font-size: 0.8rem;
  color: #94a3b8;
}

.preset-chip {
  min-height: 28px;
  padding: 3px 11px;
  border-radius: 999px;
  border: 1px solid #e2e8f0;
  background: #f8fafc;
  color: #475569;
  font-size: 0.8rem;
  cursor: pointer;
  transition: all 0.15s ease;
}

.preset-chip:hover:enabled {
  border-color: #94a3b8;
  background: #ffffff;
  color: #111827;
}

.controls {
  margin-top: 16px;
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
}

button,
select,
input {
  box-sizing: border-box;
  font: inherit;
  min-height: 40px;
  padding: 8px 14px;
  border: 1px solid #cbd5e1;
  border-radius: 10px;
}

button {
  background: #0f766e;
  color: #ffffff;
  border-color: #0f766e;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease, transform 0.1s ease;
}

button:hover:enabled {
  filter: brightness(0.95);
}

button.primary-alt {
  background: #111827;
  border-color: #111827;
  color: #ffffff;
}

button.secondary,
select,
input {
  background: #ffffff;
  color: #1e293b;
  border-color: #cbd5e1;
}

button.quiet:enabled {
  background: transparent;
  border-color: #e2e8f0;
  color: #64748b;
  font-weight: 500;
}

button.quiet:hover:enabled {
  color: #dc2626;
  border-color: #fecaca;
  background: #fef2f2;
}

button:disabled,
select:disabled,
input:disabled {
  background: #f1f5f9;
  color: #94a3b8;
  border-color: #e2e8f0;
  cursor: default;
}

:focus-visible {
  outline: 2px solid #2563eb;
  outline-offset: 2px;
}

.pressure-setting {
  margin-left: auto;
  font-size: 0.86rem;
  color: #64748b;
}

.pressure-setting summary {
  cursor: pointer;
  font-weight: 500;
}

.pressure-setting label {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.sampling {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 12px;
  font-size: 0.86rem;
  color: #475569;
  font-variant-numeric: tabular-nums;
}

.sampling progress {
  width: min(14rem, 60%);
  accent-color: #0f766e;
}

.busy-msg {
  font-size: 0.88rem;
  color: #0f766e;
  font-weight: 500;
}

.error {
  color: #be123c;
  font-weight: 500;
}

.metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 170px), 1fr));
  gap: 12px;
  margin: 0;
}

.metrics div {
  display: grid;
  align-content: start;
  gap: 6px;
  padding: 14px 16px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid #edf1f5;
}

.metrics dt,
.note {
  font-size: 0.85rem;
  color: #64748b;
}

.metrics dd {
  margin: 0;
  font-size: 1.25rem;
  font-weight: 700;
  color: #111827;
  font-variant-numeric: tabular-nums;
}

.metrics .foreground-metric {
  border-inline-start: 4px solid var(--response-color, #cbd5e1);
  transition: border-color 0.2s ease;
}

.response-label {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #475569;
  font-size: 0.84rem;
}

.response-label::before {
  content: '';
  width: 0.6rem;
  height: 0.6rem;
  border-radius: 50%;
  background: var(--response-color);
  transition: background 0.2s ease;
}

.strategy {
  margin-top: 16px;
  padding: 16px 18px;
  border: 1px solid #dceee9;
  border-radius: 12px;
  background: #f6fbfa;
}

.strategy-header {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 6px;
}

.engine-badge {
  font-size: 0.76rem;
  font-weight: 600;
  color: #0f766e;
  background: #ffffff;
  border: 1px solid #cceae4;
  padding: 2px 9px;
  border-radius: 999px;
}

.strategy-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
}

.strategy-result p {
  margin-bottom: 0;
}

.strategy-decision strong {
  color: #0f172a;
}

.comparison {
  margin-top: 18px;
}

.comparison tbody th {
  font-weight: 600;
}

.comparison td {
  font-variant-numeric: tabular-nums;
}

.missed {
  color: #be123c;
  font-weight: 700;
}

.more {
  margin-top: 14px;
}

.more > summary {
  color: #475569;
  cursor: pointer;
  font-weight: 600;
  font-size: 0.92rem;
}

.trial-verdict {
  color: #111827;
  font-weight: 600;
}

.trial-actions,
.trial-checks {
  margin: 8px 0;
  padding-inline-start: 1.4rem;
}

.summary-preview {
  margin-top: 12px;
}

.timeline {
  height: 300px;
  margin-top: 12px;
}

.table-scroll {
  overflow: auto;
  margin-top: 8px;
}

table {
  width: 100%;
  border-collapse: collapse;
  white-space: nowrap;
  font-size: 0.88rem;
}

th,
td {
  text-align: left;
  padding: 10px;
  border-bottom: 1px solid #edf1f5;
}

th {
  color: #475569;
  font-size: 0.82rem;
  font-weight: 600;
}

.target {
  background: #ecfdf5;
}

@media (max-width: 640px) {
  main {
    width: calc(100% - 20px);
    margin: 18px auto 32px;
  }
  .panel {
    padding: 16px;
  }
  .timeline {
    height: 250px;
  }
  .pressure-setting {
    margin-left: 0;
  }
}
</style>
