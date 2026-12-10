<script setup>
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import { init, use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import DecisionFlow from './components/DecisionFlow.vue'
import ExperimentHistory from './components/ExperimentHistory.vue'
import ProcessSpace from './components/ProcessSpace.vue'

use([LineChart, GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, CanvasRenderer])

const activeTab = ref('workbench') // 'workbench' | 'history' | 'processes'
const archivePanel = ref(null)
const archiveRevision = ref(0)
const healthInfo = ref(null)
const experiment = ref(null)
const processSnapshot = ref(null)
const intentText = ref('')
const lastPreview = ref(null)
const summary = ref(null)
const pressureWorkers = ref(4)
const pressureMemoryMb = ref(160)
const headlessStart = ref(true)
const busy = ref('')
const error = ref('')
const previewError = ref('')
const connected = ref(false)
const timeline = ref(null)
const workflowTitle = ref(null)
const trialTitle = ref(null)
const nowTick = ref(Date.now())
const history = []
let chart
let timer
let clockTimer
let observer
let polling = false
let revision = 0

const intentPresets = [
  { label: '开会防卡（不杀后台）', text: '我在开会共享屏幕，后台别把界面卡住，但也别停后台' },
  { label: '释放后台内存', text: '电脑内存快满了，优先把后台冷内存腾出来' },
  { label: '保存必须准时', text: '保存必须准时，界面尽量流畅' },
  { label: '离开工位跑后台', text: '我要离开工位半小时，全力提高后台吞吐量，界面卡点无所谓' },
]

const decisions = {
  CLARIFY_INTENT: '需要确认调度目标',
  PROTECT_DEADLINE: '提高定时任务优先级',
  DOWNGRADE_BACKGROUND: '降低后台 CPU 优先级',
  MIGRATE_BACKGROUND_CORES: '跨核隔离 + EcoQoS',
  TRIM_BACKGROUND_MEMORY: '内存工作集修剪 + 低内存优先级',
  ISOLATE_AND_TRIM: '多维组合：跨核隔离 + EcoQoS + 释放内存',
  UPGRADE_BACKGROUND: '提高后台优先级',
  RESTORE_BACKGROUND: '恢复后台优先级',
  NO_OP: '保持现状 / 观察建议',
  INSUFFICIENT_DATA: '采样不足',
}
const priorityLabels = { Idle: '空闲', 'Below Normal': '低于普通', Normal: '普通', 'Above Normal': '高于普通' }
const memPriorityLabels = { 1: '极低 (1)', 2: '低 (2)', 3: '较低 (3)', 4: '中低 (4)', 5: '正常 (5)' }
const checkLabels = { met: '已达成', not_met: '未达成', unknown: '尚无法判断' }
const restoredTrialMessages = {
  completed: '试跑完成，所有资源设置已恢复并读回核验。',
  cancelled: '试跑已取消，所有资源设置已恢复。',
  failed: '试跑未取得完整对照数据，已恢复原始设置。',
}
const pending = {
  auto: '正在启动智能自动对照…',
  start: '正在标定算力并启动沙箱…',
  pressure: '正在启动后台 CPU 与内存负载…',
  release: '正在解除后台压力…',
  preview: 'Agent 正在理解场景并规划策略…',
  trial: '正在执行多维调度策略…',
  'trial-cancel': '正在取消试跑并恢复设置…',
  stop: '正在停止实验负载…',
}
const agents = { deepseek: 'DeepSeek', langgraph: 'LangGraph 本地规则', rules: '本地规则' }
const comparisonStages = { baseline: '无压力基线', pressure: '后台施压', recovery: '解除压力后' }
const phaseMarkers = {
  pressure: '开始施压',
  adjusted: '策略 A：降优',
  replan: 'Agent 重规划 B',
  rollback: '恢复原设置',
  recovery: '解除压力',
}
const processRoles = { foreground: '前台任务', background: '后台批处理', periodic: '定时任务' }

const automatic = computed(() => experiment.value?.auto ?? summary.value?.auto)
const memory = computed(() => lastPreview.value?.memory ?? (lastPreview.value ? null : automatic.value?.memory))
const proposal = computed(() => lastPreview.value)
const trial = computed(() => (automatic.value ? null : experiment.value?.trial ?? summary.value?.trial))
const trialRunning = computed(() => trial.value?.status === 'running')
const trialElapsedSeconds = computed(() => {
  if (!trialRunning.value || !trial.value?.started_at) return 0
  const dur = trial.value.duration_seconds ?? 5
  const sec = (nowTick.value - Date.parse(trial.value.started_at)) / 1000
  return Math.max(0, Math.min(dur, Math.floor(sec)))
})

const canTrial = computed(() => proposal.value?.analysis_id && proposal.value.intent && !proposal.value.clarification
  && proposal.value.targets.length && samplesReady.value
  && experiment.value?.phase === proposal.value.evidence.phase && !requiredTaskExited.value
  && !trialRunning.value && trial.value?.restored !== false && trial.value?.analysis_id !== proposal.value.analysis_id)
const targets = computed(() => new Map(proposal.value?.targets.map(row => [row.pid, row]) ?? []))
const proposalActionChips = computed(() => {
  const list = proposal.value?.targets ?? []
  if (!list.length) return []
  const chips = new Set()
  for (const row of list) {
    if (row.suggested_priority && row.suggested_priority !== row.priority) {
      chips.add(`CPU 优先级：${priorityLabels[row.priority] ?? row.priority} → ${priorityLabels[row.suggested_priority] ?? row.suggested_priority}`)
    }
    if (row.suggested_core != null && row.suggested_core !== row.core) {
      chips.add(`核心迁移：CPU ${row.core ?? '—'} → CPU ${row.suggested_core}`)
    }
    if (row.suggested_eco_qos) chips.add('Windows 11 EcoQoS 效率模式')
    if (row.suggested_memory_priority != null) chips.add(`内存优先级 → ${memPriorityLabels[row.suggested_memory_priority] ?? row.suggested_memory_priority}`)
    if (row.trim_memory) chips.add('修剪后台冷工作集 (EmptyWorkingSet)')
  }
  return [...chips]
})

const autoStageRows = computed(() => {
  const auto = automatic.value
  if (!auto) return []
  const rows = [
    { key: 'idle', label: '1. 无压力参考' },
    { key: 'pressure', label: '2. 竞争基线' },
  ]
  if (auto.samples?.attempt_1) {
    rows.push({ key: 'attempt_1', label: '3a. 策略 A（降优回滚）', tone: 'warn' })
    rows.push({ key: 'adjusted', label: '3b. 策略 B（Agent 重规划）', tone: 'good' })
  } else {
    rows.push({ key: 'adjusted', label: '3. 调度后复测' })
  }
  rows.push({ key: 'rollback', label: '4. 同压力回滚核验' })
  return rows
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

const recentLatencies = computed(() => experiment.value?.recent_latencies ?? [])
const maxRecentLatency = computed(() => Math.max(60, ...recentLatencies.value))

const currentStepIndex = computed(() => {
  if (!experiment.value) return summary.value ? 4 : 0
  if (experiment.value.phase === 'idle') return 1
  if (['pressure', 'adjusted', 'replan', 'kept'].includes(experiment.value.phase)) return 2
  return 3
})

const stage = computed(() => {
  const round = experiment.value
  if (!round) return summary.value ? '本轮实验已完成' : 'Agent 场景调度台'
  if (round.auto) return round.phase === 'replan' ? 'Agent 反思重规划中' : '智能自动对照（含重规划）'
  if (requiredTaskExited.value) return '实验任务已退出'
  if (round.phase === 'idle') return samplesReady.value ? '基线标定完成' : '正在采集无压力基线'
  if (round.phase === 'recovery') return round.foreground_p95_ms == null ? '正在采集恢复数据' : '对照验证已完成'
  return samplesReady.value ? '多维负载竞争中' : '正在采集竞争数据'
})

const stageHint = computed(() => {
  const round = experiment.value
  if (!connected.value) return '正在连接本地实验服务…'
  if (round?.auto) return round.auto.message
  if (!round) {
    if (!summary.value) return '用自然语言描述体验诉求，或点击「一键智能对照」观看 Agent 自主试错、回滚、重规划并释放 CPU 与内存。'
    return '负载已全部停止并安全恢复，右侧保留本轮完整对照结果。'
  }
  if (requiredTaskExited.value) return '前台或定时任务已退出，请结束本轮实验后重试。'
  if (round.phase === 'idle') return samplesReady.value
    ? `无压力基线已就绪。点击「施加 CPU + 内存压力」制造真实资源竞争。`
    : '已完成算力自校准，正在等待无压力基线窗口…'
  if (round.phase === 'pressure') return samplesReady.value
    ? '点击上方场景芯片或输入一句话，让 Agent 规划跨核隔离、EcoQoS 或内存修剪策略。'
    : '正在采集高压竞争指标，完成后即可调用 Agent 规划并试跑。'
  return sampling.value ? '后台负载已停止，正在采集恢复数据…' : '压力已解除，可查看前后对照与指标曲线。'
})

function barColor(ms) {
  if (ms <= 35) return '#10b981'
  if (ms <= 75) return '#f59e0b'
  return '#ef4444'
}

function applyPreset(preset) {
  intentText.value = preset.text
  clearProposal()
  if (canAnalyze.value) analyzeIntent()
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

function jumpToHistory(id) {
  activeTab.value = 'history'
  nextTick(() => archivePanel.value?.search(id))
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

async function fetchHealth() {
  try {
    const res = await fetch('/api/health')
    if (res.ok) healthInfo.value = await res.json()
  } catch { /* ignore */ }
}

async function fetchProcesses() {
  try {
    const res = await fetch('/api/processes')
    if (res.ok) processSnapshot.value = await res.json()
  } catch { /* keep last snapshot on transient error */ }
}

function confirmAuto() {
  if (window.confirm(
    '一键智能对照将按以下闭环运行（约 18 秒，全自动安全恢复）：\n'
    + '1. 标定前台算力并采集 3 秒无压力基线；\n'
    + '2. 同核启动 2 个后台进程（共约 320 MiB 驻留内存）采集竞争基线；\n'
    + '3. 先试跑策略 A（同核降低优先级）；若吞吐损失超 15%，自动回滚并由 Agent 反思重规划策略 B（跨核隔离 + Windows EcoQoS + 修剪后台冷内存）；\n'
    + '4. 复测达标后短时保留，最后恢复全部原设置并做同压力对照后停止。是否开始？',
  )) {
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
          symbol: 'none', label: { formatter: '{b}', fontSize: 11 },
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
  if (chart) { chart.resize(); return }
  chart = init(timeline.value)
  chart.setOption({
    color: ['#0d9488', '#3b82f6'],
    tooltip: { trigger: 'axis' },
    legend: { bottom: 2 },
    grid: { top: 34, bottom: 52, left: 52, right: 56 },
    xAxis: { type: 'time' },
    yAxis: [{ type: 'value', name: '毫秒' }, { type: 'value', name: '任务/秒' }],
    series: [
      { name: '前台 P95 延迟', type: 'line', yAxisIndex: 0, showSymbol: true, symbolSize: 5, connectNulls: true, smooth: true },
      { name: '后台吞吐量', type: 'line', yAxisIndex: 1, showSymbol: true, symbolSize: 5, connectNulls: true, smooth: true, lineStyle: { type: 'dashed' } },
    ],
  })
  updateChart()
}

watch(timeline, el => {
  if (el) {
    observer?.observe(el)
    nextTick(resizeChart)
  } else if (chart) {
    chart.dispose()
    chart = null
  }
})

watch(activeTab, tab => {
  if (tab === 'workbench') nextTick(resizeChart)
})

onMounted(() => {
  observer = new ResizeObserver(resizeChart)
  if (timeline.value) observer.observe(timeline.value)
  fetchHealth()
  poll()
  timer = setInterval(poll, 1000)
  clockTimer = setInterval(() => { nowTick.value = Date.now() }, 500)
})

onUnmounted(() => {
  clearInterval(timer)
  clearInterval(clockTimer)
  observer?.disconnect()
  chart?.dispose()
})
</script>

<template>
  <main>
    <header class="top-header">
      <div class="brand-wrap">
        <div class="brand-row">
          <h1>SysPilot</h1>
          <span class="brand-tag">Agentic OS 智能资源调度工作台</span>
        </div>
        <p class="subtitle">用自然语言弥合体验诉求与操作系统调度之间的语义鸿沟：CPU 优先级 · 跨核隔离 · EcoQoS · 内存工作集调度。</p>
      </div>

      <div class="header-right">
        <nav class="nav-tabs" role="tablist" aria-label="主视图切换">
          <button type="button" role="tab" :aria-selected="activeTab === 'workbench'" :class="{ active: activeTab === 'workbench' }" @click="activeTab = 'workbench'">
            实时工作台
          </button>
          <button type="button" role="tab" :aria-selected="activeTab === 'history'" :class="{ active: activeTab === 'history' }" @click="activeTab = 'history'">
            实验历史
          </button>
          <button v-if="experiment" type="button" role="tab" :aria-selected="activeTab === 'processes'" :class="{ active: activeTab === 'processes' }" @click="activeTab = 'processes'">
            受管进程 ({{ experiment.processes.length }})
          </button>
        </nav>

        <div class="status-group">
          <span class="status" :class="{ online: connected }">
            <span class="status-dot"></span>
            {{ connected ? '服务在线' : '连接中…' }}
          </span>
          <span v-if="healthInfo?.ai" class="cap-badge" :class="{ ready: healthInfo.ai.configured }">
            {{ healthInfo.ai.configured ? `AI · ${healthInfo.ai.model}` : '本地规则模式' }}
          </span>
          <span v-if="healthInfo?.win32_supported" class="cap-badge ready" title="已免费启用 Windows 原生 EcoQoS 与内存工作集/优先级调度">
            Win32 原生调度
          </span>
        </div>
      </div>
    </header>

    <!-- Main Workbench View -->
    <div v-show="activeTab === 'workbench'" class="workbench-grid">
      <!-- Left Column: Agent Scenario Control & Strategy Planning -->
      <aside class="control-col">
        <section class="panel workflow" aria-labelledby="workflow-title">
          <div class="workflow-top">
            <h2 id="workflow-title" ref="workflowTitle" tabindex="-1" aria-live="polite">{{ stage }}</h2>
            <ol class="stepper" aria-label="实验流程">
              <li :class="{ done: currentStepIndex > 0, current: currentStepIndex === 0 }">1. 观察</li>
              <li :class="{ done: currentStepIndex > 1, current: currentStepIndex === 1 }">2. 基线</li>
              <li :class="{ done: currentStepIndex > 2, current: currentStepIndex === 2 }">3. 调度</li>
              <li :class="{ done: currentStepIndex > 3, current: currentStepIndex === 3 }">4. 核验</li>
            </ol>
          </div>
          <p class="stage-hint">{{ stageHint }}</p>

          <div v-if="sampling" class="sampling">
            <progress :value="sampledSeconds" :max="experiment.window_seconds" aria-label="当前阶段采样进度"></progress>
            <span>{{ sampledSeconds }} / {{ experiment.window_seconds }} 秒</span>
          </div>

          <div class="controls">
            <template v-if="!experiment">
              <button class="hero-btn" :disabled="Boolean(busy) || !connected" @click="confirmAuto">
                ✦ 一键智能对照（含反思重规划）
              </button>
              <button class="secondary" :disabled="Boolean(busy) || !connected" @click="action('start', { headless: headlessStart })">
                启动手动沙箱
              </button>
            </template>
            <template v-else>
              <template v-if="!experiment.auto && !requiredTaskExited">
                <button
                  v-if="experiment.phase === 'idle'"
                  class="primary-alt"
                  :disabled="Boolean(busy) || !connected || !samplesReady || trialRunning"
                  @click="action('pressure', { workers: pressureWorkers, memory_mb: pressureMemoryMb })"
                >
                  施加 CPU + 内存压力（{{ pressureWorkers }} 进程）
                </button>
                <button
                  v-else-if="experiment.phase === 'pressure'"
                  class="secondary"
                  :disabled="Boolean(busy) || !connected"
                  @click="action('release')"
                >
                  解除后台压力
                </button>
              </template>
              <button class="quiet" :disabled="Boolean(busy) || !connected" @click="action('stop')">
                {{ experiment.auto ? '紧急停止并恢复' : '结束实验' }}
              </button>
            </template>
          </div>

          <details v-if="!experiment || (experiment.phase === 'idle' && !experiment.auto)" class="sandbox-settings">
            <summary>沙箱参数设置</summary>
            <div class="settings-grid">
              <label v-if="!experiment" class="check-row">
                <input v-model="headlessStart" type="checkbox">
                <span>隐藏桌面 Tkinter 弹窗（使用网页体感舱）</span>
              </label>
              <label>后台进程数
                <select v-model.number="pressureWorkers" :disabled="Boolean(busy)">
                  <option :value="2">2 个进程</option>
                  <option :value="4">4 个进程（推荐）</option>
                  <option :value="6">6 个进程（高压）</option>
                </select>
              </label>
              <label>单进程模拟内存
                <select v-model.number="pressureMemoryMb" :disabled="Boolean(busy)">
                  <option :value="0">仅 CPU（0 MiB）</option>
                  <option :value="160">160 MiB / 进程</option>
                  <option :value="256">256 MiB / 进程</option>
                </select>
              </label>
            </div>
          </details>

          <form v-if="showIntent" class="intent-form" @submit.prevent="analyzeIntent">
            <label for="scheduling-intent">告诉 Agent 你的体验诉求（自然语言）</label>
            <div class="intent-entry">
              <input
                id="scheduling-intent"
                v-model="intentText"
                type="text"
                maxlength="300"
                placeholder="例如：开会共享屏幕，后台别卡也别停"
                :disabled="Boolean(busy) || trialRunning"
                @input="clearProposal"
              >
              <button type="submit" :disabled="!canAnalyze">分析</button>
            </div>
            <div class="intent-presets" aria-label="典型场景快捷分析">
              <button
                v-for="preset in intentPresets"
                :key="preset.label"
                type="button"
                class="preset-chip"
                :disabled="Boolean(busy) || trialRunning || !connected || (experiment?.phase === 'pressure' && !samplesReady)"
                @click="applyPreset(preset)"
              >
                {{ preset.label }}
              </button>
            </div>
          </form>

          <p v-if="busy && busy !== 'preview'" role="status" class="busy-msg">{{ pending[busy] }}</p>
          <p v-if="error" role="alert" class="error">{{ error }}</p>
        </section>

        <!-- Agent Analysis Card -->
        <section v-if="proposal || busy === 'preview' || previewError" class="panel strategy-panel" aria-labelledby="strategy-title">
          <div class="strategy-header">
            <h3 id="strategy-title">Agent 调度方案</h3>
            <span v-if="proposal" class="engine-badge">{{ agents[proposal.engine] }}</span>
          </div>
          <p v-if="previewError" role="alert" class="error">{{ previewError }}</p>
          <div role="status" aria-atomic="true" class="strategy-result">
            <p v-if="busy === 'preview'" class="note">{{ pending.preview }}</p>
            <template v-else-if="proposal">
              <p v-if="proposal.intent?.summary" class="strategy-decision"><strong>意图理解：</strong>{{ proposal.intent.summary }}</p>
              <p v-if="proposal.clarification" class="clarify-box">{{ proposal.clarification }}</p>
              <template v-else>
                <p v-if="proposal.evidence.phase !== 'system'" class="decision-pill">
                  {{ decisions[proposal.decision] ?? proposal.decision }}
                </p>
                <div v-if="proposalActionChips.length" class="action-chips">
                  <span v-for="chip in proposalActionChips" :key="chip" class="action-chip">{{ chip }}</span>
                </div>
                <p class="reason-text">{{ proposal.reason }}</p>
              </template>
              <p v-if="proposal.ai_status" class="note">{{ proposal.ai_status }}</p>
            </template>
          </div>
          <div v-if="canTrial" class="strategy-options">
            <button :disabled="Boolean(busy) || !connected" @click="runTrial">授权并试跑该策略</button>
          </div>
        </section>

        <!-- Manual Trial Status Card -->
        <section v-if="trial" class="panel trial-panel" aria-labelledby="trial-title">
          <div class="trial-head">
            <h3 id="trial-title" ref="trialTitle" tabindex="-1">策略试跑验证</h3>
            <button v-if="trialRunning" class="quiet mini-btn" :disabled="Boolean(busy)" @click="action('trial-cancel')">
              取消试跑
            </button>
          </div>
          <template v-if="trialRunning">
            <div class="sampling">
              <progress :value="trialElapsedSeconds" :max="trial.duration_seconds ?? 5" aria-label="试跑采样进度"></progress>
              <span>复测中 {{ trialElapsedSeconds }} / {{ trial.duration_seconds ?? 5 }} 秒</span>
            </div>
            <p class="note">正在实时生效并验证收益，结束后自动恢复原始设置并读回核验。</p>
          </template>
          <p v-else-if="trial.report" role="status" class="trial-verdict">{{ trial.report.summary }}</p>
          <p v-else-if="trial.restored" role="status">{{ restoredTrialMessages[trial.status] }}</p>
          <p v-if="!trialRunning && trial.restored === false" role="alert" class="error">部分资源设置未恢复，请结束实验清理负载。</p>
          <details v-if="trial.after || trial.report?.checks?.length" class="more" open>
            <summary>前后对照详情</summary>
            <ul v-if="trial.report?.checks?.length" class="trial-checks">
              <li v-for="check in trial.report.checks" :key="check.label">
                {{ check.label }} · <strong>{{ checkLabels[check.status] }}</strong>
              </li>
            </ul>
            <div v-if="trial.after" class="table-scroll">
              <table>
                <thead><tr><th>指标</th><th>调整前</th><th>调整后</th></tr></thead>
                <tbody>
                  <tr><th>前台 P95</th><td>{{ formatMetric(trial.before.foreground_p95_ms, 'ms') }}</td><td>{{ formatMetric(trial.after.foreground_p95_ms, 'ms') }}</td></tr>
                  <tr><th>后台吞吐</th><td>{{ formatMetric(trial.before.background_tasks_per_second, '任务/秒') }}</td><td>{{ formatMetric(trial.after.background_tasks_per_second, '任务/秒') }}</td></tr>
                  <tr v-if="trial.before.background_memory_mb != null || trial.after.background_memory_mb != null">
                    <th>后台内存</th>
                    <td>{{ formatMetric(trial.before.background_memory_mb, 'MiB') }}</td>
                    <td>{{ formatMetric(trial.after.background_memory_mb, 'MiB') }}</td>
                  </tr>
                  <tr><th>定时超时</th><td>{{ formatMisses(trial.before) }}</td><td>{{ formatMisses(trial.after) }}</td></tr>
                </tbody>
              </table>
            </div>
          </details>
        </section>

        <!-- Strategy Memory Card -->
        <section v-if="memory" class="panel memory-panel" aria-label="策略记忆">
          <h3>策略记忆 · 相似历史</h3>
          <p v-if="memory.count" class="memory-stat">
            匹配 <strong>{{ memory.count }}</strong> 次，达标 <strong>{{ memory.passed }}</strong> 次 ·
            P95 改善中位数 <strong>{{ memory.gain.toFixed(1) }}%</strong> · 吞吐损失中位数 <strong>{{ memory.loss.toFixed(1) }}%</strong>
          </p>
          <p class="note">{{ memory.message }}</p>
          <button v-if="memory.reference" type="button" class="link-btn" @click="jumpToHistory(memory.reference)">
            查看匹配实验 #{{ memory.reference.slice(0, 8) }} →
          </button>
        </section>
      </aside>

      <!-- Right Column: Live UX Sandbox + Process Space + Decision Flow + Results -->
      <div class="stage-col">
        <!-- Live UX Sandbox (Replaces relying only on external Tkinter ball!) -->
        <section v-if="experiment || summary" class="panel ux-sandbox" aria-label="实时体验体感舱">
          <div class="sandbox-head">
            <h2>{{ summary ? '本轮实验结果总览' : '实时体验体感舱' }}</h2>
            <span
              v-if="experiment?.foreground_response && experiment.foreground_p95_ms != null"
              class="response-pill"
              :style="{ '--response-color': experiment.foreground_response.color }"
            >
              <i></i>{{ experiment.foreground_response.label }}
            </span>
          </div>

          <dl v-if="experiment" class="metrics">
            <div class="foreground-metric" :style="{ '--response-color': experiment.foreground_response?.color }">
              <dt>前台延迟 (P95)</dt>
              <dd>{{ formatMetric(experiment.foreground_p95_ms, 'ms', '采样中') }}</dd>
            </div>
            <div>
              <dt>后台吞吐量</dt>
              <dd>{{ formatMetric(experiment.background_tasks_per_second, '任务/秒', '采样中') }}</dd>
            </div>
            <div>
              <dt>后台驻留内存</dt>
              <dd>{{ formatMetric(experiment.background_memory_mb, 'MiB', '—') }}</dd>
            </div>
            <div>
              <dt>定时任务超时</dt>
              <dd :class="{ missed: experiment.periodic_misses > 0 }">{{ formatMisses(experiment, '采样中') }}</dd>
            </div>
          </dl>

          <!-- Frame-Time ECG Strip -->
          <div v-if="experiment && recentLatencies.length" class="ecg-wrap">
            <div class="ecg-head">
              <span>实时帧耗时波形（最近 {{ recentLatencies.length }} 帧 · 绿 ≤35ms 流畅 / 黄 35–75ms 抖动 / 红 &gt;75ms 卡顿）</span>
              <strong>最新 {{ recentLatencies[recentLatencies.length - 1] }} ms</strong>
            </div>
            <div class="ecg-bars" role="img" aria-label="前台逐帧耗时实时波形">
              <div
                v-for="(ms, idx) in recentLatencies"
                :key="idx"
                class="ecg-bar"
                :style="{ height: Math.max(10, Math.min(100, (ms / maxRecentLatency) * 100)) + '%', background: barColor(ms) }"
                :title="`${ms} ms`"
              ></div>
            </div>
          </div>

          <!-- Agent Reflection & Re-plan Contrast Banner -->
          <div v-if="automatic?.attempt_1 && automatic?.replan" class="replan-compare">
            <div class="replan-card fail">
              <span class="rc-tag">策略 A · 同核降优（已自动回滚）</span>
              <p>P95 改善 {{ automatic.attempt_1.verdict?.gain?.toFixed(1) ?? '—' }}%，但后台吞吐损失 <strong>{{ automatic.attempt_1.verdict?.loss?.toFixed(1) ?? '—' }}%</strong>（单核强抢占饿死后台）</p>
            </div>
            <div class="replan-arrow">→ Agent 反思重规划 →</div>
            <div class="replan-card pass">
              <span class="rc-tag">策略 B · 跨核隔离 CPU {{ automatic.replan.target_core }} + EcoQoS + 内存修剪</span>
              <p v-if="automatic.replan.verdict">
                P95 改善 <strong>{{ automatic.replan.verdict.gain?.toFixed(1) ?? '—' }}%</strong> ·
                吞吐损失 <strong>{{ automatic.replan.verdict.loss?.toFixed(1) ?? '—' }}%</strong>
                <template v-if="automatic.replan.verdict.memory_freed_mb > 1">
                  · 释放物理内存 <strong>{{ automatic.replan.verdict.memory_freed_mb.toFixed(0) }} MiB</strong>
                </template>
              </p>
              <p v-else>正在实时复测跨核隔离与内存修剪效果…</p>
            </div>
          </div>

          <!-- Comparison Table -->
          <div v-if="automatic || comparison" class="comparison">
            <h3>{{ automatic ? '全流程对照（含策略重规划与回滚核验）' : '三阶段对照' }}</h3>
            <div class="table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>阶段</th>
                    <th v-if="automatic">前台样本</th>
                    <th>前台 P95</th>
                    <th>后台吞吐</th>
                    <th>后台内存</th>
                    <th>定时超时</th>
                  </tr>
                </thead>
                <tbody v-if="automatic">
                  <tr v-for="row in autoStageRows" :key="row.key" :class="row.tone">
                    <th>{{ row.label }}</th>
                    <td>{{ automatic.samples[row.key]?.foreground_samples ?? '—' }}</td>
                    <td>{{ formatMetric(automatic.samples[row.key]?.foreground_p95_ms, 'ms', '—') }}</td>
                    <td>{{ formatMetric(automatic.samples[row.key]?.background_tasks_per_second, '任务/秒', '—') }}</td>
                    <td>{{ formatMetric(automatic.samples[row.key]?.background_memory_mb, 'MiB', '—') }}</td>
                    <td :class="{ missed: automatic.samples[row.key]?.periodic_misses > 0 }">{{ formatMisses(automatic.samples[row.key]) }}</td>
                  </tr>
                </tbody>
                <tbody v-else>
                  <tr v-for="(label, key) in comparisonStages" :key="key">
                    <th>{{ label }}</th>
                    <td>{{ formatMetric(comparison[key]?.foreground_p95_ms, 'ms', '—') }}</td>
                    <td>{{ formatMetric(comparison[key]?.background_tasks_per_second, '任务/秒', '—') }}</td>
                    <td>{{ formatMetric(comparison[key]?.background_memory_mb, 'MiB', '—') }}</td>
                    <td :class="{ missed: comparison[key]?.periodic_misses > 0 }">{{ formatMisses(comparison[key]) }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
          </div>

          <!-- Trend Chart: Expanded by default during/after experiment -->
          <div class="chart-wrap">
            <div class="chart-head">
              <h3>实时指标趋势（延迟 vs 后台吞吐）</h3>
              <span v-if="experiment?.foreground_tasks_per_second" class="note">
                前台速率 {{ experiment.foreground_tasks_per_second }} 任务/秒
              </span>
            </div>
            <div ref="timeline" class="timeline" role="img" aria-label="前台 P95 延迟与后台吞吐量时间线"></div>
          </div>
        </section>

        <!-- Process Space & Core Heatmap -->
        <ProcessSpace
          :process-snapshot="processSnapshot"
          :experiment="experiment"
          :proposal="proposal"
          :trial="trial"
          :connected="connected"
        />

        <!-- 6-Step Agent Decision Flow -->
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
      </div>
    </div>

    <!-- Experiment History Tab -->
    <div v-show="activeTab === 'history'">
      <ExperimentHistory ref="archivePanel" :revision="archiveRevision" :decisions="decisions" :priorities="priorityLabels" />
    </div>

    <!-- Managed Processes Detail Tab -->
    <section v-if="activeTab === 'processes' && experiment" class="panel">
      <h2>受管实验进程明细（{{ experiment.processes.length }} 个）</h2>
      <div class="table-scroll">
        <table>
          <thead>
            <tr>
              <th>角色</th><th>PID</th><th>核心</th><th>单核 CPU</th><th>驻留内存</th>
              <th>CPU 优先级</th><th>内存优先级</th><th>EcoQoS</th><th>状态</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in experiment.processes"
              :key="`${row.pid}-${row.created_at}`"
              :class="{ target: row.running && targets.get(row.pid)?.created_at === row.created_at }"
            >
              <td>{{ processRoles[row.role] ?? row.role }}</td>
              <td>{{ row.pid }}</td>
              <td>CPU {{ row.core }}<span v-if="row.original_core != null && row.core !== row.original_core" class="note"> (原 {{ row.original_core }})</span></td>
              <td>{{ row.cpu_percent == null ? '—' : `${row.cpu_percent.toFixed(1)}%` }}</td>
              <td>{{ formatMetric(row.memory_mb, 'MiB', '—') }}</td>
              <td>{{ priorityLabels[row.priority] ?? row.priority ?? '—' }}</td>
              <td>{{ memPriorityLabels[row.memory_priority] ?? row.memory_priority ?? '—' }}</td>
              <td>{{ row.eco_qos ? '已开启' : '关闭' }}</td>
              <td>{{ row.running ? '运行中' : '已退出' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </main>
</template>

<style>
:root {
  font-family: system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', sans-serif;
  color: #111827;
  background: #f1f5f9;
}

body { margin: 0; }

main {
  width: min(1380px, calc(100% - 32px));
  margin: 18px auto 40px;
}

.top-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 16px;
}

.brand-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
h1 { margin: 0; font-size: 1.55rem; font-weight: 800; letter-spacing: -0.02em; color: #0f172a; }
.brand-tag { font-size: 0.78rem; font-weight: 600; color: #0f766e; background: #ccfbf1; padding: 3px 10px; border-radius: 999px; }
.subtitle { margin: 4px 0 0; color: #64748b; font-size: 0.86rem; }

.header-right { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.nav-tabs { display: inline-flex; padding: 3px; background: #e2e8f0; border-radius: 999px; gap: 2px; }
.nav-tabs button { min-height: 32px; padding: 4px 14px; border: none; border-radius: 999px; background: transparent; color: #475569; font-size: 0.84rem; font-weight: 600; cursor: pointer; }
.nav-tabs button.active { background: #fff; color: #0f172a; box-shadow: 0 1px 3px rgba(15, 23, 42, 0.1); }

.status-group { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.status, .cap-badge { display: inline-flex; align-items: center; gap: 6px; border-radius: 999px; padding: 5px 11px; font-size: 0.78rem; font-weight: 600; background: #e2e8f0; color: #475569; }
.status.online { background: #dcfce7; color: #166534; }
.cap-badge.ready { background: #eff6ff; color: #1d4ed8; }
.status-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }

.workbench-grid {
  display: grid;
  grid-template-columns: minmax(340px, 410px) minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}

.control-col { display: flex; flex-direction: column; gap: 14px; position: sticky; top: 14px; }
.stage-col { display: flex; flex-direction: column; gap: 14px; min-width: 0; }

.panel {
  padding: 18px 20px;
  border: 1px solid #e2e8f0;
  border-radius: 14px;
  background: #ffffff;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.03);
}

h2 { margin: 0 0 8px; font-size: 1.08rem; color: #0f172a; }
h3 { margin: 0 0 8px; font-size: 0.95rem; color: #1e293b; }
p { color: #475569; margin: 6px 0; font-size: 0.88rem; }

.workflow-top { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
.stage-hint { font-size: 0.84rem; color: #64748b; line-height: 1.5; }
.stepper { display: flex; gap: 4px; list-style: none; margin: 0; padding: 0; flex-wrap: wrap; }
.stepper li { font-size: 11px; padding: 2px 8px; border-radius: 999px; background: #f1f5f9; color: #64748b; font-weight: 500; }
.stepper li.current { background: #0f172a; color: #fff; font-weight: 600; }
.stepper li.done { background: #dcfce7; color: #166534; }

.controls { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
button, select, input { box-sizing: border-box; font: inherit; min-height: 36px; padding: 6px 12px; border: 1px solid #cbd5e1; border-radius: 9px; font-size: 0.86rem; }
button { background: #0f766e; color: #fff; border-color: #0f766e; font-weight: 600; cursor: pointer; transition: filter 0.15s ease; }
button:hover:enabled { filter: brightness(0.94); }
button.hero-btn { flex: 1 1 100%; background: linear-gradient(135deg, #0f766e, #2563eb); border: none; color: #fff; min-height: 40px; }
button.primary-alt { flex: 1 1 auto; background: #0f172a; border-color: #0f172a; color: #fff; }
button.secondary, select, input { background: #fff; color: #1e293b; border-color: #cbd5e1; }
button.quiet:enabled { background: transparent; border-color: #e2e8f0; color: #64748b; font-weight: 500; }
button.quiet:hover:enabled { color: #dc2626; border-color: #fecaca; background: #fef2f2; }
button.mini-btn { min-height: 28px; padding: 2px 10px; font-size: 12px; }
button.link-btn { background: transparent; border: none; color: #0f766e; padding: 2px 0; min-height: auto; font-size: 0.84rem; text-decoration: underline; }
button:disabled, select:disabled, input:disabled { background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0; cursor: default; }

.sandbox-settings { margin-top: 10px; padding-top: 8px; border-top: 1px dashed #e2e8f0; font-size: 12.5px; color: #64748b; }
.sandbox-settings summary { cursor: pointer; font-weight: 600; color: #475569; }
.settings-grid { display: grid; gap: 8px; margin-top: 8px; }
.settings-grid label { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
.settings-grid .check-row { justify-content: flex-start; cursor: pointer; }
.settings-grid .check-row input { min-height: auto; padding: 0; accent-color: #0f766e; }
.settings-grid select { min-height: 30px; padding: 2px 8px; font-size: 12.5px; }

.intent-form { margin-top: 14px; padding-top: 12px; border-top: 1px solid #edf1f5; }
.intent-form label { display: block; margin-bottom: 6px; font-size: 0.85rem; font-weight: 600; color: #1e293b; }
.intent-entry { display: flex; gap: 6px; }
.intent-entry input { flex: 1 1 auto; min-width: 0; }
.intent-presets { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 8px; }
.preset-chip { min-height: 26px; padding: 2px 10px; border-radius: 999px; border: 1px solid #e2e8f0; background: #f8fafc; color: #334155; font-size: 12px; font-weight: 500; }
.preset-chip:hover:enabled { border-color: #0f766e; color: #0f766e; background: #f0fdfa; }

.sampling { display: flex; align-items: center; gap: 8px; margin-top: 10px; font-size: 12.5px; color: #475569; font-variant-numeric: tabular-nums; }
.sampling progress { flex: 1; accent-color: #0f766e; }
.busy-msg { font-size: 0.84rem; color: #0f766e; font-weight: 600; }
.error { color: #be123c; font-weight: 600; font-size: 0.84rem; }
.note { font-size: 0.8rem; color: #64748b; }

.strategy-panel { background: #f6fbfa; border-color: #cceae4; }
.strategy-header, .trial-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 6px; }
.engine-badge { font-size: 11px; font-weight: 600; color: #0f766e; background: #fff; border: 1px solid #cceae4; padding: 2px 8px; border-radius: 999px; }
.decision-pill { display: inline-block; padding: 4px 10px; border-radius: 8px; background: #0f766e; color: #fff; font-weight: 600; font-size: 0.84rem; }
.action-chips { display: flex; flex-wrap: wrap; gap: 5px; margin: 8px 0; }
.action-chip { font-size: 11.5px; font-weight: 600; padding: 3px 8px; border-radius: 6px; background: #ede9fe; color: #5b21b6; }
.reason-text { color: #334155; line-height: 1.5; }
.clarify-box { padding: 8px 10px; border-radius: 8px; background: #fffbeb; border: 1px solid #fde68a; color: #92400e; }
.strategy-options { margin-top: 10px; }
.trial-verdict { color: #0f172a; font-weight: 600; }
.trial-checks { margin: 6px 0; padding-inline-start: 1.2rem; font-size: 0.84rem; }
.memory-panel { background: #f8fafc; }
.memory-stat { color: #1e293b; font-size: 0.84rem; }

/* Live UX Sandbox */
.sandbox-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 10px; }
.response-pill { display: inline-flex; align-items: center; gap: 6px; padding: 4px 10px; border-radius: 999px; background: #f8fafc; border: 1px solid #e2e8f0; font-size: 12px; font-weight: 600; color: #1e293b; }
.response-pill i { width: 8px; height: 8px; border-radius: 50%; background: var(--response-color, #94a3b8); }

.metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; margin: 0 0 12px; }
.metrics div { padding: 10px 12px; border-radius: 10px; background: #f8fafc; border: 1px solid #e2e8f0; }
.metrics dt { font-size: 11.5px; color: #64748b; }
.metrics dd { margin: 4px 0 0; font-size: 1.12rem; font-weight: 700; color: #0f172a; font-variant-numeric: tabular-nums; }
.metrics .foreground-metric { border-inline-start: 4px solid var(--response-color, #cbd5e1); }
.missed { color: #be123c !important; font-weight: 700; }

.ecg-wrap { padding: 10px 12px; border-radius: 10px; background: #0f172a; color: #cbd5e1; margin-bottom: 12px; }
.ecg-head { display: flex; justify-content: space-between; align-items: center; font-size: 11.5px; margin-bottom: 8px; gap: 8px; flex-wrap: wrap; }
.ecg-head strong { color: #f8fafc; font-variant-numeric: tabular-nums; }
.ecg-bars { display: flex; align-items: flex-end; gap: 3px; height: 52px; }
.ecg-bar { flex: 1; min-width: 3px; border-radius: 2px 2px 0 0; transition: height 0.25s ease, background 0.25s ease; }

.replan-compare { display: grid; grid-template-columns: 1fr auto 1fr; gap: 10px; align-items: center; margin-bottom: 12px; }
.replan-card { padding: 10px 12px; border-radius: 10px; font-size: 12.5px; }
.replan-card.fail { background: #fffbeb; border: 1px solid #fde68a; }
.replan-card.pass { background: #ecfdf5; border: 1px solid #a7f3d0; }
.rc-tag { display: inline-block; font-size: 11px; font-weight: 700; margin-bottom: 4px; color: #0f172a; }
.replan-card p { margin: 0; font-size: 12.5px; color: #334155; }
.replan-arrow { font-size: 11.5px; font-weight: 700; color: #7c3aed; text-align: center; }

.comparison { margin-top: 10px; }
.comparison tr.warn { background: #fffbeb; }
.comparison tr.good { background: #ecfdf5; }
.chart-wrap { margin-top: 14px; padding-top: 12px; border-top: 1px solid #edf1f5; }
.chart-head { display: flex; justify-content: space-between; align-items: center; }
.timeline { height: 220px; width: 100%; }

.table-scroll { overflow: auto; }
table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
th, td { text-align: left; padding: 6px 6px; border-bottom: 1px solid #edf1f5; font-variant-numeric: tabular-nums; white-space: nowrap; }
.comparison tbody th { white-space: normal; min-width: 112px; }
th { color: #475569; font-weight: 600; }
.target { background: #ecfdf5; }
.more summary { cursor: pointer; font-weight: 600; font-size: 0.85rem; color: #475569; }

@media (max-width: 1024px) {
  .workbench-grid { grid-template-columns: 1fr; }
  .control-col { position: static; }
  .metrics { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .replan-compare { grid-template-columns: 1fr; }
}
</style>
