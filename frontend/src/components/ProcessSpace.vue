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

const viewMode = ref('before') // 'before' | 'after'
const cpuMode = ref('system') // 'system' | 'core'
const cpuThreshold = ref(2)
const keepExperimentVisible = ref(true)
const groupByName = ref(true)
const roleFilter = ref('all') // 'all' | 'foreground' | 'background' | 'periodic' | 'other'
const searchQuery = ref('')
const selectedKey = ref('')
const showFilterPanel = ref(false)

const thresholdPresets = computed(() =>
  cpuMode.value === 'core' ? [2, 5, 10, 20, 50] : [0.5, 1, 2, 5, 10],
)
const sliderMax = computed(() => (cpuMode.value === 'core' ? 100 : 20))
const sliderStep = computed(() => (cpuMode.value === 'core' ? 1 : 0.5))

function setCpuMode(mode) {
  if (cpuMode.value === mode) return
  cpuMode.value = mode
  cpuThreshold.value = mode === 'core' ? 5 : 2
}

function activeCpu(item) {
  return cpuMode.value === 'core' ? item.coreCpu : item.cpu
}

const roleMeta = {
  foreground: {
    label: '前台任务',
    short: 'Foreground',
    stroke: '#3b82f6',
    fill: '#eff6ff',
    ring: '#bfdbfe',
    text: '#2563eb',
    dot: '#3b82f6',
  },
  background: {
    label: '后台任务',
    short: 'Background',
    stroke: '#d99044',
    fill: '#fdf6ec',
    ring: '#f3d9b8',
    text: '#c27824',
    dot: '#e6a23c',
  },
  periodic: {
    label: '定时任务',
    short: 'Periodic',
    stroke: '#0d9488',
    fill: '#f0fdfa',
    ring: '#99f6e4',
    text: '#0f766e',
    dot: '#14b8a6',
  },
  other: {
    label: '其他进程',
    short: 'Other',
    stroke: '#64748b',
    fill: '#eef1f5',
    ring: '#dbe2ea',
    text: '#475569',
    dot: '#64748b',
  },
}

const priorityLabels = {
  Idle: '空闲 (Idle)',
  'Below Normal': '低于普通 (Below Normal)',
  Normal: '普通 (Normal)',
  'Above Normal': '高于普通 (Above Normal)',
  High: '高 (High)',
  Realtime: '实时 (Realtime)',
}

const friendlyNameMap = {
  'code.exe': 'VSCode',
  'chrome.exe': 'Chrome',
  'msedge.exe': 'Edge',
  'firefox.exe': 'Firefox',
  'explorer.exe': 'Explorer',
  'node.exe': 'Node',
  'java.exe': 'Java',
  'javaw.exe': 'Java',
  'python.exe': 'Python',
  'pythonw.exe': 'Python',
  'system': 'System',
  'dwm.exe': 'DWM',
  'wechat.exe': 'WeChat',
  'weixin.exe': 'WeChat',
  'idea64.exe': 'IntelliJ',
  'pycharm64.exe': 'PyCharm',
  'powershell.exe': 'PowerShell',
  'pwsh.exe': 'PowerShell',
  'windowsterminal.exe': 'Terminal',
  'searchhost.exe': 'Search',
  'antigravity.exe': 'Antigravity',
}

function formatDisplayName(row) {
  if (row.role === 'foreground') return 'Foreground'
  if (row.role === 'periodic') return 'Periodic'
  if (row.role === 'background') return groupByName.value ? 'Background' : `Bg #${row.pid}`
  const raw = (row.name || `PID ${row.pid}`).trim()
  const lower = raw.toLowerCase()
  if (friendlyNameMap[lower]) return friendlyNameMap[lower]
  const stripped = raw.replace(/\.exe$/i, '')
  return stripped.length > 14 ? `${stripped.slice(0, 12)}…` : stripped
}

const proposalTargetsByPid = computed(() => {
  const map = new Map()
  for (const target of props.proposal?.targets ?? []) {
    map.set(target.pid, target)
  }
  return map
})

const trialActionsByRole = computed(() => {
  const map = new Map()
  for (const act of props.trial?.actions ?? []) {
    map.set(act.role, act)
  }
  return map
})

const hasAfterContext = computed(() => {
  return Boolean(
    (props.proposal?.targets?.length) ||
    (props.trial?.actions?.length) ||
    props.trial?.status === 'running'
  )
})

const rawProcesses = computed(() => {
  if (props.processSnapshot?.processes?.length) {
    return props.processSnapshot.processes
  }
  if (props.experiment?.processes?.length) {
    const logical = props.processSnapshot?.logical_cpus || 1
    return props.experiment.processes.map(row => ({
      ...row,
      cpu_percent: row.cpu_percent == null ? 0 : Math.round((row.cpu_percent / logical) * 10) / 10,
      core_cpu_percent: row.cpu_percent ?? 0,
      memory_mb: row.memory_mb,
      is_experiment: true,
    }))
  }
  return []
})

// Aggregate or keep individual processes
const normalizedProcesses = computed(() => {
  const list = rawProcesses.value
  if (!groupByName.value) {
    return list.map(row => {
      const target = proposalTargetsByPid.value.get(row.pid)
      const trialAct = row.is_experiment ? trialActionsByRole.value.get(row.role) : null
      return {
        key: `${row.role}-${row.pid}`,
        displayName: formatDisplayName(row),
        rawName: row.name,
        role: row.role || 'other',
        pid: row.pid,
        pids: [row.pid],
        count: 1,
        cpu: Number(row.cpu_percent ?? 0),
        coreCpu: Number(row.core_cpu_percent ?? 0),
        memoryMb: row.memory_mb,
        priority: row.priority || row.original_priority || 'Normal',
        originalPriority: row.original_priority || row.priority || 'Normal',
        suggestedPriority: target?.suggested_priority || trialAct?.after || null,
        core: row.core,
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
    const trialAct = row.is_experiment ? trialActionsByRole.value.get(role) : null
    const existing = groups.get(groupKey)
    if (!existing) {
      groups.set(groupKey, {
        key: groupKey,
        displayName,
        rawName: row.name,
        role,
        pid: row.pid,
        pids: [row.pid],
        count: 1,
        cpu: Number(row.cpu_percent ?? 0),
        coreCpu: Number(row.core_cpu_percent ?? 0),
        memoryMb: row.memory_mb ?? 0,
        hasMemory: row.memory_mb != null,
        priority: row.priority || row.original_priority || 'Normal',
        originalPriority: row.original_priority || row.priority || 'Normal',
        suggestedPriority: target?.suggested_priority || trialAct?.after || null,
        core: row.core,
        running: row.running !== false,
        isExperiment: Boolean(row.is_experiment),
      })
    } else {
      existing.pids.push(row.pid)
      existing.count += 1
      existing.cpu = Math.min(100, Math.round((existing.cpu + Number(row.cpu_percent ?? 0)) * 10) / 10)
      existing.coreCpu = Math.round((existing.coreCpu + Number(row.core_cpu_percent ?? 0)) * 10) / 10
      if (row.memory_mb != null) {
        existing.memoryMb = Math.round((existing.memoryMb + row.memory_mb) * 10) / 10
        existing.hasMemory = true
      }
      if (!existing.suggestedPriority && (target?.suggested_priority || trialAct?.after)) {
        existing.suggestedPriority = target?.suggested_priority || trialAct?.after
      }
      if (row.running === false) existing.running = false
    }
  }
  return Array.from(groups.values()).map(item => ({
    ...item,
    memoryMb: item.hasMemory ? Math.round(item.memoryMb * 10) / 10 : null,
  }))
})

const totalAnalyzedCount = computed(() => props.processSnapshot?.total_processes ?? rawProcesses.value.length)

const roleCounts = computed(() => {
  const counts = { all: 0, foreground: 0, background: 0, periodic: 0, other: 0 }
  for (const item of normalizedProcesses.value) {
    const passesThreshold = activeCpu(item) >= cpuThreshold.value || (keepExperimentVisible.value && item.isExperiment)
    if (!passesThreshold) continue
    counts.all += 1
    if (counts[item.role] !== undefined) counts[item.role] += 1
  }
  return counts
})

const filteredProcesses = computed(() => {
  const q = searchQuery.value.trim().toLowerCase()
  const filtered = normalizedProcesses.value.filter(item => {
    const passesThreshold = activeCpu(item) >= cpuThreshold.value || (keepExperimentVisible.value && item.isExperiment)
    if (!passesThreshold) return false
    if (roleFilter.value !== 'all' && item.role !== roleFilter.value) return false
    if (q) {
      const matchName = item.displayName.toLowerCase().includes(q) || (item.rawName || '').toLowerCase().includes(q)
      const matchPid = item.pids.some(pid => String(pid).includes(q))
      if (!matchName && !matchPid) return false
    }
    return true
  })

  // Sort by active CPU descending, cap to top 16 bubbles so canvas stays crisp & readable
  return filtered
    .sort((a, b) => {
      const diff = activeCpu(b) - activeCpu(a)
      if (diff !== 0) return diff
      if (a.isExperiment !== b.isExperiment) return a.isExperiment ? -1 : 1
      return (b.memoryMb ?? 0) - (a.memoryMb ?? 0)
    })
    .slice(0, 16)
})

const hiddenByThresholdCount = computed(() => {
  const visibleRawPids = filteredProcesses.value.reduce((acc, item) => acc + item.count, 0)
  return Math.max(0, totalAnalyzedCount.value - visibleRawPids)
})

// Compute effective display metrics when in "Agent 调度后" mode
const displayProcesses = computed(() => {
  return filteredProcesses.value.map(item => {
    const isAdjusted = viewMode.value === 'after' && Boolean(item.suggestedPriority)
    let effectivePriority = item.priority
    let badge = ''
    if (isAdjusted) {
      effectivePriority = item.suggestedPriority
      if (item.suggestedPriority === 'Below Normal' || item.suggestedPriority === 'Idle') {
        badge = '↓ 降优'
      } else if (item.suggestedPriority === 'Above Normal' || item.suggestedPriority === 'High') {
        badge = '↑ 提优'
      } else {
        badge = '已调度'
      }
    }
    return {
      ...item,
      displayCpu: activeCpu(item),
      effectivePriority,
      isAdjusted,
      badge,
    }
  })
})

// Deterministic, collision-free circle packing layout in an 800x440 SVG viewBox
const CANVAS_W = 800
const CANVAS_H = 440

const packedBubbles = computed(() => {
  const items = displayProcesses.value
  if (!items.length) return []

  const maxCpu = Math.max(cpuMode.value === 'core' ? 50 : 20, ...items.map(i => i.displayCpu))
  const countFactor = items.length > 10 ? 0.85 : items.length > 7 ? 0.93 : 1

  // Compute radius from CPU usage (sqrt scale for area proportionality)
  const nodes = items.map((item, idx) => {
    const norm = Math.sqrt(Math.max(0.5, item.displayCpu) / maxCpu)
    const minR = 34 * countFactor
    const maxR = 84 * countFactor
    const r = Math.round((minR + norm * (maxR - minR)) * 10) / 10
    // Golden-angle spiral initial placement for stability
    const angle = idx * 2.399963229728653
    const dist = idx === 0 ? 0 : 62 + Math.sqrt(idx) * 58
    return {
      ...item,
      r,
      x: CANVAS_W / 2 + Math.cos(angle) * dist * 1.35,
      y: CANVAS_H / 2 + Math.sin(angle) * dist * 0.82,
    }
  })

  // Iterative collision resolution + gentle pull toward center
  const padding = 20
  const margin = 16
  for (let iter = 0; iter < 90; iter++) {
    for (let i = 0; i < nodes.length; i++) {
      const a = nodes[i]
      // Gentle center attraction (elliptical for wide canvas)
      a.x += (CANVAS_W / 2 - a.x) * 0.025
      a.y += (CANVAS_H / 2 - a.y) * 0.035
      for (let j = i + 1; j < nodes.length; j++) {
        const b = nodes[j]
        let dx = b.x - a.x
        let dy = b.y - a.y
        let dist = Math.hypot(dx, dy)
        const minDist = a.r + b.r + padding
        if (dist < 0.01) {
          dx = 1
          dy = 0
          dist = 1
        }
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
      // Keep inside bounds
      const boundPad = a.r + margin
      a.x = Math.max(boundPad, Math.min(CANVAS_W - boundPad, a.x))
      a.y = Math.max(boundPad, Math.min(CANVAS_H - boundPad, a.y))
    }
  }

  return nodes
})

// Keep selected process synced
watch(displayProcesses, list => {
  if (!list.length) {
    selectedKey.value = ''
    return
  }
  if (!list.some(item => item.key === selectedKey.value)) {
    selectedKey.value = list[0].key
  }
}, { immediate: true })

const selectedProcess = computed(() => {
  return displayProcesses.value.find(item => item.key === selectedKey.value) ?? displayProcesses.value[0] ?? null
})

function formatCpu(val) {
  if (val == null) return '0%'
  return val >= 10 ? `${Math.round(val)}%` : `${Number(val).toFixed(1)}%`
}

function formatMemory(mb) {
  if (mb == null) return '—'
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GiB`
  return `${Math.round(mb)} MiB`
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
        <div class="ps-segmented" role="tablist" aria-label="调度视图切换">
          <button
            type="button"
            role="tab"
            :aria-selected="viewMode === 'before'"
            class="seg-btn"
            :class="{ active: viewMode === 'before' }"
            @click="viewMode = 'before'"
          >
            调度前
          </button>
          <button
            type="button"
            role="tab"
            :aria-selected="viewMode === 'after'"
            class="seg-btn"
            :class="{ active: viewMode === 'after' }"
            @click="viewMode = 'after'"
          >
            Agent 调度后
            <span v-if="hasAfterContext" class="seg-dot" aria-hidden="true"></span>
          </button>
        </div>
      </div>

      <div class="ps-status-right">
        <span v-if="processSnapshot" class="sys-chip" title="本机实时总 CPU 使用率">
          总 CPU {{ processSnapshot.system_cpu_percent }}%
        </span>
        <span class="live-badge" :class="{ offline: !connected }">
          <span class="live-dot"></span>
          {{ connected ? (experiment ? '实验监控中' : '实时监控') : '等待连接' }}
        </span>
      </div>
    </div>

    <div v-if="processSnapshot" class="memory-overview">
      <strong>物理内存 {{ processSnapshot.system_memory_percent }}%</strong>
      <progress :value="processSnapshot.system_memory_percent" max="100" aria-label="物理内存使用率"></progress>
      <template v-if="processSnapshot.memory_total_mb != null && processSnapshot.memory_available_mb != null">
        <span>已用 {{ formatMemory(processSnapshot.memory_total_mb - processSnapshot.memory_available_mb) }}</span>
        <span>可用 {{ formatMemory(processSnapshot.memory_available_mb) }}</span>
        <span>总计 {{ formatMemory(processSnapshot.memory_total_mb) }}</span>
      </template>
    </div>

    <CoreHeatmap
      v-if="processSnapshot?.core_cpu_percents?.length"
      :loads="processSnapshot.core_cpu_percents"
      :bound-core="experiment?.core"
      :connected="connected"
    />

    <!-- Filter & CPU threshold constraint toolbar -->
    <div class="ps-toolbar">
      <div class="threshold-bar">
        <div class="cpu-mode-switch" role="group" aria-label="CPU 统计口径">
          <button
            type="button"
            class="mode-btn"
            :class="{ active: cpuMode === 'system' }"
            title="除以逻辑核心总数，整机满载为 100%（与任务管理器一致）"
            @click="setCpuMode('system')"
          >
            整机占比
          </button>
          <button
            type="button"
            class="mode-btn"
            :class="{ active: cpuMode === 'core' }"
            title="按单核满载 100% 显示（与下方实验明细表一致）"
            @click="setCpuMode('core')"
          >
            单核口径
          </button>
        </div>
        <span class="toolbar-label">展示阈值</span>
        <div class="preset-pills" role="group" aria-label="CPU 阈值快捷档位">
          <button
            v-for="preset in thresholdPresets"
            :key="preset"
            type="button"
            class="mini-pill"
            :class="{ active: cpuThreshold === preset }"
            @click="cpuThreshold = preset"
          >
            ≥ {{ preset }}%
          </button>
        </div>
        <label class="slider-wrap" aria-label="自定义 CPU 阈值">
          <input v-model.number="cpuThreshold" type="range" min="0" :max="sliderMax" :step="sliderStep">
          <span class="slider-val">{{ cpuThreshold }}%</span>
        </label>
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
        <span>
          已分析 <strong>{{ totalAnalyzedCount }}</strong> 个系统进程，当前展示 <strong>{{ displayProcesses.length }}</strong> 项
          <template v-if="hiddenByThresholdCount > 0">（已自动过滤 <strong>{{ hiddenByThresholdCount }}</strong> 个低于 {{ cpuThreshold }}% 的低占用进程）</template>
        </span>
        <div class="quick-checks">
          <label class="check-chip">
            <input v-model="keepExperimentVisible" type="checkbox">
            <span>始终保留实验进程</span>
          </label>
          <label class="check-chip">
            <input v-model="groupByName" type="checkbox">
            <span>合并同名进程</span>
          </label>
        </div>
      </div>

      <div v-if="showFilterPanel" class="ps-advanced-filter">
        <div class="role-tabs" role="group" aria-label="按进程类型筛选">
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'all' }" @click="roleFilter = 'all'">
            全部 ({{ roleCounts.all }})
          </button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'foreground' }" @click="roleFilter = 'foreground'">
            前台任务 ({{ roleCounts.foreground }})
          </button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'background' }" @click="roleFilter = 'background'">
            后台任务 ({{ roleCounts.background }})
          </button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'periodic' }" @click="roleFilter = 'periodic'">
            定时任务 ({{ roleCounts.periodic }})
          </button>
          <button type="button" class="mini-pill" :class="{ active: roleFilter === 'other' }" @click="roleFilter = 'other'">
            其他进程 ({{ roleCounts.other }})
          </button>
        </div>
        <div class="search-box">
          <input
            v-model="searchQuery"
            type="search"
            placeholder="搜索进程名称或 PID…"
            aria-label="搜索进程名称或 PID"
          >
        </div>
      </div>
    </div>

    <p v-if="viewMode === 'after' && !hasAfterContext" class="after-hint">
      当前尚未生成 Agent 调度方案。在上方输入调度意图并点击「分析意图」或「试跑策略」后，这里会高亮展示被调度进程的优先级变化。
    </p>

    <!-- Bubble Canvas -->
    <div class="bubble-stage">
      <svg
        v-if="packedBubbles.length"
        class="bubble-svg"
        :viewBox="`0 0 ${CANVAS_W} ${CANVAS_H}`"
        role="img"
        aria-label="实时进程 CPU 占用气泡图"
      >
        <g
          v-for="node in packedBubbles"
          :key="node.key"
          class="bubble-node"
          :class="{ selected: node.key === selectedKey, adjusted: node.isAdjusted }"
          :transform="`translate(${node.x}, ${node.y})`"
          tabindex="0"
          role="button"
          :aria-label="`${node.displayName}，CPU 占用 ${formatCpu(node.displayCpu)}`"
          @click="selectedKey = node.key"
          @keydown.enter.prevent="selectedKey = node.key"
          @keydown.space.prevent="selectedKey = node.key"
        >
          <!-- Outer soft ring -->
          <circle
            class="outer-ring"
            :r="node.r + 7"
            fill="none"
            :stroke="node.key === selectedKey ? roleStyle(node.role).stroke : roleStyle(node.role).ring"
            :stroke-width="node.key === selectedKey ? 2 : 1.25"
            :stroke-dasharray="node.isAdjusted ? '5 4' : 'none'"
          />
          <!-- Main bubble circle -->
          <circle
            class="main-circle"
            :r="node.r"
            :fill="roleStyle(node.role).fill"
            :stroke="roleStyle(node.role).stroke"
            :stroke-width="node.key === selectedKey ? 3 : 2.2"
          />
          <!-- Process name -->
          <text
            class="bubble-name"
            :y="node.badge ? -10 : -5"
            text-anchor="middle"
            :font-size="Math.max(12, Math.min(18, node.r * 0.27))"
          >
            {{ node.displayName }}
          </text>
          <!-- CPU percentage -->
          <text
            class="bubble-cpu"
            :y="node.badge ? 10 : 16"
            text-anchor="middle"
            :fill="roleStyle(node.role).text"
            :font-size="Math.max(12, Math.min(20, node.r * 0.29))"
          >
            {{ formatCpu(node.displayCpu) }}
          </text>
          <!-- Agent scheduled badge -->
          <text
            v-if="node.badge && node.r >= 42"
            class="bubble-badge"
            y="29"
            text-anchor="middle"
            :fill="roleStyle(node.role).stroke"
          >
            {{ node.badge }}
          </text>
        </g>
      </svg>

      <div v-else class="bubble-empty">
        <p class="empty-title">当前阈值（≥ {{ cpuThreshold }}%）下没有匹配的活跃进程</p>
        <p class="empty-sub">系统目前较空闲，你可以调低 CPU 阈值（如 0.5%）或点击「启动模拟」观察争用负载。</p>
        <button v-if="cpuThreshold > 0.5 || roleFilter !== 'all' || searchQuery" type="button" class="mini-pill active"
          @click="cpuThreshold = 0.5; roleFilter = 'all'; searchQuery = ''">
          放宽筛选条件（≥ 0.5%）
        </button>
      </div>

      <!-- Legend -->
      <div class="ps-legend" aria-label="进程类型图例">
        <span v-for="(meta, key) in roleMeta" :key="key" class="legend-item">
          <i class="legend-dot" :style="{ background: meta.dot }"></i>
          {{ meta.label }}
        </span>
      </div>
    </div>

    <!-- Process Selector Pills & Detail Card -->
    <div v-if="displayProcesses.length" class="ps-detail-area">
      <div class="ps-selector-label">选择进程查看详情</div>
      <div class="ps-pills" role="listbox" aria-label="可见进程列表">
        <button
          v-for="item in displayProcesses"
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
          <span class="pill-cpu">{{ formatCpu(item.displayCpu) }}</span>
        </button>
      </div>

      <div v-if="selectedProcess" class="ps-detail-card">
        <div class="detail-top">
          <div class="detail-name-wrap">
            <span class="detail-name">{{ selectedProcess.displayName }}</span>
            <span class="detail-role-tag" :style="{ background: roleStyle(selectedProcess.role).fill, color: roleStyle(selectedProcess.role).text, borderColor: roleStyle(selectedProcess.role).ring }">
              {{ roleStyle(selectedProcess.role).label }}
            </span>
            <span v-if="selectedProcess.rawName && selectedProcess.rawName.toLowerCase() !== selectedProcess.displayName.toLowerCase()" class="detail-raw">
              {{ selectedProcess.rawName }}
            </span>
          </div>
          <span class="detail-pid">
            PID: {{ selectedProcess.pid }}
            <template v-if="selectedProcess.count > 1"> · 共 {{ selectedProcess.count }} 个进程</template>
          </span>
        </div>

        <div class="detail-metrics">
          <div class="detail-metric">
            <span class="dm-label">{{ cpuMode === 'core' ? 'CPU 占用（单核口径）' : 'CPU 占用（整机占比）' }}</span>
            <span class="dm-value">{{ formatCpu(selectedProcess.displayCpu) }}</span>
            <span class="dm-sub">
              {{ cpuMode === 'core' ? `整机占比 ${formatCpu(selectedProcess.cpu)}` : `单核口径 ${selectedProcess.coreCpu.toFixed(1)}%` }}
            </span>
          </div>
          <div class="detail-metric">
            <span class="dm-label">内存占用</span>
            <span class="dm-value">{{ formatMemory(selectedProcess.memoryMb) }}</span>
          </div>
          <div class="detail-metric">
            <span class="dm-label">优先级</span>
            <span class="dm-value dm-priority">
              {{ formatPriority(selectedProcess.effectivePriority) }}
            </span>
            <span v-if="selectedProcess.suggestedPriority && selectedProcess.suggestedPriority !== selectedProcess.priority" class="dm-sub dm-suggested">
              Agent 建议：{{ formatPriority(selectedProcess.suggestedPriority) }}
            </span>
          </div>
          <div v-if="selectedProcess.isExperiment" class="detail-metric">
            <span class="dm-label">实验绑定</span>
            <span class="dm-value dm-priority">逻辑核心 #{{ selectedProcess.core ?? '—' }}</span>
            <span class="dm-sub">{{ selectedProcess.running ? '运行中' : '已退出' }}</span>
          </div>
        </div>
      </div>
    </div>

    <div class="ps-footer-note">
      实时采集本机进程数据（当前为{{ cpuMode === 'core' ? '单核满载 100% 口径，与实验明细表一致' : `整机 CPU 100% 归一化，共 ${processSnapshot?.logical_cpus ?? '—'} 个逻辑核心` }}），当进程 CPU 占用达到所设阈值时自动浮现。
    </div>
  </section>
</template>

<style scoped>
.process-space {
  padding: 22px 24px 18px;
  border-radius: 16px;
  border: 1px solid #e4e9ee;
  background: #ffffff;
  box-shadow: 0 2px 12px rgba(15, 23, 42, 0.04);
}

.memory-overview {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-bottom: 14px;
  padding: 10px 14px;
  background: #f1f5f9;
  border-radius: 10px;
  color: #334155;
  font-size: 0.875rem;
  font-variant-numeric: tabular-nums;
}

.memory-overview progress {
  flex: 1 1 120px;
  min-width: 0;
  height: 10px;
  accent-color: #0d9488;
}

.ps-header {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
}

.ps-title-group {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.ps-title-group h2 {
  margin: 0;
  font-size: 1.25rem;
  font-weight: 700;
  color: #111827;
  letter-spacing: -0.01em;
}

.ps-segmented {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px;
  background: #f3f5f8;
  border-radius: 999px;
  width: fit-content;
}

.seg-btn {
  position: relative;
  min-height: 32px;
  padding: 4px 14px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: #6b7280;
  font-size: 0.875rem;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.18s ease, color 0.18s ease, box-shadow 0.18s ease;
}

.seg-btn.active {
  background: #ffffff;
  color: #111827;
  font-weight: 600;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
}

.seg-dot {
  display: inline-block;
  width: 6px;
  height: 6px;
  margin-left: 5px;
  border-radius: 50%;
  background: #0d9488;
  vertical-align: middle;
}

.ps-status-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.sys-chip {
  font-size: 0.82rem;
  color: #475569;
  background: #f3f6f9;
  padding: 5px 11px;
  border-radius: 999px;
  font-variant-numeric: tabular-nums;
}

.live-badge {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 0.84rem;
  font-weight: 600;
  color: #0f766e;
}

.live-badge.offline {
  color: #94a3b8;
}

.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
}

.ps-toolbar {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px 14px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid #edf1f5;
  margin-bottom: 12px;
}

.threshold-bar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}

.cpu-mode-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border-radius: 999px;
  background: #e9eef4;
  gap: 2px;
}

.mode-btn {
  min-height: 26px;
  padding: 2px 10px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: #475569;
  font-size: 0.78rem;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.mode-btn.active {
  background: #ffffff;
  color: #0f766e;
  font-weight: 600;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}

.toolbar-label {
  font-size: 0.85rem;
  font-weight: 600;
  color: #334155;
}

.preset-pills,
.role-tabs {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}

.mini-pill {
  min-height: 28px;
  padding: 3px 10px;
  border-radius: 999px;
  border: 1px solid #d8e0e8;
  background: #ffffff;
  color: #475569;
  font-size: 0.8rem;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.mini-pill:hover {
  border-color: #94a3b8;
  color: #0f172a;
}

.mini-pill.active {
  background: #111827;
  border-color: #111827;
  color: #ffffff;
}

.slider-wrap {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin-left: auto;
}

.slider-wrap input[type='range'] {
  width: 110px;
  min-height: auto;
  padding: 0;
  border: none;
  accent-color: #0f766e;
  cursor: pointer;
}

.slider-val {
  min-width: 38px;
  font-size: 0.82rem;
  font-weight: 600;
  color: #0f172a;
  font-variant-numeric: tabular-nums;
}

.filter-toggle-btn {
  min-height: 28px;
  padding: 3px 12px;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  color: #334155;
  font-size: 0.8rem;
  cursor: pointer;
}

.filter-toggle-btn.active {
  border-color: #0f766e;
  color: #0f766e;
  background: #f0fdfa;
}

.ps-constraint-summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 0.82rem;
  color: #64748b;
}

.ps-constraint-summary strong {
  color: #1e293b;
}

.quick-checks {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

.check-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
  color: #475569;
  user-select: none;
}

.check-chip input {
  min-height: auto;
  padding: 0;
  margin: 0;
  accent-color: #0f766e;
}

.ps-advanced-filter {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding-top: 8px;
  border-top: 1px dashed #e2e8f0;
}

.search-box input {
  min-height: 32px;
  padding: 4px 12px;
  font-size: 0.84rem;
  border-radius: 999px;
  border: 1px solid #cbd5e1;
  background: #ffffff;
  width: 210px;
}

.after-hint {
  margin: 0 0 10px;
  padding: 10px 14px;
  border-radius: 10px;
  background: #f0fdfa;
  border: 1px solid #ccfbf1;
  color: #115e59;
  font-size: 0.86rem;
}

.bubble-stage {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 4px 0 8px;
}

.bubble-svg {
  width: 100%;
  max-width: 780px;
  height: auto;
  display: block;
  overflow: visible;
}

.bubble-node {
  cursor: pointer;
  transition: transform 0.55s cubic-bezier(0.22, 1, 0.36, 1);
  outline: none;
}

.bubble-node:hover .main-circle {
  filter: brightness(0.97);
}

.bubble-node.selected .outer-ring {
  opacity: 1;
}

.main-circle,
.outer-ring {
  transition: r 0.45s cubic-bezier(0.22, 1, 0.36, 1), stroke-width 0.2s ease;
}

.bubble-name {
  fill: #1f2937;
  font-weight: 600;
  pointer-events: none;
  user-select: none;
}

.bubble-cpu {
  font-weight: 700;
  pointer-events: none;
  user-select: none;
  font-variant-numeric: tabular-nums;
}

.bubble-badge {
  font-size: 11px;
  font-weight: 600;
  pointer-events: none;
  user-select: none;
}

.bubble-empty {
  text-align: center;
  padding: 48px 20px;
  color: #64748b;
}

.empty-title {
  margin: 0 0 6px;
  font-size: 1rem;
  font-weight: 600;
  color: #334155;
}

.empty-sub {
  margin: 0 0 14px;
  font-size: 0.86rem;
}

.ps-legend {
  display: flex;
  justify-content: center;
  align-items: center;
  flex-wrap: wrap;
  gap: 18px;
  margin-top: 6px;
  font-size: 0.84rem;
  color: #64748b;
}

.legend-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.legend-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}

.ps-detail-area {
  margin-top: 16px;
  padding-top: 14px;
  border-top: 1px solid #edf1f5;
}

.ps-selector-label {
  font-size: 0.84rem;
  color: #64748b;
  margin-bottom: 10px;
}

.ps-pills {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}

.proc-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  padding: 4px 13px;
  border-radius: 999px;
  border: 1px solid #dce2e8;
  background: #ffffff;
  color: #334155;
  font-size: 0.85rem;
  font-weight: 500;
  cursor: pointer;
  transition: all 0.15s ease;
}

.proc-pill:hover {
  border-color: #94a3b8;
  background: #f8fafc;
}

.proc-pill.active {
  background: #111827;
  border-color: #111827;
  color: #ffffff;
}

.pill-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}

.pill-cpu {
  font-size: 0.78rem;
  opacity: 0.75;
  font-variant-numeric: tabular-nums;
}

.ps-detail-card {
  padding: 16px 18px;
  border-radius: 12px;
  background: #f8fafc;
  border: 1px solid #edf1f5;
}

.detail-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}

.detail-name-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.detail-name {
  font-size: 1.05rem;
  font-weight: 700;
  color: #111827;
}

.detail-role-tag {
  font-size: 0.76rem;
  font-weight: 600;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid transparent;
}

.detail-raw {
  font-size: 0.8rem;
  color: #94a3b8;
}

.detail-pid {
  font-size: 0.84rem;
  color: #64748b;
  font-variant-numeric: tabular-nums;
}

.detail-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 14px;
}

.detail-metric {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.dm-label {
  font-size: 0.8rem;
  color: #64748b;
}

.dm-value {
  font-size: 1.2rem;
  font-weight: 700;
  color: #111827;
  font-variant-numeric: tabular-nums;
}

.dm-priority {
  font-size: 1rem;
  font-weight: 600;
}

.dm-sub {
  font-size: 0.78rem;
  color: #64748b;
}

.dm-suggested {
  color: #0f766e;
  font-weight: 600;
}

.ps-footer-note {
  margin-top: 12px;
  font-size: 0.78rem;
  color: #94a3b8;
}

@media (max-width: 640px) {
  .process-space {
    padding: 16px;
  }
  .slider-wrap {
    margin-left: 0;
  }
  .search-box input {
    width: 100%;
  }
}
</style>
