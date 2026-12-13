<script setup>
import { computed, ref, watch } from 'vue'
import CoreHeatmap from './CoreHeatmap.vue'

const props = defineProps({
  processSnapshot: { type: Object, default: null },
  experiment: { type: Object, default: null },
  proposal: { type: Object, default: null },
  trial: { type: Object, default: null },
  connected: { type: Boolean, default: false },
})

const metricMode = ref('cpu') // 'cpu' | 'memory'
const cpuMode = ref('system') // 'system' | 'core'
const cpuThreshold = ref(1)
const memoryThreshold = ref(120) // MiB
const keepExperimentVisible = ref(true)
const groupByName = ref(true)
const roleFilter = ref('all')
const searchQuery = ref('')
const selectedKey = ref('')
const showFilterPanel = ref(false)
const paused = ref(false)
const frozenSnapshot = ref(null)

// Smooth layout & metric caches so bubbles never chaotically jump across polls
const positionCache = new Map()
const smoothValueCache = new Map()
const stableOrder = new Map()
let orderCounter = 0

const activeSnapshot = computed(() => (paused.value && frozenSnapshot.value ? frozenSnapshot.value : props.processSnapshot))

function togglePause() {
  if (!paused.value) {
    frozenSnapshot.value = props.processSnapshot
    paused.value = true
  } else {
    paused.value = false
    frozenSnapshot.value = null
  }
}

const thresholdPresets = computed(() => {
  if (metricMode.value === 'memory') return [50, 120, 250, 500]
  return cpuMode.value === 'core' ? [2, 5, 10, 20, 50] : [0.5, 1, 2, 5, 10]
})

function setMetricMode(mode) {
  if (metricMode.value === mode) return
  metricMode.value = mode
}

function setCpuMode(mode) {
  if (cpuMode.value === mode) return
  cpuMode.value = mode
  cpuThreshold.value = mode === 'core' ? 5 : 1
}

function activeValue(item) {
  if (metricMode.value === 'memory') return item.memoryMb ?? 0
  return cpuMode.value === 'core' ? item.coreCpu : item.cpu
}

function activeThreshold() {
  return metricMode.value === 'memory' ? memoryThreshold.value : cpuThreshold.value
}

const roleMeta = {
  foreground: { label: '前台任务', stroke: '#2563eb', fill: '#eff6ff', ring: '#bfdbfe', text: '#1d4ed8', dot: '#3b82f6' },
  background: { label: '后台任务', stroke: '#d97706', fill: '#fffbeb', ring: '#fde68a', text: '#b45309', dot: '#f59e0b' },
  periodic: { label: '定时任务', stroke: '#0d9488', fill: '#f0fdfa', ring: '#99f6e4', text: '#0f766e', dot: '#14b8a6' },
  other: { label: '其他进程', stroke: '#64748b', fill: '#f1f5f9', ring: '#dbe2ea', text: '#475569', dot: '#64748b' },
}

const priorityLabels = {
  Idle: '空闲',
  'Below Normal': '低于普通',
  Normal: '普通',
  'Above Normal': '高于普通',
  High: '高',
  Realtime: '实时',
}

const memPriorityLabels = { 1: '极低 (1)', 2: '低 (2)', 3: '较低 (3)', 4: '中低 (4)', 5: '正常 (5)' }

const friendlyNameMap = {
  'code.exe': 'VSCode', 'chrome.exe': 'Chrome', 'msedge.exe': 'Edge', 'firefox.exe': 'Firefox',
  'explorer.exe': 'Explorer', 'node.exe': 'Node', 'java.exe': 'Java', 'javaw.exe': 'Java',
  'python.exe': 'Python', 'pythonw.exe': 'Python', 'system': 'System', 'dwm.exe': 'DWM',
  'wechat.exe': 'WeChat', 'weixin.exe': 'WeChat', 'idea64.exe': 'IntelliJ', 'pycharm64.exe': 'PyCharm',
  'powershell.exe': 'PowerShell', 'pwsh.exe': 'PowerShell', 'windowsterminal.exe': 'Terminal',
  'searchhost.exe': 'Search', 'antigravity.exe': 'Antigravity',
}

function formatDisplayName(row) {
  if (row.role === 'foreground') return '前台任务'
  if (row.role === 'periodic') return '定时任务'
  if (row.role === 'background') return groupByName.value ? '后台批处理' : `后台 #${row.pid}`
  const raw = (row.name || `PID ${row.pid}`).trim()
  const lower = raw.toLowerCase()
  const base = friendlyNameMap[lower] ?? raw.replace(/\.exe$/i, '')
  const trimmed = base.length > 12 ? `${base.slice(0, 10)}…` : base
  return groupByName.value ? trimmed : `${trimmed} #${row.pid}`
}

const proposalTargetsByPid = computed(() => {
  const map = new Map()
  for (const target of props.proposal?.targets ?? []) map.set(target.pid, target)
  return map
})

const liveTrialActive = computed(() => props.trial?.execution?.status === 'active' || props.trial?.status === 'running' || ['adjusted', 'replan', 'kept'].includes(props.experiment?.phase))

const activePlanBanner = computed(() => {
  if (props.experiment?.phase === 'replan' || (props.experiment?.phase === 'kept' && props.experiment?.auto?.replan)) {
    const core = props.experiment.auto?.replan?.target_core
    return {
      tone: 'live',
      text: `Agent 策略 B 生效中：后台已隔离至 CPU ${core ?? '—'} + 内存工作集修剪（可切「按内存」查看气泡收缩）`,
    }
  }
  if (props.trial?.execution?.status === 'active') {
    return { tone: 'live', text: '已验证策略持续执行中。切回「实验聚焦」可查看受管进程的变化。' }
  }
  if (liveTrialActive.value && props.trial?.actions?.length) {
    return { tone: 'live', text: 'Agent 调度策略正在实时生效并复测中，受控气泡已标出执行动作。' }
  }
  if (props.proposal?.targets?.length) {
    return { tone: 'preview', text: `影子预览：以下虚线高亮气泡为 Agent 建议调度目标（尚未修改，点击左侧「试跑该策略」后执行）。` }
  }
  return null
})

function buildActionBadge(row, target) {
  // Prefer live applied state during execution; otherwise show shadow proposal preview
  if (row.is_experiment && row.role === 'background') {
    const ops = []
    if (row.core != null && row.original_core != null && row.core !== row.original_core) ops.push(`→ CPU ${row.core}`)
    if (row.eco_qos) ops.push('EcoQoS')
    if (row.memory_priority != null && row.memory_priority <= 2) ops.push('低内存优')
    if (row.priority && row.original_priority && row.priority !== row.original_priority) {
      ops.push(row.priority === 'Below Normal' || row.priority === 'Idle' ? '↓ 降优' : '↑ 提优')
    }
    if (ops.length) return { text: ops.slice(0, 2).join('·'), live: true }
  }
  if (row.is_experiment && row.role === 'periodic' && row.priority && row.original_priority && row.priority !== row.original_priority) {
    return { text: '↑ 提优', live: true }
  }
  if (target) {
    if (target.suggested_core != null && target.trim_memory) return { text: '拟:迁核+释内存', live: false }
    if (target.suggested_core != null) return { text: `拟:→ CPU ${target.suggested_core}`, live: false }
    if (target.trim_memory) return { text: '拟:释内存', live: false }
    if (target.suggested_priority && target.suggested_priority !== target.priority) {
      return {
        text: target.suggested_priority === 'Below Normal' || target.suggested_priority === 'Idle' ? '拟:↓ 降优' : '拟:↑ 提优',
        live: false,
      }
    }
  }
  return { text: '', live: false }
}

const rawProcesses = computed(() => {
  if (activeSnapshot.value?.processes?.length) return activeSnapshot.value.processes
  if (props.experiment?.processes?.length) {
    const logical = activeSnapshot.value?.logical_cpus || 1
    return props.experiment.processes.map(row => ({
      ...row,
      cpu_percent: row.cpu_percent == null ? 0 : Math.round((row.cpu_percent / logical) * 10) / 10,
      core_cpu_percent: row.cpu_percent ?? 0,
      is_experiment: true,
    }))
  }
  return []
})

const normalizedProcesses = computed(() => {
  const list = rawProcesses.value
  if (!groupByName.value) {
    return list.map(row => {
      const target = proposalTargetsByPid.value.get(row.pid)
      const badgeInfo = buildActionBadge(row, target)
      return {
        key: `${row.role}-${row.pid}`,
        displayName: formatDisplayName(row),
        rawName: row.name,
        role: row.role || 'other',
        pid: row.pid,
        pids: [row.pid],
        members: [row],
        count: 1,
        cpu: Number(row.cpu_percent ?? 0),
        coreCpu: Number(row.core_cpu_percent ?? 0),
        memoryMb: row.memory_mb,
        priority: row.priority || row.original_priority || 'Normal',
        originalPriority: row.original_priority || row.priority || 'Normal',
        memoryPriority: row.memory_priority,
        ecoQos: Boolean(row.eco_qos),
        core: row.core,
        originalCore: row.original_core,
        target,
        badge: badgeInfo.text,
        isLiveAdjusted: badgeInfo.live,
        isPreviewTarget: Boolean(target && !badgeInfo.live),
        running: row.running !== false,
        isExperiment: Boolean(row.is_experiment),
      }
    })
  }

  const groups = new Map()
  for (const row of list) {
    const role = row.role || 'other'
    const displayName = formatDisplayName(row)
    const groupKey = row.is_experiment ? `exp:${role}` : `other:${(row.name || '').toLowerCase()}`
    const target = proposalTargetsByPid.value.get(row.pid)
    const badgeInfo = buildActionBadge(row, target)
    const existing = groups.get(groupKey)
    if (!existing) {
      groups.set(groupKey, {
        key: groupKey,
        displayName,
        rawName: row.name,
        role,
        pid: row.pid,
        pids: [row.pid],
        members: [row],
        count: 1,
        cpu: Number(row.cpu_percent ?? 0),
        coreCpu: Number(row.core_cpu_percent ?? 0),
        memoryMb: row.memory_mb ?? 0,
        hasMemory: row.memory_mb != null,
        priority: row.priority || row.original_priority || 'Normal',
        originalPriority: row.original_priority || row.priority || 'Normal',
        memoryPriority: row.memory_priority,
        ecoQos: Boolean(row.eco_qos),
        core: row.core,
        originalCore: row.original_core,
        target,
        badge: badgeInfo.text,
        isLiveAdjusted: badgeInfo.live,
        isPreviewTarget: Boolean(target && !badgeInfo.live),
        running: row.running !== false,
        isExperiment: Boolean(row.is_experiment),
      })
    } else {
      existing.pids.push(row.pid)
      existing.members.push(row)
      existing.count += 1
      existing.cpu = Math.min(100, Math.round((existing.cpu + Number(row.cpu_percent ?? 0)) * 10) / 10)
      existing.coreCpu = Math.round((existing.coreCpu + Number(row.core_cpu_percent ?? 0)) * 10) / 10
      if (row.memory_mb != null) {
        existing.memoryMb = Math.round((existing.memoryMb + row.memory_mb) * 10) / 10
        existing.hasMemory = true
      }
      if (!existing.badge && badgeInfo.text) {
        existing.badge = badgeInfo.text
        existing.isLiveAdjusted = badgeInfo.live
        existing.isPreviewTarget = Boolean(target && !badgeInfo.live)
      }
      if (row.eco_qos) existing.ecoQos = true
      if (row.memory_priority != null && (existing.memoryPriority == null || row.memory_priority < existing.memoryPriority)) {
        existing.memoryPriority = row.memory_priority
      }
      if (row.running === false) existing.running = false
    }
  }
  return Array.from(groups.values()).map(item => ({
    ...item,
    memoryMb: item.hasMemory ? Math.round(item.memoryMb * 10) / 10 : null,
  }))
})

const totalAnalyzedCount = computed(() => activeSnapshot.value?.total_processes ?? rawProcesses.value.length)

const roleCounts = computed(() => {
  const counts = { all: 0, foreground: 0, background: 0, periodic: 0, other: 0 }
  const thresh = activeThreshold()
  for (const item of normalizedProcesses.value) {
    const pass = activeValue(item) >= thresh || (keepExperimentVisible.value && item.isExperiment)
    if (!pass) continue
    counts.all += 1
    if (counts[item.role] !== undefined) counts[item.role] += 1
  }
  return counts
})

const filteredProcesses = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const thresh = activeThreshold()
  const filtered = normalizedProcesses.value.filter(item => {
    const pass = activeValue(item) >= thresh || (keepExperimentVisible.value && item.isExperiment)
    if (!pass) return false
    if (roleFilter.value !== 'all' && item.role !== roleFilter.value) return false
    if (q) {
      const matchName = item.displayName.toLowerCase().includes(q) || (item.rawName || '').toLowerCase().includes(q)
      const matchPid = item.pids.some(pid => String(pid).includes(q))
      if (!matchName && !matchPid) return false
    }
    return true
  })

  return filtered
    .sort((a, b) => {
      if (a.isExperiment !== b.isExperiment) return a.isExperiment ? -1 : 1
      const diff = activeValue(b) - activeValue(a)
      if (diff !== 0) return diff
      return (b.memoryMb ?? 0) - (a.memoryMb ?? 0)
    })
    .slice(0, 14)
})

const visibleRawPidCount = computed(() => filteredProcesses.value.reduce((acc, item) => acc + item.count, 0))
const hiddenRawPidCount = computed(() => Math.max(0, totalAnalyzedCount.value - visibleRawPidCount.value))

// Keep pill order calm so pills don't jump under the user's cursor every second
const stablePills = computed(() => {
  for (const item of filteredProcesses.value) {
    if (!stableOrder.has(item.key)) stableOrder.set(item.key, orderCounter++)
  }
  return [...filteredProcesses.value].sort((a, b) => {
    if (a.isExperiment !== b.isExperiment) return a.isExperiment ? -1 : 1
    return (stableOrder.get(a.key) ?? 0) - (stableOrder.get(b.key) ?? 0)
  })
})

const CANVAS_W = 760
const CANVAS_H = 340

const packedBubbles = computed(() => {
  const items = filteredProcesses.value
  if (!items.length) return []

  const rawVals = items.map(item => activeValue(item))
  const maxVal = Math.max(
    metricMode.value === 'memory' ? 400 : (cpuMode.value === 'core' ? 50 : 18),
    ...rawVals,
  )
  const countFactor = items.length > 9 ? 0.84 : items.length > 6 ? 0.92 : 1

  const nodes = items.map((item, idx) => {
    const currentVal = activeValue(item)
    const cacheKey = `${metricMode.value}:${cpuMode.value}:${item.key}`
    const prevSmooth = smoothValueCache.get(cacheKey)
    const smoothed = prevSmooth == null ? currentVal : prevSmooth * 0.45 + currentVal * 0.55
    smoothValueCache.set(cacheKey, smoothed)

    const norm = Math.sqrt(Math.max(0.5, smoothed) / maxVal)
    const minR = 32 * countFactor
    const maxR = 72 * countFactor
    const r = Math.round((minR + norm * (maxR - minR)) * 10) / 10

    const cached = positionCache.get(item.key)
    let x, y
    if (cached) {
      x = cached.x
      y = cached.y
    } else {
      const angle = idx * 2.399963229728653
      const dist = idx === 0 ? 0 : 54 + Math.sqrt(idx) * 54
      x = CANVAS_W / 2 + Math.cos(angle) * dist * 1.38
      y = CANVAS_H / 2 + Math.sin(angle) * dist * 0.72
    }
    return { ...item, displayVal: currentVal, r, x, y }
  })

  const padding = 18
  const margin = 16
  for (let iter = 0; iter < 55; iter++) {
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i]
      a.x += (CANVAS_W / 2 - a.x) * 0.02
      a.y += (CANVAS_H / 2 - a.y) * 0.03
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j]
        let dx = b.x - a.x
        let dy = b.y - a.y
        let dist = Math.hypot(dx, dy)
        const minDist = a.r + b.r + padding
        if (dist < 0.01) { dx = 1; dy = 0; dist = 1 }
        if (dist < minDist) {
          const overlap = (minDist - dist) * 0.52
          const nx = dx / dist
          const ny = dy / dist
          a.x -= nx * overlap
          a.y -= ny * overlap
          b.x += nx * overlap
          b.y += ny * overlap
        }
      }
      const boundPad = a.r + margin
      a.x = Math.max(boundPad, Math.min(CANVAS_W - boundPad, a.x))
      a.y = Math.max(boundPad, Math.min(CANVAS_H - boundPad, a.y))
    }
  }

  for (const node of nodes) {
    positionCache.set(node.key, { x: node.x, y: node.y })
  }
  return nodes
})

watch(filteredProcesses, list => {
  if (!list.length) { selectedKey.value = ''; return }
  if (!list.some(item => item.key === selectedKey.value)) selectedKey.value = list[0].key
}, { immediate: true })

const selectedProcess = computed(() =>
  filteredProcesses.value.find(item => item.key === selectedKey.value) ?? filteredProcesses.value[0] ?? null,
)

function formatCpu(val) {
  if (val == null) return '0%'
  if (cpuMode.value === 'core' && groupByName.value && val > 100) {
    return `${(val / 100).toFixed(2)} 核`
  }
  return val >= 10 ? `${Math.round(val)}%` : `${Number(val).toFixed(1)}%`
}

function formatMemory(mb) {
  if (mb == null) return '—'
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GiB`
  return `${Math.round(mb)} MiB`
}

function formatNodeValue(item) {
  return metricMode.value === 'memory' ? formatMemory(item.memoryMb) : formatCpu(activeValue(item))
}

function formatPriority(label) {
  return priorityLabels[label] ?? label ?? '—'
}

function roleStyle(role) {
  return roleMeta[role] ?? roleMeta.other
}
</script>

<template>
  <section class="process-space panel" aria-labelledby="process-space-title">
    <div class="ps-header">
      <div class="ps-title-group">
        <h2 id="process-space-title">实时进程空间</h2>
        <div class="ps-segmented" role="tablist" aria-label="资源维度切换">
          <button
            type="button"
            role="tab"
            :aria-selected="metricMode === 'cpu'"
            class="seg-btn"
            :class="{ active: metricMode === 'cpu' }"
            @click="setMetricMode('cpu')"
          >
            按 CPU 占用
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="metricMode === 'memory'"
            class="seg-btn"
            :class="{ active: metricMode === 'memory' }"
            @click="setMetricMode('memory')"
          >
            按内存驻留 (RSS)
          </button>
        </div>
      </div>

      <div class="ps-status-right">
        <span v-if="activeSnapshot" class="sys-chip">
          总 CPU {{ activeSnapshot.system_cpu_percent }}% · 内存 {{ activeSnapshot.system_memory_percent }}%
        </span>
        <button type="button" class="pause-btn" :class="{ paused }" @click="togglePause">
          {{ paused ? '▶ 恢复实时' : '⏸ 暂停画面' }}
        </button>
      </div>
    </div>

    <div v-if="activeSnapshot" class="memory-overview">
      <strong>物理内存 {{ activeSnapshot.system_memory_percent }}%</strong>
      <progress :value="activeSnapshot.system_memory_percent" max="100" aria-label="物理内存使用率"></progress>
      <template v-if="activeSnapshot.memory_total_mb != null && activeSnapshot.memory_available_mb != null">
        <span>已用 {{ formatMemory(activeSnapshot.memory_total_mb - activeSnapshot.memory_available_mb) }}</span>
        <span>可用 {{ formatMemory(activeSnapshot.memory_available_mb) }}</span>
        <span>总计 {{ formatMemory(activeSnapshot.memory_total_mb) }}</span>
      </template>
    </div>

    <p v-if="activePlanBanner" class="plan-banner" :class="activePlanBanner.tone">
      {{ activePlanBanner.text }}
    </p>

    <div class="ps-toolbar">
      <div class="threshold-bar">
        <div v-if="metricMode === 'cpu'" class="cpu-mode-switch" role="group" aria-label="CPU 统计口径">
          <button type="button" class="mode-btn" :class="{ active: cpuMode === 'system' }" @click="setCpuMode('system')">
            整机占比
          </button>
          <button type="button" class="mode-btn" :class="{ active: cpuMode === 'core' }" @click="setCpuMode('core')">
            单核口径
          </button>
        </div>
        <span class="toolbar-label">{{ metricMode === 'memory' ? '内存阈值' : 'CPU 阈值' }}</span>
        <div class="preset-pills" role="group">
          <button
            v-for="preset in thresholdPresets"
            :key="preset"
            type="button"
            class="mini-pill"
            :class="{ active: (metricMode === 'memory' ? memoryThreshold : cpuThreshold) === preset }"
            @click="metricMode === 'memory' ? (memoryThreshold = preset) : (cpuThreshold = preset)"
          >
            ≥ {{ preset }}{{ metricMode === 'memory' ? ' MiB' : '%' }}
          </button>
        </div>
        <button
          type="button"
          class="filter-toggle-btn"
          :class="{ active: showFilterPanel || roleFilter !== 'all' || searchQuery }"
          @click="showFilterPanel = !showFilterPanel"
        >
          筛选{{ roleFilter !== 'all' || searchQuery ? ' · 已启用' : '' }}
        </button>
      </div>

      <div class="ps-constraint-summary">
        <span v-if="!activeSnapshot">
          正在采样本机系统进程与核心负载，请稍候…
        </span>
        <span v-else>
          扫描 <strong>{{ totalAnalyzedCount }}</strong> 个系统进程，当前展示 Top <strong>{{ filteredProcesses.length }}</strong> 组（共 {{ roleCounts.all }} 组达标，覆盖 {{ visibleRawPidCount }} 个进程）
        </span>
        <div class="quick-checks">
          <label class="check-chip">
            <input v-model="keepExperimentVisible" type="checkbox">
            <span>置顶实验进程</span>
          </label>
          <label class="check-chip">
            <input v-model="groupByName" type="checkbox">
            <span>合并同名进程</span>
          </label>
        </div>
      </div>

      <div v-if="showFilterPanel" class="ps-advanced-filter">
        <div class="role-tabs" role="group" aria-label="按进程类型筛选">
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'all' }" @click="roleFilter = 'all'">全部 ({{ roleCounts.all }})</button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'foreground' }" @click="roleFilter = 'foreground'">前台 ({{ roleCounts.foreground }})</button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'background' }" @click="roleFilter = 'background'">后台 ({{ roleCounts.background }})</button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'periodic' }" @click="roleFilter = 'periodic'">定时 ({{ roleCounts.periodic }})</button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'other' }" @click="roleFilter = 'other'">其他 ({{ roleCounts.other }})</button>
        </div>
        <div class="search-box">
          <input v-model="searchQuery" type="search" placeholder="搜索进程名称或 PID…" aria-label="搜索进程名称或 PID">
        </div>
      </div>
    </div>

    <div class="bubble-stage">
      <svg
        v-if="packedBubbles.length"
        class="bubble-svg"
        :viewBox="`0 0 ${CANVAS_W} ${CANVAS_H}`"
        role="img"
        aria-label="实时进程资源占用气泡图"
      >
        <g
          v-for="node in packedBubbles"
          :key="node.key"
          class="bubble-node"
          :class="{ selected: node.key === selectedKey, live: node.isLiveAdjusted, preview: node.isPreviewTarget }"
          :transform="`translate(${node.x}, ${node.y})`"
          tabindex="0"
          role="button"
          :aria-label="`${node.displayName}，${formatNodeValue(node)}`"
          @click="selectedKey = node.key"
          @keydown.enter.prevent="selectedKey = node.key"
          @keydown.space.prevent="selectedKey = node.key"
        >
          <circle
            class="outer-ring"
            :r="node.r + 6"
            fill="none"
            :stroke="node.isLiveAdjusted ? '#7c3aed' : node.key === selectedKey ? roleStyle(node.role).stroke : roleStyle(node.role).ring"
            :stroke-width="node.isLiveAdjusted || node.key === selectedKey ? 2.2 : 1.2"
            :stroke-dasharray="node.isPreviewTarget || node.isLiveAdjusted ? '5 3' : 'none'"
          />
          <circle
            class="main-circle"
            :r="node.r"
            :fill="roleStyle(node.role).fill"
            :stroke="node.isLiveAdjusted ? '#7c3aed' : roleStyle(node.role).stroke"
            :stroke-width="node.key === selectedKey ? 2.8 : 2"
          />
          <text
            class="bubble-name"
            :y="node.badge ? -11 : -5"
            text-anchor="middle"
            :font-size="Math.max(11, Math.min(16, node.r * 0.25))"
          >
            {{ node.displayName }}
          </text>
          <text
            class="bubble-cpu"
            :y="node.badge ? 8 : 14"
            text-anchor="middle"
            :fill="roleStyle(node.role).text"
            :font-size="Math.max(11.5, Math.min(18, node.r * 0.27))"
          >
            {{ formatNodeValue(node) }}
          </text>
          <g v-if="node.badge" :transform="`translate(0, ${Math.min(node.r + 2, 24)})`">
            <rect
              :x="-Math.max(46, node.badge.length * 5.2 + 10)"
              y="-9"
              :width="Math.max(92, node.badge.length * 10.4 + 20)"
              height="18"
              rx="9"
              :fill="node.isLiveAdjusted ? '#7c3aed' : '#0f766e'"
            />
            <text class="bubble-pill-text" y="3.5" text-anchor="middle">{{ node.badge }}</text>
          </g>
        </g>
      </svg>

      <div v-else-if="!activeSnapshot" class="bubble-empty loading-skeleton">
        <p class="empty-title">正在初始化系统采样与核心负载…</p>
        <p class="empty-sub">首次连接正在建立 CPU 时间片与内存基线，约 1–2 秒内自动呈现。</p>
      </div>

      <div v-else class="bubble-empty">
        <p class="empty-title">当前阈值下没有匹配的活跃进程</p>
        <p class="empty-sub">可以调低阈值，或在左侧启动沙箱/一键智能对照观察真实竞争与内存释放。</p>
        <button
          type="button"
          class="mini-pill active"
          @click="cpuThreshold = 0.5; memoryThreshold = 50; roleFilter = 'all'; searchQuery = ''"
        >
          放宽筛选条件
        </button>
      </div>

      <div class="ps-legend" aria-label="进程类型图例">
        <span v-for="(meta, key) in roleMeta" :key="key" class="legend-item">
          <i class="legend-dot" :style="{ background: meta.dot }"></i>
          {{ meta.label }}
        </span>
      </div>
    </div>

    <CoreHeatmap
      v-if="activeSnapshot?.core_cpu_percents?.length"
      :loads="activeSnapshot.core_cpu_percents"
      :bound-core="experiment?.core"
      :isolated-cores="experiment?.isolated_cores"
      :connected="connected"
    />

    <div v-if="stablePills.length" class="ps-detail-area">
      <div class="ps-pills" role="listbox" aria-label="可见进程列表">
        <button
          v-for="item in stablePills"
          :key="item.key"
          type="button"
          role="option"
          :aria-selected="item.key === selectedKey"
          class="proc-pill"
          :class="{ active: item.key === selectedKey }"
          @click="selectedKey = item.key"
        >
          <span class="pill-dot" :style="{ background: roleStyle(item.role).dot }"></span>
          {{ item.displayName }}
          <span class="pill-cpu">{{ formatNodeValue(item) }}</span>
        </button>
      </div>

      <div v-if="selectedProcess" class="ps-detail-card">
        <div class="detail-top">
          <div class="detail-name-wrap">
            <span class="detail-name">{{ selectedProcess.displayName }}</span>
            <span class="detail-role-tag" :style="{ background: roleStyle(selectedProcess.role).fill, color: roleStyle(selectedProcess.role).text, borderColor: roleStyle(selectedProcess.role).ring }">
              {{ roleStyle(selectedProcess.role).label }}
            </span>
            <span v-if="selectedProcess.ecoQos" class="eco-tag">Windows EcoQoS</span>
            <span v-if="selectedProcess.rawName" class="detail-raw">{{ selectedProcess.rawName }}</span>
          </div>
          <span class="detail-pid">
            PID: {{ selectedProcess.pid }}
            <template v-if="selectedProcess.count > 1"> · 共 {{ selectedProcess.count }} 个进程</template>
          </span>
        </div>

        <div class="detail-metrics">
          <div class="detail-metric">
            <span class="dm-label">CPU 占用</span>
            <span class="dm-value">{{ formatCpu(cpuMode === 'core' ? selectedProcess.coreCpu : selectedProcess.cpu) }}</span>
            <span class="dm-sub">整机 {{ selectedProcess.cpu.toFixed(1) }}% · 合计 {{ selectedProcess.coreCpu.toFixed(1) }}% 单核</span>
          </div>
          <div class="detail-metric">
            <span class="dm-label">驻留内存 (RSS)</span>
            <span class="dm-value">{{ formatMemory(selectedProcess.memoryMb) }}</span>
            <span v-if="selectedProcess.memoryPriority != null" class="dm-sub">
              内存优先级：{{ memPriorityLabels[selectedProcess.memoryPriority] ?? selectedProcess.memoryPriority }}
            </span>
          </div>
          <div class="detail-metric">
            <span class="dm-label">CPU 优先级</span>
            <span class="dm-value dm-priority">{{ formatPriority(selectedProcess.priority) }}</span>
            <span v-if="selectedProcess.isExperiment" class="dm-sub">
              核心绑定：CPU {{ selectedProcess.core ?? '—' }}
              <template v-if="selectedProcess.originalCore != null && selectedProcess.core !== selectedProcess.originalCore">
                （原 CPU {{ selectedProcess.originalCore }}）
              </template>
            </span>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.process-space { padding: 18px 20px 16px; }
.ps-header { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.ps-title-group { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.ps-title-group h2 { margin: 0; font-size: 1.08rem; font-weight: 700; color: #0f172a; }
.ps-segmented { display: inline-flex; padding: 2px; background: #f1f5f9; border-radius: 999px; gap: 2px; }
.seg-btn { min-height: 28px; padding: 3px 12px; border: none; border-radius: 999px; background: transparent; color: #64748b; font-size: 12.5px; font-weight: 500; cursor: pointer; }
.seg-btn.active { background: #fff; color: #0f172a; font-weight: 600; box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08); }
.ps-status-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sys-chip { font-size: 12px; color: #475569; background: #f1f5f9; padding: 4px 10px; border-radius: 999px; font-variant-numeric: tabular-nums; }
.pause-btn { min-height: 28px; padding: 3px 10px; border-radius: 999px; border: 1px solid #cbd5e1; background: #fff; color: #334155; font-size: 12px; font-weight: 600; cursor: pointer; }
.pause-btn.paused { border-color: #d97706; background: #fffbeb; color: #b45309; }

.memory-overview { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 14px; margin-bottom: 12px; padding: 8px 12px; background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; color: #334155; font-size: 12.5px; font-variant-numeric: tabular-nums; }
.memory-overview progress { flex: 1 1 110px; min-width: 0; height: 8px; accent-color: #0d9488; }

.plan-banner { margin: 0 0 10px; padding: 8px 12px; border-radius: 10px; font-size: 12.5px; font-weight: 500; }
.plan-banner.preview { background: #f0fdfa; border: 1px solid #99f6e4; color: #115e59; }
.plan-banner.live { background: #f5f3ff; border: 1px solid #ddd6fe; color: #5b21b6; }

.ps-toolbar { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border-radius: 10px; background: #f8fafc; border: 1px solid #edf1f5; margin-bottom: 10px; }
.threshold-bar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.cpu-mode-switch { display: inline-flex; padding: 2px; border-radius: 999px; background: #e2e8f0; gap: 2px; }
.mode-btn { min-height: 24px; padding: 2px 9px; border: none; border-radius: 999px; background: transparent; color: #475569; font-size: 11.5px; font-weight: 500; cursor: pointer; }
.mode-btn.active { background: #fff; color: #0f766e; font-weight: 600; }
.toolbar-label { font-size: 12px; font-weight: 600; color: #475569; }
.preset-pills, .role-tabs { display: flex; align-items: center; flex-wrap: wrap; gap: 5px; }
.mini-pill { min-height: 25px; padding: 2px 9px; border-radius: 999px; border: 1px solid #d8e0e8; background: #fff; color: #475569; font-size: 11.5px; font-weight: 500; cursor: pointer; }
.mini-pill.active { background: #111827; border-color: #111827; color: #fff; }
.filter-toggle-btn { margin-left: auto; min-height: 25px; padding: 2px 10px; border-radius: 999px; border: 1px solid #cbd5e1; background: #fff; color: #334155; font-size: 11.5px; cursor: pointer; }
.filter-toggle-btn.active { border-color: #0f766e; color: #0f766e; background: #f0fdfa; }

.ps-constraint-summary { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; font-size: 11.5px; color: #64748b; }
.ps-constraint-summary strong { color: #1e293b; }
.quick-checks { display: flex; gap: 12px; flex-wrap: wrap; }
.check-chip { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; color: #475569; }
.check-chip input { min-height: auto; padding: 0; margin: 0; accent-color: #0f766e; }
.ps-advanced-filter { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; padding-top: 8px; border-top: 1px dashed #e2e8f0; }
.search-box input { min-height: 28px; padding: 3px 10px; font-size: 12px; border-radius: 999px; border: 1px solid #cbd5e1; background: #fff; width: 180px; }

.bubble-stage { display: flex; flex-direction: column; align-items: center; }
.bubble-svg { width: 100%; max-width: 760px; max-height: 340px; height: auto; display: block; overflow: visible; }
.bubble-node { cursor: pointer; transition: transform 0.6s cubic-bezier(0.22, 1, 0.36, 1); outline: none; }
.main-circle, .outer-ring { transition: r 0.5s cubic-bezier(0.22, 1, 0.36, 1), stroke 0.25s ease; }
.bubble-name { fill: #1e293b; font-weight: 600; pointer-events: none; user-select: none; }
.bubble-cpu { font-weight: 700; pointer-events: none; user-select: none; font-variant-numeric: tabular-nums; }
.bubble-pill-text { fill: #fff; font-size: 10px; font-weight: 600; pointer-events: none; user-select: none; }
.bubble-empty { text-align: center; padding: 32px 16px; color: #64748b; }
.empty-title { margin: 0 0 6px; font-size: 14px; font-weight: 600; color: #334155; }
.empty-sub { margin: 0 0 10px; font-size: 12.5px; }
.ps-legend { display: flex; justify-content: center; flex-wrap: wrap; gap: 14px; margin-top: 4px; font-size: 12px; color: #64748b; }
.legend-item { display: inline-flex; align-items: center; gap: 5px; }
.legend-dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }

.ps-detail-area { margin-top: 12px; padding-top: 12px; border-top: 1px solid #edf1f5; }
.ps-pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.proc-pill { display: inline-flex; align-items: center; gap: 5px; min-height: 28px; padding: 3px 10px; border-radius: 999px; border: 1px solid #dce2e8; background: #fff; color: #334155; font-size: 12px; font-weight: 500; cursor: pointer; }
.proc-pill.active { background: #111827; border-color: #111827; color: #fff; }
.pill-dot { width: 6px; height: 6px; border-radius: 50%; }
.pill-cpu { font-size: 11px; opacity: 0.78; font-variant-numeric: tabular-nums; }

.ps-detail-card { padding: 12px 14px; border-radius: 10px; background: #f8fafc; border: 1px solid #edf1f5; }
.detail-top { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
.detail-name-wrap { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.detail-name { font-size: 14.5px; font-weight: 700; color: #0f172a; }
.detail-role-tag { font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 999px; border: 1px solid transparent; }
.eco-tag { font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 999px; background: #dcfce7; color: #166534; }
.detail-raw, .detail-pid { font-size: 12px; color: #64748b; font-variant-numeric: tabular-nums; }
.detail-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; }
.detail-metric { display: flex; flex-direction: column; gap: 2px; }
.dm-label { font-size: 11.5px; color: #64748b; }
.dm-value { font-size: 1.05rem; font-weight: 700; color: #0f172a; font-variant-numeric: tabular-nums; }
.dm-priority { font-size: 0.95rem; }
.dm-sub { font-size: 11.5px; color: #64748b; }
</style>
