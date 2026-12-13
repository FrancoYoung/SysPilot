<script setup>
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import { init, use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import DecisionFlow from './components/DecisionFlow.vue'
import ExperimentHistory from './components/ExperimentHistory.vue'
import ExperimentFocus from './components/ExperimentFocus.vue'
import { actionText, autoStages, buildMarkdownReport, change, downloadMarkdown, outcome, priorities as priorityLabels } from './experiment'
import ProcessSpace from './components/ProcessSpace.vue'

use([LineChart, GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, CanvasRenderer])

const activeTab = ref('workbench') // 'workbench' | 'history' | 'processes'
const spaceMode = ref('focus')
const replayKey = ref('')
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
  MIGRATE_BACKGROUND_CORES: '迁移后台进程',
  TRIM_BACKGROUND_MEMORY: '内存工作集修剪 + 低内存优先级',
  ISOLATE_AND_TRIM: '迁核与工作集修剪',
  UPGRADE_BACKGROUND: '提高后台优先级',
  RESTORE_BACKGROUND: '恢复后台优先级',
  NO_OP: '保持现状 / 观察建议',
  INSUFFICIENT_DATA: '采样不足',
}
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
  apply: '正在重新应用已验证的策略…',
  revert: '正在取消执行并恢复设置…',
  stop: '正在恢复调度设置，随后停止负载…',
}
const agents = { deepseek: 'DeepSeek', langgraph: 'LangGraph 本地规则', rules: '本地规则' }
const comparisonStages = { baseline: '无压力基线', pressure: '后台施压（调整前）', applied: '策略持续执行中', recovery: '解除压力后' }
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
const execution = computed(() => experiment.value?.trial?.execution)
const executing = computed(() => ['active', 'restore_failed'].includes(execution.value?.status))
const verified = computed(() => experiment.value?.can_apply && !requiredTaskExited.value
  && !experiment.value.processes.some(row => !row.running)
  && (!proposal.value || proposal.value.analysis_id === trial.value?.analysis_id))
const trialElapsedSeconds = computed(() => {
  if (!trialRunning.value || !trial.value?.started_at) return 0
  const dur = trial.value.duration_seconds ?? 5
  const sec = (nowTick.value - Date.parse(trial.value.started_at)) / 1000
  return Math.max(0, Math.min(dur, Math.floor(sec)))
})

const canTrial = computed(() => proposal.value?.analysis_id && proposal.value.intent && !proposal.value.clarification
  && proposal.value.targets.length && samplesReady.value
  && experiment.value?.phase === proposal.value.evidence.phase && !requiredTaskExited.value
  && !executing.value && !trialRunning.value && trial.value?.restored !== false && trial.value?.analysis_id !== proposal.value.analysis_id)
const pendingPlan = computed(() => canTrial.value ? proposal.value : null)
const targets = computed(() => new Map(pendingPlan.value?.targets.map(row => [row.pid, row]) ?? []))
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

const autoStageRows = computed(() => autoStages(automatic.value))
const comparison = computed(() => experiment.value?.comparison ?? summary.value?.comparison)
const requiredTaskExited = computed(() => experiment.value?.processes.some(row => row.role !== 'background' && !row.running))
const sampling = computed(() => experiment.value && !experiment.value.window_ready && !requiredTaskExited.value)
const samplesReady = computed(() => experiment.value?.foreground_p95_ms != null && experiment.value?.periodic_tasks != null)
const showIntent = computed(() => !executing.value && !experiment.value?.auto && !requiredTaskExited.value && experiment.value?.phase !== 'recovery')
const canAnalyze = computed(() => showIntent.value && connected.value && !busy.value && !trialRunning.value
  && Boolean(intentText.value.trim()) && (experiment.value?.phase !== 'pressure' || samplesReady.value))

const sampledSeconds = computed(() => {
  const { observed_at, window_started_at, window_seconds } = experiment.value
  const seconds = (Date.parse(observed_at) - Date.parse(window_started_at)) / 1000
  return Math.max(0, Math.min(window_seconds, Math.floor(seconds)))
})

const stage = computed(() => {
  const round = experiment.value
  if (!round) return summary.value ? '本轮实验已完成' : 'Agent 场景调度台'
  if (round.auto) return '自动对照'
  if (execution.value?.status === 'restore_failed') return '恢复未完成'
  if (requiredTaskExited.value) return '实验任务已退出'
  if (executing.value) return '策略持续执行中'
  if (trialRunning.value) return '正在验证策略'
  if (verified.value) return execution.value?.status === 'restored' ? '已取消执行' : '试跑达标，等待执行'
  if (round.phase === 'idle') return samplesReady.value ? '基线标定完成' : '正在采集无压力基线'
  if (round.phase === 'recovery') return round.foreground_p95_ms == null ? '正在采集恢复数据' : '对照验证已完成'
  return samplesReady.value ? '多维负载竞争中' : '正在采集竞争数据'
})

const stageHint = computed(() => {
  const round = experiment.value
  if (!connected.value) return '正在连接本地实验服务…'
  if (round?.auto) return round.auto.message
  if (!round) {
    if (!summary.value) return '自动对照约 18 秒。也可以开启手动沙箱，自选场景与压力。'
    return summary.value.auto?.message ?? '实验已结束。可回看本轮快照或查看历史记录。'
  }
  if (requiredTaskExited.value) return '前台或定时任务已退出，请结束本轮实验后重试。'
  if (execution.value?.status === 'restore_failed') return '部分设置未恢复，请重试取消执行或结束实验。'
  if (executing.value) return '取消执行会恢复设置并保留压力。结束实验会先恢复设置，再停止全部负载。'
  if (trialRunning.value) return '试跑后自动恢复。达标后可选择持续执行。'
  if (round.can_apply == null && round.phase === 'pressure' && trial.value?.report?.status === 'met') {
    return '当前服务尚未支持持续执行。请在本轮结束后重启 SysPilot。'
  }
  if (verified.value) return '执行后将持续生效，直到取消执行、解除压力或结束实验。'
  if (round.phase === 'idle') return samplesReady.value
    ? `无压力基线已就绪。点击「施加 CPU + 内存压力」制造真实资源竞争。`
    : '已完成算力自校准，正在等待无压力基线窗口…'
  if (round.phase === 'pressure') return samplesReady.value
    ? '选择场景或输入目标，预览建议后授权试跑。'
    : '正在采集高压竞争指标，完成后即可调用 Agent 规划并试跑。'
  return sampling.value ? '后台负载已停止，正在采集恢复数据…' : '压力已解除，可查看前后对照与指标曲线。'
})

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

function exportCurrentReport() {
  const auto = automatic.value
  const last = experiment.value ?? summary.value?.last
  const t = trial.value
  if (!auto && !last) return
  const record = auto
    ? {
        id: auto.id ?? last?.id,
        mode: 'auto',
        core: last?.core,
        workers: 2,
        window: last?.window_seconds ?? 3,
        decision: auto.replan ? 'ISOLATE_AND_TRIM' : (auto.diagnosis?.decision ?? 'DOWNGRADE_BACKGROUND'),
        samples: auto.samples,
        diagnosis: auto.diagnosis,
        attempt_1: auto.attempt_1,
        replan: auto.replan,
        verdict: auto.verdict,
        rates: auto.verdict ? { gain: auto.verdict.gain, loss: auto.verdict.loss } : null,
        memory_freed_mb: auto.verdict?.memory_freed_mb,
        message: auto.message,
        targets: (auto.pids ?? []).map(pid => ({
          pid,
          priority: 'Normal',
          suggested_priority: auto.replan ? 'Normal' : 'Below Normal',
          core: last?.core,
          suggested_core: auto.replan?.target_core,
          trim_memory: Boolean(auto.replan),
          readback: 'Normal',
          readback_core: last?.core,
        })),
      }
    : {
        id: last?.id,
        mode: 'manual',
        core: last?.core,
        workers: last?.processes?.filter(r => r.role === 'background').length ?? pressureWorkers.value,
        window: last?.window_seconds ?? 5,
        decision: t?.decision ?? 'NO_OP',
        intent: t?.intent,
        execution: t?.execution,
        targets: t?.targets ?? [],
        message: t?.report?.summary ?? stageHint.value,
        rates: (t?.before && t?.after && t.before.foreground_p95_ms && t.before.background_tasks_per_second)
          ? {
              gain: (t.before.foreground_p95_ms - t.after.foreground_p95_ms) * 100 / t.before.foreground_p95_ms,
              loss: (t.before.background_tasks_per_second - t.after.background_tasks_per_second) * 100 / t.before.background_tasks_per_second,
            }
          : null,
        memory_freed_mb: (t?.before?.background_memory_mb != null && t?.after?.background_memory_mb != null)
          ? Math.round((t.before.background_memory_mb - t.after.background_memory_mb) * 10) / 10
          : null,
        samples: {
          idle: comparison.value?.baseline,
          pressure: t?.before ?? comparison.value?.pressure,
          adjusted: t?.after,
          applied: comparison.value?.applied,
          recovery: comparison.value?.recovery,
        },
      }
  const shortId = (record.id || 'session').slice(0, 8)
  downloadMarkdown(`syspilot-report-${shortId}.md`, buildMarkdownReport(record, decisions))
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

let fetchingProcesses = false
async function fetchProcesses() {
  if (fetchingProcesses) return
  fetchingProcesses = true
  try {
    const res = await fetch('/api/processes')
    if (res.ok) processSnapshot.value = await res.json()
  } catch { /* keep last snapshot on transient error */ }
  finally { fetchingProcesses = false }
}

function confirmAuto() {
  if (window.confirm(
    '一键智能对照将按以下闭环运行（约 18 秒，全自动安全恢复）：\n'
    + '1. 标定前台算力并采集 3 秒无压力基线；\n'
    + '2. 同核启动 2 个后台进程（共约 320 MiB 驻留内存）采集竞争基线；\n'
    + '3. 先试跑策略 A（同核降低优先级）；若吞吐损失超 15%，自动回滚并按本地规则试跑策略 B（迁核 + 降低内存优先级 + 修剪工作集）；\n'
    + '4. 复测达标后短时保留，最后恢复全部原设置并做同压力对照后停止。是否开始？',
  )) {
    action('auto')
  }
}

async function finishedAuto(snapshot) {
  const round = experiment.value
  if (snapshot || !round?.auto) return null
  const report = await request('/auto-result', {})
  return report?.id === round.id ? report : { ...round.auto, status: 'unknown', message: '实验已结束，未取得最终结果。' }
}

function update(snapshot, report = null) {
  const previous = experiment.value
  if ((!snapshot && previous) || (snapshot?.trial?.saved && snapshot.trial.analysis_id !== previous?.trial?.analysis_id)
    || (snapshot?.trial?.saved && !previous?.trial?.saved)) archiveRevision.value++
  if (!snapshot && previous) {
    summary.value = {
      auto: report,
      last: previous,
      periodic_interval_seconds: previous.periodic_interval_seconds,
      periodic_deadline_ms: previous.periodic_deadline_ms,
      comparison: {
        baseline: previous.comparison?.baseline ?? { foreground_p95_ms: previous.baseline_p95_ms },
        pressure: previous.comparison?.pressure ?? history.findLast(point => point.phase === 'pressure' && point.foreground_p95_ms != null),
        applied: previous.comparison?.applied ?? null,
        recovery: previous.comparison?.recovery ?? history.findLast(point => point.phase === 'recovery' && point.foreground_p95_ms != null),
      },
      trial: previous.trial?.status === 'running' ? null : previous.trial,
    }
    lastPreview.value = null
    previewError.value = ''
    spaceMode.value = 'focus'
    if (activeTab.value === 'processes') activeTab.value = 'workbench'
    if (activeTab.value === 'workbench') nextTick(() => workflowTitle.value?.focus({ preventScroll: true }))
  } else if (snapshot && snapshot.id !== previous?.id) {
    spaceMode.value = 'focus'
    replayKey.value = ''
    history.length = 0
    summary.value = null
    lastPreview.value = null
    previewError.value = ''
  } else if (snapshot && (snapshot.phase !== previous.phase || snapshot.baseline_p95_ms !== previous.baseline_p95_ms)) {
    lastPreview.value = null
  }
  if (!snapshot && !previous) return
  if (snapshot && !history.some(point => point.observed_at === snapshot.observed_at)) {
    const executionState = snapshot.trial?.execution?.status
    const event = snapshot.phase !== previous?.phase ? phaseMarkers[snapshot.phase] :
      executionState && executionState !== previous?.trial?.execution?.status ?
        ({ active: '持续执行', restored: '取消执行', restore_failed: '恢复异常', failed: '执行失败' })[executionState] :
      snapshot.trial?.status !== previous?.trial?.status ? (snapshot.trial?.status === 'running' ? '开始试跑' :
        snapshot.trial?.restored ? '恢复设置' : '恢复待核验') : null
    history.push({ observed_at: snapshot.observed_at, event,
      eventTime: snapshot.phase !== previous?.phase ? snapshot.phase_started_at : snapshot.observed_at,
      phase: snapshot.phase, foreground_p95_ms: snapshot.foreground_p95_ms,
      background_tasks_per_second: snapshot.background_tasks_per_second })
    if (history.length > 120) history.shift()
  }
  experiment.value = snapshot
  updateChart()
}

function updateChart() {
  if (!chart) return
  const stages = autoStageRows.value.filter(row => row.sample)
  const auto = Boolean(automatic.value)
  const series = key => auto ? stages.map(row => row.sample[key] ?? null)
    : history.map(point => [point.observed_at, point[key]])
  chart.setOption({
    xAxis: auto ? { type: 'category', data: stages.map(row => row.label) } : { type: 'time', data: [] },
    series: [
      {
        data: series('foreground_p95_ms'),
        markLine: {
          symbol: 'none', label: { formatter: '{b}', fontSize: 11 },
          data: auto ? [] : history.filter(p => p.event).map(p => ({ name: p.event, xAxis: p.eventTime })),
        },
      },
      { data: series('background_tasks_per_second') },
    ],
  })
}

async function poll() {
  if (busy.value || polling) return
  polling = true
  const currentRevision = revision
  try {
    void fetchProcesses()
    const result = await request('')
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
    if (name === 'stop') {
      body = { experiment_id: experiment.value.id }
      // Older services return 204 without the post-restoration snapshot.
      if (experiment.value.can_apply == null && trialRunning.value) {
        try { update(await request('/trial-cancel', {})) }
        catch { /* Always allow emergency stop. */ }
      }
    }
    const response = await request(`/${name}`, body)
    // The stop endpoint captures restored settings before it removes the workers.
    if (name === 'stop' && response?.final_snapshot) {
      const final = response.final_snapshot
      update(final)
      if (final.trial?.execution?.status === 'restore_failed' || final.trial?.restored === false) {
        error.value = '部分调度设置未能确认恢复，已停止实验负载。'
      }
    }
    const result = name === 'stop' ? null : response
    connected.value = true
    if (name === 'preview') {
      if (result.evidence.id === experiment.value?.id && body.intent === intentText.value.trim()) {
        lastPreview.value = result
        if (result.targets.length) spaceMode.value = 'focus'
      }
    } else {
      if (name === 'apply') {
        clearProposal()
        spaceMode.value = 'focus'
      }
      update(result, await finishedAuto(result))
      void fetchProcesses()
      await nextTick()
      if (name === 'start' || name === 'auto') window.scrollTo({ top: 0, behavior: 'instant' })
      if (name === 'trial') trialTitle.value?.focus({ preventScroll: true })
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
  if (chart) { chart.resize(); updateChart(); return }
  chart = init(timeline.value)
  chart.setOption({
    animation: false,
    color: ['#0d9488', '#3b82f6'],
    tooltip: { trigger: 'axis' },
    legend: { bottom: 2 },
    grid: { top: 34, bottom: 52, left: 52, right: 56 },
    xAxis: { type: 'time' },
    yAxis: [{ type: 'value', name: '毫秒' }, { type: 'value', name: '任务/秒' }],
    series: [
      { name: '前台 P95 延迟', type: 'line', yAxisIndex: 0, showSymbol: true, symbolSize: 5, connectNulls: false, smooth: false },
      { name: '后台吞吐量', type: 'line', yAxisIndex: 1, showSymbol: true, symbolSize: 5, connectNulls: false, smooth: false, lineStyle: { type: 'dashed' } },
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
          <span class="brand-tag">智能调度实验室</span>
        </div>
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
          <span v-if="healthInfo?.win32_supported" class="cap-badge ready" title="支持 Windows 原生调度接口">
            Win32 原生调度
          </span>
        </div>
      </div>
    </header>

    <!-- Main Workbench View -->
    <div v-show="activeTab === 'workbench'" class="workbench-grid">
        <DecisionFlow
          :round="experiment"
          :auto="proposal || busy === 'preview' || previewError ? null : automatic"
          :plan="proposal" :finished="Boolean(summary)"
          :replay-key="spaceMode === 'focus' ? replayKey : ''"
          :trial="trial"
          :busy="busy"
          :error="previewError || error"
          :connected="connected"
          :engines="agents"
          :priorities="priorityLabels"
          :decisions="decisions"
          @update:replay-key="key => { spaceMode = 'focus'; replayKey = key }"
        />
      <!-- Left Column: Agent Scenario Control & Strategy Planning -->
      <aside class="control-col">
        <section class="panel workflow" aria-labelledby="workflow-title">
          <div class="workflow-top">
            <h2 id="workflow-title" ref="workflowTitle" tabindex="-1" aria-live="polite">{{ stage }}</h2>
          </div>
          <p class="stage-hint">{{ stageHint }}</p>

          <div v-if="sampling" class="sampling">
            <progress :value="sampledSeconds" :max="experiment.window_seconds" aria-label="当前阶段采样进度"></progress>
            <span>{{ sampledSeconds }} / {{ experiment.window_seconds }} 秒</span>
          </div>

          <div class="controls">
            <template v-if="!experiment">
              <button class="hero-btn" :disabled="Boolean(busy) || !connected" @click="confirmAuto">
                一键智能对照
              </button>
              <button class="secondary" :disabled="Boolean(busy) || !connected" @click="action('start', { headless: headlessStart })">
                启动手动沙箱
              </button>
            </template>
            <template v-else>
              <button v-if="executing" class="primary-alt full-btn" :disabled="Boolean(busy) || !connected"
                @click="action('revert', { analysis_id: trial.analysis_id })">
                {{ execution.status === 'restore_failed' ? '重试取消执行' : '取消执行' }}
              </button>
              <button v-else-if="verified" class="hero-btn" :disabled="Boolean(busy) || !connected"
                @click="action('apply', { analysis_id: trial.analysis_id })">
                执行已验证策略
              </button>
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
            <summary>手动沙箱参数</summary>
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
              <textarea
                id="scheduling-intent"
                v-model="intentText"
                rows="2"
                maxlength="300"
                placeholder="例如：开会共享屏幕，后台别把界面卡住，但也别杀后台"
                :disabled="Boolean(busy) || trialRunning"
                @input="clearProposal"
                @keydown.enter.exact.prevent="analyzeIntent"
              ></textarea>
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
        <section v-if="pendingPlan || (proposal && !proposal.targets.length) || busy === 'preview' || previewError" class="panel strategy-panel" aria-labelledby="strategy-title">
          <div v-if="canTrial" class="strategy-options">
            <button :disabled="Boolean(busy) || !connected" @click="runTrial">授权试跑 {{ experiment.window_seconds }} 秒 · {{ targets.size }} 个进程</button>
            <button class="secondary" :disabled="Boolean(busy)" @click="clearProposal">放弃</button>
          </div>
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
        </section>

        <!-- Manual Trial Status Card -->
        <section v-if="trial" class="panel trial-panel" aria-labelledby="trial-title">
          <div class="trial-head">
            <h3 id="trial-title" ref="trialTitle" tabindex="-1">{{ executing || (proposal && trial.analysis_id !== proposal.analysis_id) ? '上次试跑结果' : '策略试跑验证' }}</h3>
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
            P95 改善中位数 <strong>{{ memory.gain.toFixed(1) }}%</strong> · <strong>{{ change('吞吐中位数', -memory.loss) }}</strong>
          </p>
          <p class="note">{{ memory.message }}</p>
          <button v-if="memory.reference" type="button" class="link-btn" @click="jumpToHistory(memory.reference)">
            查看匹配实验 #{{ memory.reference.slice(0, 8) }} →
          </button>
        </section>
      </aside>

      <div class="stage-col">
        <div v-if="experiment || summary" class="space-switch" role="group" aria-label="进程视图">
          <button :aria-pressed="spaceMode === 'focus'" @click="spaceMode = 'focus'">实验聚焦</button>
          <button :aria-pressed="spaceMode === 'system'" @click="spaceMode = 'system'">全机观察</button>
          <span>{{ spaceMode === 'system' ? '全机实时负载' : experiment ? '只显示本轮受管进程' : '本轮快照 · 负载已停止' }}</span>
        </div>
        <ExperimentFocus v-if="experiment || summary" :key="experiment?.id ?? summary?.last.id" v-show="spaceMode === 'focus'"
          :round="experiment" :summary="summary" :auto="automatic" :trial="trial"
          :preview="pendingPlan" v-model:replay-key="replayKey" :loads="processSnapshot?.core_cpu_percents" />
        <ProcessSpace v-show="(!experiment && !summary) || spaceMode === 'system'"
          :process-snapshot="processSnapshot" :experiment="experiment"
          :proposal="pendingPlan" :trial="trial" :connected="connected" />
        <section v-if="experiment || summary" class="panel ux-sandbox" aria-label="阶段对照与指标趋势">
          <div v-if="automatic?.attempt_1 && automatic?.replan" class="replan-compare">
            <div class="replan-card fail">
              <span class="rc-tag">A · 同核降优，已回滚</span>
              <p>{{ outcome(automatic.attempt_1.verdict) }}</p>
            </div>
            <div class="replan-card" :class="{ pass: automatic.replan.verdict?.keep, fail: automatic.replan.verdict?.keep === false }">
              <span class="rc-tag">B · 迁至 CPU {{ automatic.replan.target_core }} 并修剪工作集</span>
              <p>{{ automatic.replan.verdict ? outcome(automatic.replan.verdict) : experiment ? '正在复测' : '无完整结果' }}</p>
            </div>
          </div>
          <!-- Comparison Table -->
          <div v-if="automatic || comparison" class="comparison">
            <div class="comparison-head">
              <h3>{{ automatic ? '阶段对照 · 相对同核竞争' : '负载对照' }}</h3>
              <button v-if="summary || automatic?.status === 'completed' || trial?.after" type="button" class="secondary mini-btn" @click="exportCurrentReport">
                导出实验报告 (.md)
              </button>
            </div>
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
                  <template v-for="(label, key) in comparisonStages" :key="key">
                    <tr v-if="key !== 'applied' || comparison.applied" :class="{ good: key === 'applied' }">
                      <th>{{ label }}</th>
                      <td>{{ formatMetric(comparison[key]?.foreground_p95_ms, 'ms', '—') }}</td>
                      <td>{{ formatMetric(comparison[key]?.background_tasks_per_second, '任务/秒', '—') }}</td>
                      <td>{{ formatMetric(comparison[key]?.background_memory_mb, 'MiB', '—') }}</td>
                      <td :class="{ missed: comparison[key]?.periodic_misses > 0 }">{{ formatMisses(comparison[key]) }}</td>
                    </tr>
                  </template>
                </tbody>
              </table>
            </div>
          </div>

          <!-- Trend Chart: Expanded by default during/after experiment -->
          <div class="chart-wrap">
            <div class="chart-head">
              <h3>{{ automatic ? '分阶段测量值' : '实时指标趋势' }}</h3>
              <span v-if="experiment?.foreground_tasks_per_second" class="note">
                前台速率 {{ experiment.foreground_tasks_per_second }} 任务/秒
              </span>
            </div>
            <div ref="timeline" class="timeline" role="img" aria-label="前台 P95 延迟与后台吞吐量时间线"></div>
          </div>
        </section>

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
              <th>CPU 优先级</th><th>待执行建议</th><th>内存优先级</th><th>EcoQoS</th><th>状态</th>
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
              <td>{{ targets.get(row.pid)?.created_at === row.created_at ? actionText(targets.get(row.pid)) : '—' }}</td>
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
  overflow-anchor: none;
  width: min(1540px, calc(100% - 32px));
  margin: 12px auto 40px;
}

.top-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 12px;
}

.brand-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
h1 { margin: 0; font-size: 1.55rem; font-weight: 800; letter-spacing: -0.02em; color: #0f172a; }
.brand-tag { font-size: 0.78rem; font-weight: 600; color: #0f766e; background: #ccfbf1; padding: 3px 10px; border-radius: 999px; }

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
  grid-template-columns: clamp(282px, 24%, 336px) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}

.control-col { display: flex; flex-direction: column; gap: 14px; position: sticky; top: 14px; }
.stage-col { display: flex; flex-direction: column; gap: 14px; min-width: 0; }

.panel {
  padding: 15px 16px;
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

.controls { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
button, select, input { box-sizing: border-box; font: inherit; min-height: 36px; padding: 6px 12px; border: 1px solid #cbd5e1; border-radius: 9px; font-size: 0.86rem; }
button { background: #0f766e; color: #fff; border-color: #0f766e; font-weight: 600; cursor: pointer; transition: filter 0.15s ease; }
button:hover:enabled { filter: brightness(0.94); }
button.hero-btn { flex: 1 1 100%; background: linear-gradient(135deg, #0f766e, #2563eb); border: none; color: #fff; min-height: 40px; }
button.primary-alt.full-btn { flex-basis: 100%; }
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
.intent-entry { display: flex; gap: 6px; align-items: stretch; }
.intent-entry textarea { flex: 1 1 auto; min-width: 0; resize: vertical; line-height: 1.45; min-height: 52px; padding: 6px 10px; border: 1px solid #cbd5e1; border-radius: 9px; font: inherit; font-size: 0.84rem; background: #fff; color: #1e293b; }
.intent-entry textarea:disabled { background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0; }
.comparison-head { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; margin-bottom: 4px; }
.comparison-head h3 { margin: 0; }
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
.trial-verdict { color: #0f172a; font-weight: 600; }
.trial-checks { margin: 6px 0; padding-inline-start: 1.2rem; font-size: 0.84rem; }
.memory-panel { background: #f8fafc; }
.memory-stat { color: #1e293b; font-size: 0.84rem; }

.workbench-grid > .decision-flow { grid-column:1/-1 }
.space-switch { display:flex; align-items:center; gap:6px; flex-wrap:wrap }
.space-switch button { border:1px solid #d1dbe6; color:#46586d; background:white; padding:4px 14px; min-height:32px; font-size:13px }
.space-switch [aria-pressed=true] { color:white; background:#164453; border-color:#164453 }
.space-switch span { margin-left:auto; color:#536981; font-size:12px }
.control-col { min-width:0; gap:10px }
.stage-col { gap:10px }
.strategy-options { display:flex; gap:6px; margin:0 0 10px }
.strategy-options button:first-child {flex:1}
button:focus-visible { outline:3px solid #3b82f6; outline-offset:2px }
.missed { color: #be123c !important; font-weight: 700; }
.replan-compare { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; align-items: center; margin-bottom: 12px; }
.replan-card { background:#f1f5f9; padding: 10px 12px; border-radius: 10px; font-size: 12.5px; }
.replan-card.fail { background: #fffbeb; border: 1px solid #fde68a; }
.replan-card.pass { background: #ecfdf5; border: 1px solid #a7f3d0; }
.rc-tag { display: inline-block; font-size: 11px; font-weight: 700; margin-bottom: 4px; color: #0f172a; }
.replan-card p { margin: 0; font-size: 12.5px; color: #334155; }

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

@media (max-width: 960px) {
  .workbench-grid { grid-template-columns: 1fr; }
  .control-col { position: static; }

  .replan-compare { grid-template-columns: 1fr; }
}
</style>
