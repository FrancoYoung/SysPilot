<script setup>
import { computed } from 'vue'
import ProcessArena from './ProcessArena.vue'
import { autoStages, change } from '../experiment'

const props = defineProps({
  round: Object, summary: Object, auto: Object, preview: Object, loads: Array, trial: Object,
})
const selectedKey = defineModel('replayKey', String)
const review = computed(() => !props.round)
const snapshots = computed(() => {
  if (props.auto) return autoStages(props.auto).map(row => ({
    ...row, rows: props.auto.frames?.[row.key],
  })).filter(row => row.sample && row.rows?.length)
  const t = props.trial
  return [
    { key: 'before', label: '试跑前', sample: t?.before, rows: t?.before_processes },
    { key: 'after', label: '试跑中', sample: t?.after, rows: t?.after_processes },
    { key: 'last', label: '停止前', sample: props.summary?.last, rows: props.summary?.last.processes },
  ].filter(row => row.sample && row.rows?.length)
})
const frame = computed(() => {
  if (!review.value) return null
  const choices = snapshots.value
  const preferred = props.auto ? 'adjusted' : props.trial?.execution ? 'last' : 'after'
  return choices.find(f => f.key === selectedKey.value) ??
    choices.find(f => f.key === preferred) ?? choices.at(-1)
})
const rows = computed(() => props.round?.processes ?? frame.value?.rows ?? [])
const origin = computed(() => props.round?.core ?? props.summary?.last.core)
const peer = computed(() => props.auto?.replan?.target_core ?? props.round?.replan_core ??
  props.trial?.targets?.find(t => t.suggested_core != null)?.suggested_core)
const current = computed(() => props.round ?? frame.value?.sample)
const last = computed(() => snapshots.value.at(-1))
const waiting = computed(() => props.round && !props.round.window_ready)
const trying = computed(() => props.trial?.status === 'running')
const measured = computed(() => {
  if (trying.value) return props.trial.before
  if (waiting.value && props.auto) return last.value?.sample
  return current.value
})
const compare = computed(() => {
  if (props.auto) return props.auto.samples.pressure
  if (props.trial && (props.trial.status === 'running' || props.round?.trial?.execution?.status === 'active' || frame.value?.key === 'after')) return props.trial.before
  return null
})
const warning = computed(() => {
  if (!props.auto || !compare.value || frame.value?.key === 'idle') return ''
  if (compare.value.foreground_samples < 20) return '竞争基线仅 ' + compare.value.foreground_samples + ' / 20 个样本，结果仅供参考'
  if (measured.value?.foreground_samples < 20) return '本阶段仅 ' + measured.value.foreground_samples + ' / 20 个样本，结果仅供参考'
  return ''
})
function delta(key) {
  if (warning.value) return ''
  const n = measured.value?.[key], base = compare.value?.[key]
  if (n == null || !base || measured.value === compare.value || frame.value?.key === 'idle') return ''
  return change('', (n / base - 1) * 100)
}
const caption = computed(() => {
  if (review.value) return '阶段快照 · ' + (frame.value?.label ?? '无数据')
  if (props.round.phase === 'rollback') return '已恢复设置 · 同压力核验'
  const moved = rows.value.filter(r => r.running && r.core !== origin.value)
  if (moved.length) return moved.length + ' 个后台已迁至 CPU ' + moved[0].core
  if (rows.value.some(r => r.priority !== r.original_priority && r.running)) return '优先级已调整'
  return 'CPU ' + origin.value + ' · ' + rows.value.filter(r => r.running).length + ' 个实验进程'
})
const samples = computed(() => props.round?.recent_latencies ?? [])
const peak = computed(() => Math.max(75, ...samples.value))
const reading = computed(() => {
  if (trying.value) return '试跑前 · 等待复测'
  if (props.round?.trial?.execution?.status === 'active') return waiting.value ? '执行中 · 采样中' : '执行中 · 最近 ' + props.round.window_seconds + ' 秒'
  if (review.value) return frame.value?.label
  if (waiting.value && props.auto && last.value) return '上段 · ' + last.value.label
  return waiting.value ? '采样中' : '最近 ' + props.round.window_seconds + ' 秒'
})
const metrics = [
  { key: 'foreground_p95_ms', title: '前台延迟 P95', unit: 'ms', hint: '越低越好' },
  { key: 'background_tasks_per_second', title: '后台吞吐', unit: '任务/秒', hint: '越高越好' },
]
</script>

<template>
  <div class="focus">
    <div v-if="review && snapshots.length" class="replay" role="group" aria-label="按阶段回看">
      <strong>回看进程</strong>
      <button v-for="f in snapshots" :key="f.key" :aria-pressed="frame.key === f.key"
        @click="selectedKey = f.key">{{ f.label }}</button>
    </div>
    <ProcessArena v-if="rows.length" :rows="rows" :origin="origin" :peer="peer" :loads="loads"
      :frozen="review" :caption="caption" :preview="preview" :trial="trial" />
    <section v-else class="panel"><h2>没有可回看的完整进程快照</h2><p>请查看本轮决策或重新实验。</p></section>
    <section class="panel numbers" aria-label="响应与吞吐">
      <div class="line"><h2>实验指标</h2><b>{{ reading }}</b></div>
      <div v-for="metric in metrics" :key="metric.key" class="metric">
        <div class="line">{{ metric.title }}<span>{{ metric.hint }}</span></div>
        <strong>{{ measured?.[metric.key] ?? '—' }}</strong> {{ metric.unit }}
        <b v-if="delta(metric.key)">{{ delta(metric.key) }}</b>
      </div>
      <div class="line extra">{{ review ? '' : '当前' }}后台驻留内存 <strong>{{ current?.background_memory_mb == null ? '—' : current.background_memory_mb + ' MiB' }}</strong></div>
      <div class="line extra">{{ review ? '' : '当前' }}定时超时 <strong :class="{missed:current?.periodic_misses > 0}">{{ current?.periodic_tasks ? current.periodic_misses + ' / ' + current.periodic_tasks : '—' }}</strong></div>
      <p v-if="warning" class="missed">{{ warning }}</p>
      <p v-else-if="trying">试跑结束后对比完整窗口</p>
      <p v-else-if="waiting">当前窗口已完成 {{ current.foreground_samples }} 个前台任务</p>
      <p v-else-if="compare && frame?.key !== 'idle' && compare !== measured">变化相对{{ auto ? '同核竞争' : '试跑前' }} · 样本 {{ current?.foreground_samples ?? '—' }}</p>
      <p v-else>前台样本 {{ current?.foreground_samples ?? '—' }} 个</p>
      <div v-if="samples.length" class="wave">
        <div class="line">最近 {{ samples.length }} 个任务 <strong>{{ samples.at(-1) }} ms</strong></div>
        <div class="bars" role="img" :aria-label="'前台任务耗时，最近峰值 ' + Math.max(...samples) + ' 毫秒'">
          <i v-for="(ms, i) in samples" :key="i" :title="ms + ' ms'"
            :style="{height: Math.max(6, ms / peak * 100) + '%',background: ms <= 35 ? '#56dac4' : ms <= 75 ? '#f9c465' : '#ff8287'}"></i>
        </div>
      </div>
      <div v-else-if="review && (auto?.samples.pressure || trial?.before)" class="reference">
        <b>{{ auto ? '竞争基线' : '试跑前参考' }}</b>
        <p>{{ (auto?.samples.pressure ?? trial?.before)?.foreground_p95_ms ?? '—' }} ms · {{ (auto?.samples.pressure ?? trial?.before)?.background_tasks_per_second ?? '—' }} 任务/秒</p>
        <span>仅回看记录，不启动负载</span>
      </div>
    </section>
  </div>
</template>
<style scoped>
.focus { display:grid; grid-template-columns:minmax(0,1fr) clamp(242px,28%,325px); gap:12px }
.numbers { min-width:0; padding:16px; color:#405367; font-size:13px; font-variant-numeric:tabular-nums }
.line,.replay { display:flex; align-items:center; flex-wrap:wrap; gap:4px; justify-content:space-between }
h2 { font-size:16px; margin:0 }
.line b,.metric b { font-size:12px; color:#0f6863 }
.metric { margin:15px 0; padding-bottom:12px; border-bottom:1px solid #e3eaf0 }
.metric strong { display:inline-block; font-size:26px; margin-top:2px; color:#142c44; letter-spacing:-.6px }
.metric b { display:block; color:#485c77 }
.line span, p, .reference span { color:#607088; font-size:12px }
.extra { margin:10px 0 }
.extra strong { font-size:14px; color:#18344c }
.wave,.reference { background:#122b40; color:#e6f3f6; padding:10px; border-radius:10px; font-size:12px; margin-top:12px }
.bars { display:flex; align-items:flex-end; gap:2px; height:50px; margin-top:8px }
.bars i { flex:1; border-radius:2px 2px 0 0 }
.reference { background:#eff5f8; color:#264461 }
.replay { grid-column:1/-1; justify-content:flex-start; gap:6px; font-size:13px }
.replay strong { margin-right:6px }
.replay button { min-height:30px; font-size:12px; background:white; border-color:#d5e0e9; color:#3a5268 }
.replay button[aria-pressed=true] { color:white; background:#124f54; border-color:#124f54 }
@media(max-width:1150px) and (min-width:961px), (max-width:790px) {
  .focus {grid-template-columns:1fr}
  .numbers {display:grid;grid-template-columns:1fr 1fr;gap:10px}
  .numbers>.line:first-child,.wave,.reference,.numbers>p{grid-column:1/-1;margin:0}
  .metric,.extra{margin:0}
}
</style>
