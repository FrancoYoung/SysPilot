<script setup>
import { computed, ref, watch } from 'vue'
import { priority, actionText } from '../experiment'

const props = defineProps({
  rows: { type: Array, required: true },
  origin: Number, peer: Number, loads: Array, preview: Object, trial: Object,
  frozen: Boolean, caption: String,
})
const mode = ref('cpu')
const chosen = ref('')
const identity = row => row.pid + ':' + row.created_at
const names = { foreground: '前台', periodic: '定时', background: '后台' }
const percent = n => n == null ? '—' : n.toFixed(1) + '%'
const memory = n => n == null ? '—' : n.toFixed(1) + ' MiB'
const planned = computed(() => new Map((props.preview?.targets ?? []).map(t => [identity(t), t])))
const live = computed(() => props.rows.filter(r => r.running))
const moved = computed(() => live.value.filter(r => r.core !== props.origin))
const migration = computed(() => live.value.filter(r => {
  const target = planned.value.get(identity(r))
  return target?.suggested_core != null && target.suggested_core !== r.core
}))
const cores = computed(() => [...new Set([props.origin, ...moved.value.map(r => r.core),
  ...migration.value.map(r => planned.value.get(identity(r)).suggested_core), props.peer].filter(c => c != null))])
const lanes = computed(() => cores.value.map(core => ({
  core, rows: live.value.filter(r => r.core === core),
  incoming: migration.value.filter(r => planned.value.get(identity(r)).suggested_core === core),
  load: props.frozen ? null : props.loads?.[core],
})))
const nodes = computed(() => {
  const list = []
  const count = lanes.value.length
  lanes.value.forEach(({ rows, incoming }, lane) => {
    const group = rows.concat(incoming)
    const cols = Math.min(count > 1 ? 2 : 4, Math.ceil(Math.sqrt(group.length * (count > 1 ? 0.72 : 1.6))))
    const lines = Math.ceil(group.length / cols)
    group.forEach((row, index) => {
      const line = Math.floor(index / cols)
      const inLine = Math.min(cols, group.length - line * cols)
      const ghost = index >= rows.length
      const plannedTarget = planned.value.get(identity(row))
      const size = mode.value === 'cpu' ? row.cpu_percent / 100 : row.memory_mb / 256
      const scale = .64 + Math.sqrt(Math.min(1, Math.max(0, size || 0))) * .36
      const changed = row.core !== row.original_core || row.priority !== row.original_priority ||
        row.memory_priority !== row.original_memory_priority || row.eco_qos
      const id = identity(row)
      const label = row.role === 'background' ? '后台 ' + (live.value.filter(r => r.role === 'background').indexOf(row) + 1) : names[row.role]
      const innerOffset = count > 1 ? 0.14 : 0.08
      const innerSpan = 1 - innerOffset * 2
      const style = {
        left: ((lane + innerOffset + ((index % cols + 0.5) / inLine) * innerSpan) * 100 / count) + '%',
        top: ((line + 0.5) * 100 / lines) + '%',
        '--diameter': 'max(50px, min(' + (scale * 108) + 'px, ' + (scale * 86 / lines) + 'cqh, ' + (scale * 76 / (count * cols)) + 'cqw))',
      }
      const value = mode.value === 'cpu' ? percent(row.cpu_percent) : row.memory_mb == null ? '—' : Math.round(row.memory_mb) + ' M'
      list.push({ id, key: ghost ? 'to-' + id : id, row, ghost, plannedTarget, changed, style, label, value })
    })
  })
  return list
})
const selected = computed(() => nodes.value.find(n => !n.ghost && n.id === chosen.value)
  ?? nodes.value.find(n => !n.ghost && (n.plannedTarget || n.changed)) ?? nodes.value[0])
watch(() => props.preview?.analysis_id, id => { if (id) chosen.value = '' })
const record = computed(() => props.trial?.targets?.find(t => identity(t) === selected.value?.id))
const explanation = computed(() => {
  const node = selected.value
  if (!node) return ''
  if (node.plannedTarget) return '建议 · ' + actionText(node.plannedTarget)
  if (record.value && !props.frozen) {
    if (props.trial.status === 'running') return '试跑 · ' + actionText(record.value)
    const execution = props.trial.execution
    if (execution?.status === 'active') return '持续执行 · ' + actionText(record.value)
    if (execution?.status === 'restore_failed') return '部分设置恢复待确认'
    if (record.value.readback) return '恢复读回 · ' + priority(record.value.readback) +
      (record.value.readback_core != null ? ' · CPU ' + record.value.readback_core : '')
  }
  const r = node.row
  const diffs = []
  if (r.original_core !== r.core) diffs.push('CPU ' + r.original_core + ' → CPU ' + r.core)
  if (r.original_priority !== r.priority) diffs.push(priority(r.original_priority) + ' → ' + priority(r.priority))
  if (r.memory_priority !== r.original_memory_priority) diffs.push('内存优先级 ' + r.original_memory_priority + ' → ' + r.memory_priority)
  return diffs.join(' · ') || '原始优先级 · ' + priority(r.original_priority)
})
</script>

<template>
  <section class="arena panel" aria-label="按逻辑核心分布的实验进程">
    <div class="heading">
      <h2>{{ frozen ? '进程快照' : '实验进程空间' }}</h2>
      <div class="switch" role="group" aria-label="气泡大小">
        <button :aria-pressed="mode === 'cpu'" @click="mode = 'cpu'">单核 CPU</button>
        <button :aria-pressed="mode === 'rss'" @click="mode = 'rss'">内存 RSS</button>
      </div>
    </div>
    <div class="map" :class="{ crowded: live.length > 6 }">
      <div v-for="(lane, i) in lanes" :key="lane.core" class="lane"
        :class="{ hot: lane.load >= 85, peer: i, proposed: lane.incoming.length }">
        <div class="lane-label"><b>CPU {{ lane.core }}</b>
          <span>{{ lane.incoming.length ? '预览目标' : i ? (lane.rows.length ? '后台核' : '备用核') : '前台核' }}</span>
          <strong v-if="lane.load != null">{{ percent(lane.load) }}</strong>
        </div>
        <div v-if="!lane.rows.length && !lane.incoming.length" class="vacant">暂无实验进程</div>
      </div>
      <div v-if="lanes.length > 1 && (migration.length || moved.length)" class="direction" aria-hidden="true">→</div>
      <div class="field">
        <button v-for="node in nodes" :key="node.key" :style="node.style" class="bubble"
          :class="[node.row.role, { ghost: node.ghost, planned: node.plannedTarget, changed: node.changed }]"
          :disabled="node.ghost" :aria-hidden="node.ghost" :aria-pressed="!node.ghost && selected?.id === node.id"
          :aria-label="node.label + ' PID ' + node.row.pid + ' · CPU ' + node.row.core + ' · ' + node.value"
          :title="node.label + ' · PID ' + node.row.pid + ' · ' + (actionText(node.plannedTarget) || priority(node.row.priority))"
          @click="chosen = node.id">
          <span>{{ node.label }}</span>
          <b>{{ node.ghost ? '拟迁入' : node.value }}</b>
          <small v-if="!node.ghost && (node.changed || (node.plannedTarget && !migration.length))">
            {{ node.plannedTarget ? '拟调整' : node.row.core !== node.row.original_core ? '已迁核' :
              node.row.priority !== node.row.original_priority ? priority(node.row.priority) : '已调整' }}
          </small>
        </button>
      </div>
    </div>
    <div class="legend">
      <span>{{ preview?.targets?.length ? '虚线为预览，尚未执行' : caption }}</span>
      <span>{{ mode === 'cpu' ? '单核满载为 100%' : '气泡单位 MiB' }} · 点击查 PID</span>
    </div>
    <div v-if="selected" class="inspect">
      <div><b>{{ selected.label }} · PID {{ selected.row.pid }}</b>　CPU {{ selected.row.core }} · {{ percent(selected.row.cpu_percent) }} · {{ memory(selected.row.memory_mb) }}</div>
      <div>优先级 {{ priority(selected.row.priority) }}　内存优先级 {{ selected.row.memory_priority ?? '—' }}　EcoQoS {{ selected.row.eco_qos ? '开' : '关' }}</div>
      <strong>{{ explanation }}</strong>
    </div>
    <p v-for="r in rows.filter(r => !r.running)" :key="identity(r)" class="error">{{ names[r.role] }} PID {{ r.pid }} 已退出</p>
  </section>
</template>

<style scoped>
.arena { min-width: 0; padding: 15px; }
.heading,.legend,.lane-label { display:flex; align-items:center; gap:6px; flex-wrap:wrap }
.heading,.legend { justify-content:space-between }
h2 { margin:0; font-size:16px }
.switch { background:#eef2f6; padding:3px; border-radius:9px }
.switch button { font-size:12px; min-height:26px; padding:3px 9px; border:none; border-radius:6px; background:transparent; color:#526478 }
.switch [aria-pressed=true] { background:white; color:#0c685e; box-shadow:0 1px 4px #1723371f }
.map { display:flex; gap:12px; position:relative; margin:12px 0 8px; height:clamp(248px,33vh,348px) }
.map.crowded { min-height:326px }
.lane { flex:1; min-width:0; position:relative; background-color:#f2f7ff; background-image:radial-gradient(#a4bbcf50 1px,transparent 1px); background-size:16px 16px; border:1px solid #ceddf3; border-radius:13px }
.peer { background-color:#f6f5ff; border-color:#dcdafa }
.hot { background-color:#fff4ef; border-color:#f4c2a9 }
.proposed { border:2px dashed #7c65cf }
.lane-label { margin:10px 12px; font-size:12px; color:#526681 }
.lane-label b { font-size:15px; color:#142d4b }
.lane-label strong { margin-left:auto; font-size:14px; color:#0f766e }
.hot strong { color:#c2410c }
.vacant,.direction { position:absolute; top:55%; left:50%; transform:translate(-50%,-50%); font-size:12px; white-space:nowrap; color:#65758d }
.direction { z-index:2; pointer-events:none; font-size:18px; line-height:28px; width:28px; text-align:center; color:#5b43b6; background:#fff; border-radius:50%; box-shadow:0 2px 8px #362a7124 }
.field { position:absolute; inset:38px 0 9px; container-type:size }
.bubble { position:absolute; transform:translate(-50%,-50%); width:var(--diameter); height:var(--diameter); min-height:0; border-radius:50%; display:flex; flex-direction:column; justify-content:center; align-items:center; gap:1px; padding:0; white-space:nowrap; background:var(--bg); color:var(--ink); border:1.8px solid var(--ring); font-size:12px; line-height:1.25; box-shadow:0 4px 10px #273c5b12; transition:left .65s ease,top .6s ease,width .45s,height .45s,background .3s }
.foreground { --bg:#e1edff; --ink:#164498; --ring:#3478e1 }
.periodic { --bg:#dcf9f3; --ink:#076558; --ring:#10a593 }
.background { --bg:#ffedcd; --ink:#924007; --ring:#ec9612 }
.bubble b { font-size:13px }
.bubble[aria-pressed=true] { outline:2px solid var(--ring); outline-offset:3px }
.bubble:focus-visible { outline:3px solid #15294c; outline-offset:3px }
.bubble.changed { --ring:#7954cc }
.bubble.planned { border:2px dashed #7453c4 }
.bubble.ghost { background:#ede9fe; color:#6442b5; opacity:.8 }
.bubble small { font-size:10px; font-weight:600; color:#5b36aa }
.legend { font-size:12px; color:#53657a }
.legend span:first-child { color:#115e59; font-weight:600 }
.inspect { margin-top:10px; background:#f6f9fc; border-radius:10px; padding:10px 12px; font-size:12.5px; line-height:1.7; color:#42546a; font-variant-numeric:tabular-nums }
.inspect b { color:#142b49 }
.inspect strong { color:#5b41a3 }
@media(max-width:620px){.map.crowded{min-height:345px}.lane-label{margin:6px;gap:3px}.lane-label span{display:none}.bubble{font-size:11px}.bubble b{font-size:11px}}
@media(prefers-reduced-motion:reduce){.bubble{transition:none}}
</style>
