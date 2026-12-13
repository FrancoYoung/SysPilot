<script setup>
import { computed, ref, watch } from 'vue'

import { autoStory, outcome, replayStory, replayToStep, stepToReplay } from '../experiment'

const props = defineProps({
  round: Object, auto: Object, plan: Object, trial: Object,
  busy: String, error: String, connected: Boolean, finished: Boolean, replayKey: String,
  engines: Object, priorities: Object, decisions: Object,
})
const emit = defineEmits(['update:replayKey'])

const titles = ['负载感知', '竞争诊断', '策略选择', '授权执行', '收益复测', '恢复核验']
const selected = ref(null)
const percent = n => n == null ? '无法计算' : n.toFixed(1) + '%'
const metric = (n, unit) => n == null ? '暂无样本' : n + ' ' + unit
const priority = value => props.priorities[value] ?? value
const source = computed(() => {
  if (props.auto) return '自动对照 · 本地规则'
  return props.engines[props.plan?.engine ?? props.trial?.engine] ?? (props.trial ? '手动试跑' : '实时观察')
})

function evidence(sample) {
  if (!sample) return '等待实验采样。'
  if (sample.phase === 'system') return '整机 CPU ' + sample.system_cpu_percent + '% · 内存 ' + sample.system_memory_percent + '%'
  const parts = [
    '前台 P95 ' + metric(sample.foreground_p95_ms, 'ms'),
    '后台 ' + metric(sample.background_tasks_per_second, '任务/秒'),
  ]
  if (sample.background_memory_mb != null) parts.push('后台内存 ' + sample.background_memory_mb + ' MiB')
  parts.push('定时超时 ' + metric(sample.periodic_misses, '次'))
  return parts.join(' · ')
}

function describeAction(row) {
  const parts = []
  if (row.suggested_priority && row.suggested_priority !== row.priority) {
    parts.push('优先级 ' + priority(row.priority) + ' → ' + priority(row.suggested_priority))
  }
  if (row.suggested_core != null && row.suggested_core !== row.core) {
    parts.push('迁核 CPU ' + row.suggested_core)
  }
  if (row.suggested_eco_qos) parts.push('EcoQoS')
  if (row.trim_memory) parts.push('修剪内存工作集')
  return 'PID ' + row.pid + ' · ' + (parts.join(' + ') || priority(row.priority))
}

const flow = computed(() => {
  const { round, auto, plan, busy, error } = props
  const steps = titles.map(title => ({ title, label: '待处理', state: 'pending', detail: '尚未进入此环节。' }))
  let focus = 0
  function mark(index, label, detail, state = 'done') {
    Object.assign(steps[index], { label, detail, state })
    focus = index
  }
  function end(skip = false) {
    if (skip) {
      for (const step of steps.slice(focus + 1)) {
        Object.assign(step, { label: '未执行', detail: '本次流程已结束，未执行此步骤。' })
      }
    }
    return { steps, focus }
  }

  if (auto) {
    const { samples, diagnosis, pids, verdict, status, message, attempt_1: attempt1, replan } = auto
    const phase = auto.final_phase ?? round?.phase
    const collecting = Boolean(round) && (phase === 'idle' || phase === 'pressure')
    mark(0, collecting ? '采样中' : '已采样', samples.idle
      ? '无压力 P95 ' + metric(samples.idle.foreground_p95_ms, 'ms') + ' · 竞争时 ' + evidence(samples.pressure ?? round)
      : message, collecting ? 'active' : 'done')
    if (diagnosis) {
      mark(1, '已诊断', '前台 P95 从 ' + metric(diagnosis.baseline, 'ms') + ' 变为 ' +
        metric(diagnosis.current, 'ms') + '。' + diagnosis.reason)
      mark(2, status === 'skipped' ? '不调整' : replan ? '反思重规划' : '策略 A', status === 'skipped' ? message :
        replan ? replan.reason : '策略 A：将两个后台进程从普通降至低于普通，若吞吐损失超 15% 将自动触发 Agent 重规划。')
    }
    if (pids) {
      mark(3, replan ? '已执行 B' : '已执行 A', replan
        ? '策略 A 回滚后，已对后台 PID ' + pids.join('、') + ' 执行策略 B：迁移至 CPU ' + replan.target_core + ' + 修剪内存工作集。'
        : '已确认执行。后台 PID ' + pids.join('、') + ' 已降至低于普通，执行时读回一致。')
      mark(4, phase === 'replan' ? '重规划复测中' : '复测中', phase === 'replan'
        ? '正在复测策略 B（迁核 + 内存修剪），验证前台延迟、后台吞吐与内存释放效果。'
        : '保持相同负载采集 3 秒。改善 ≥ 20% 且吞吐损失 ≤ 15% 才保留，否则自动回滚并重规划。', 'active')
    }
    if (verdict && phase !== 'replan') {
      const memNote = verdict.memory_freed_mb > 1 ? ' · 释放内存 ' + verdict.memory_freed_mb.toFixed(0) + ' MiB' : ''
      const aNote = attempt1 ? '（策略 A 吞吐损失 ' + percent(attempt1.verdict?.loss) + ' 已回滚；策略 B 结果：' : ''
      const result = outcome(verdict)
      const reason = result === verdict.reason ? '' : '。' + verdict.reason
      const tail = attempt1 ? '）' : ''
      mark(4, verdict.keep ? (replan ? '重规划达标' : '短时保留') : '触发回滚',
        aNote + result + memNote + reason + tail, verdict.keep ? 'done' : 'warn')
    }
    if (status === 'completed') {
      mark(5, '已恢复', message + ' 回滚后 ' + evidence(samples.rollback))
    } else if (status === 'failed' || status === 'cancelled' || status === 'unknown' || (!round && !status)) {
      const interrupted = phase === 'rollback' || verdict ? 5 : diagnosis && !pids ? 3 : focus
      mark(interrupted, status === 'cancelled' ? '已停止' : '未完成', message, 'warn')
      return end(true)
    } else if (phase === 'rollback') {
      mark(5, '核验中', message, 'active')
    }
    return end(status === 'skipped')
  }

  const trial = !plan || (plan.analysis_id && plan.analysis_id === props.trial?.analysis_id) ? props.trial : null
  const sample = plan?.evidence ?? trial?.before ?? round
  if (props.finished && !trial && !plan && !busy && !error) {
    mark(0, '已停止', '已结束本轮采样，未执行试跑。')
    return end(true)
  }
  const ready = sample?.phase === 'system' || sample?.foreground_p95_ms != null
  mark(0, ready ? '已采样' : round ? '采样中' : '待开始', sample ? evidence(sample) :
    '输入真实场景诉求让 Agent 诊断，或直接点击「一键智能对照」。', ready ? 'done' : 'active')
  if (busy === 'preview') {
    mark(1, '分析中', 'Agent 正在理解你的场景诉求并结合系统指标规划多维调度策略。', 'active')
    return end()
  }
  if (error && !plan) {
    mark(1, '未完成', error, 'warn')
    return end(true)
  }
  if (!plan && !trial) {
    if (ready) mark(1, '待分析', '选择下方场景或输入诉求，查看 Agent 的诊断与组合调度方案。', 'active')
    return end()
  }
  if (plan?.clarification) {
    mark(1, '待补充', plan.clarification, 'warn')
    return end(true)
  }
  mark(1, '已分析', plan?.reason ?? trial.intent?.summary ?? '当前只保留了试跑结果。')
  if (plan && !plan.targets.length) {
    mark(2, '观察建议', plan.reason, 'done')
    return end(true)
  }
  const actions = plan ? plan.targets.map(describeAction)
    : (trial.actions ?? []).map(row => {
      const ops = []
      if (row.after && row.after !== row.before) ops.push(priority(row.before) + ' → ' + priority(row.after))
      if (row.after_core != null) ops.push('迁核 CPU ' + row.after_core)
      if (row.eco_qos) ops.push('EcoQoS')
      if (row.trim_memory) ops.push('修剪内存')
      return row.count + ' 个进程 · ' + (ops.join(' + ') || '已调整')
    })
  mark(2, plan ? props.decisions[plan.decision] ?? '已有建议' : '试跑策略', actions.join('；') || '未记录完整调整。')
  if (!trial) {
    if (!round || round.phase !== plan.evidence.phase) {
      mark(3, '已失效', '实验阶段已变化，请重新分析。', 'warn')
      return end(true)
    }
    mark(3, error ? '执行受阻' : busy === 'trial' ? '执行中' : '待确认',
      error || '尚未改动任何进程。点击「授权试跑」后才会执行。', error ? 'warn' : 'active')
    return end()
  }
  mark(3, trial.actions?.length ? '已执行' : '未确认', actions.join('；') || '未取得完整执行记录。')
  if (trial.status === 'running') {
    mark(4, '复测中', '试跑前 ' + evidence(trial.before) + '。采样约 5 秒后自动恢复。', 'active')
    return end()
  }
  mark(4, trial.status === 'completed' ? '已复测' : '未完成',
    trial.report?.summary ?? (trial.after ? evidence(trial.after) : '未取得完整对照数据。'), trial.status === 'completed' ? 'done' : 'warn')
  if (trial.execution?.status === 'active' && round) {
    mark(3, '持续执行', actions.join('；'), 'active')
    return end()
  }
  if (trial.execution?.status === 'restore_failed') {
    mark(5, '恢复异常', round ? '请重试取消执行或结束实验。' : '恢复未全部确认，实验负载已停止。', 'warn')
    return end()
  }
  mark(5, trial.restored ? '已恢复' : '恢复异常', trial.restored ?
    '执行器已恢复本次调整的设置。工作集大小可能继续变化。' : '仍有资源设置未恢复，请结束实验清理负载。', trial.restored ? 'done' : 'warn')
  return end()
})

watch(() => [props.round?.id, props.plan?.analysis_id, props.auto?.id, props.replayKey, props.busy === 'preview'].join('|'), () => { selected.value = null })
const story = computed(() => {
  const { round, auto, plan, trial, busy, error, connected } = props
  if (!connected) return ['等待本机服务', '连接后将同步受管进程和实验进度。']
  if (error) return ['操作未完成', error]
  if (busy === 'stop') return ['正在结束实验', '先撤销调度设置，再停止实验负载。']
  if (busy === 'revert') return ['正在取消执行', '恢复调度设置，保留原有负载。']
  if (busy === 'preview') return ['正在分析', '结合当前负载和目标选择调度方案。']
  if (props.finished && props.replayKey && !plan) {
    const replay = replayStory(props.replayKey, auto, trial)
    if (replay) return replay
  }
  if (auto) return autoStory(auto, auto.final_phase ?? round?.phase)
  if (round?.phase === 'recovery') return ['已解除压力', '后台已停止，观察前台延迟能否回到无压力水平。']
  if (plan?.clarification) return ['请补充目标', plan.clarification]
  if (plan && (!trial || plan.analysis_id !== trial.analysis_id)) {
    const summary = plan.intent?.summary || '等待确认方案'
    if (!plan.targets.length) return [plan.evidence.phase === 'system' ? '整机观察' : '暂不调整', summary + ' · 详细分析见左侧调度方案卡。']
    return ['等待授权 · ' + plan.targets.length + ' 个进程', summary + ' · 详细动作与理由见左侧调度方案卡。']
  }
  const execution = trial?.execution?.status
  if (execution === 'restore_failed') return ['恢复未全部确认', round ? '请重试取消执行或结束实验。' : '负载已停止。']
  if (execution === 'active' && round) return ['持续执行 · ' + (props.decisions[trial.decision] ?? '已验证策略'),
    '已对 ' + trial.targets.length + ' 个进程应用策略。当前指标与试跑前比较，可随时取消执行。']
  if (props.finished && execution) return ['执行已结束，负载已停止', '已恢复调度设置。可回看试跑前后及停止前的进程分布。']
  if (execution === 'restored') return ['已取消执行，保留后台压力', '已恢复调度设置，可观察撤销后的表现或再次执行。']
  if (execution === 'failed') return ['执行失败，已恢复设置', '请检查进程状态或重新试跑。']
  if (round?.can_apply && round.processes.every(row => row.running)) return ['试跑达标 · ' + (props.decisions[trial.decision] ?? '已验证策略'),
    '已恢复试跑前设置。点击「执行已验证策略」可持续应用到本轮沙箱。']
  if (trial?.status === 'running') return ['正在试跑 · ' + (props.decisions[trial.decision] ?? '执行中'),
    '已调整 ' + trial.targets.length + ' 个进程。' + trial.duration_seconds + ' 秒后恢复设置，并与试跑前比较。']
  if (trial) return [trial.restored ? (trial.status === 'cancelled' ? '已取消并恢复' : '试跑结束，已恢复设置') : '恢复待核验',
    trial.report?.summary ?? flow.value.steps[flow.value.focus].detail]
  if (props.finished) return ['本轮实验已结束', '负载已停止，本轮没有执行试跑。可回看停止前的进程。']
  if (round?.phase === 'pressure') {
    const baseline = round.baseline_p95_ms
    const current = round.foreground_p95_ms
    return [round.processes.filter(r => r.role === 'background' && r.running).length + ' 个后台进程加入 CPU ' + round.core,
      current != null && baseline ? '前台 P95 从 ' + baseline + ' ms 变为 ' + current + ' ms。选择场景，预览调整范围。' : '正在对比施压前后的响应和吞吐。']
  }
  if (round?.window_ready) return ['无压力基线就绪', '施加压力，观察后台进程加入 CPU ' + round.core + ' 后，前台响应如何变化。']
  if (round) return ['观察无压力基线', '前台和定时任务已绑定 CPU ' + round.core + '。待基线就绪后，加入后台任务观察竞争。']
  return ['观察系统负载', '启动实验，观察后台任务如何影响前台响应，再比较降优和迁核的代价。']
})
const replayFocus = computed(() => (props.finished && props.replayKey ? replayToStep(props.replayKey, props.auto) : null))
const index = computed(() => selected.value ?? replayFocus.value ?? flow.value.focus)
const detail = computed(() => flow.value.steps[index.value])

function onSelectStep(i) {
  selected.value = i === selected.value ? null : i
  if (props.finished && selected.value != null) {
    const nextReplay = stepToReplay(i, props.auto, props.trial)
    if (nextReplay) emit('update:replayKey', nextReplay)
  }
}
</script>

<template>
  <section class="panel decision-flow" aria-labelledby="flow-title">
    <div class="narrative">
    <div class="flow-head">
      <h2 id="flow-title">Agent 决策</h2>
      <span>{{ source }}</span>
      <small v-if="!connected">连接中断</small>
      <small v-else role="status">{{ flow.steps[flow.focus].title }} · {{ flow.steps[flow.focus].label }}</small>
    </div>
    <div class="story" aria-live="polite" aria-atomic="true">
      <strong>{{ story[0] }}</strong><span>{{ story[1] }}</span>
    </div>
    </div>
    <ol>
      <li v-for="(step, i) in flow.steps" :key="step.title" :class="step.state">
        <button type="button" :aria-pressed="index === i" :aria-expanded="selected === i" @click="onSelectStep(i)">
          <span class="number">{{ step.state === 'done' ? '✓' : i + 1 }}</span>
          <strong>{{ step.title }}</strong>
          <span class="step-label" :title="step.label">{{ step.label }}</span>
        </button>
      </li>
    </ol>
    <div v-if="selected != null" id="flow-detail" :class="detail.state">
      <strong>{{ detail.title }}</strong>
      <span>{{ detail.detail }}</span>
      <button v-if="selected != null" type="button" @click="selected = null">跟随进度</button>
    </div>
  </section>
</template>

<style scoped>
.flow-head, #flow-detail { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.flow-head h2 { margin: 0; font-size: 1rem; }
.flow-head span { font-size: 11.5px; color: #115e59; background: #e6f7f5; border-radius: 20px; padding: 3px 9px; font-weight: 600; }
.flow-head small { margin-left: auto; color: #475569; font-size: 12.5px; }
ol { display: grid; grid-template-columns: repeat(6, 1fr); gap: 10px; list-style: none; padding: 0; margin: 12px 0 10px; }
li { position: relative; min-width: 0; }
li:not(:last-child)::after { content: ''; position: absolute; width: 10px; height: 2px; background: #dce4ed; top: 50%; left: 100%; }
li.done::after { background: #5bbab1; }
.pending { --ink: #64748b; --tint: #f8fafc; }
.done { --ink: #0f766e; --tint: #ecfdf5; }
.active { --ink: #1d4ed8; --tint: #eff6ff; }
.warn { --ink: #92400e; --tint: #fffbeb; }
li button { display: grid; justify-items: center; gap: 3px; width: 100%; min-height: auto; padding: 7px 2px; font-size: 11.5px; background: var(--tint); color: var(--ink); border: 1px solid transparent; border-radius: 10px; }
li button[aria-pressed=true] { border-color: currentColor; box-shadow: 0 0 0 2px var(--tint); }
li strong { font-size: 12.5px; color: #1e293b; }
.number { border-radius: 50%; background: var(--ink); color: white; width: 18px; height: 18px; line-height: 18px; font-size: 11px; }
#flow-detail { background: var(--tint); border-radius: 10px; padding: 10px 12px; font-size: 13px; color: #334155; line-height: 1.55; }
#flow-detail strong { color: var(--ink); }
#flow-detail span { flex: 1 1 200px; overflow-wrap: anywhere; }
#flow-detail button { min-height: 26px; padding: 2px 8px; color: #0f766e; background: white; font-size: 12px; border: 1px solid #cceae4; border-radius: 8px; }
@media (max-width: 720px) {
  ol { grid-template-columns: repeat(3, 1fr); gap: 8px; }
  li::after { display: none; }
  .flow-head small { margin: 0; }
}

.decision-flow { background:#11273b; border:0; padding:16px 20px; display:grid; grid-template-columns:minmax(0,1fr) minmax(490px,43%); gap:12px 22px; align-items:center; color:white }
.flow-head h2 { color:#83e7d9; font-size:14px }
.flow-head small { margin-left:4px; color:#c5d6e4; font-size:12px }
.flow-head span { background:#234056; color:#d9e9f6; font-size:12px }
.story { display:grid; gap:3px; margin-top:5px; font-size:13px; line-height:1.5; color:#d1e0ed }
.story strong { color:white; font-size:19px }
ol { margin:0; gap:5px }
li:not(:last-child)::after { width:5px; background:#426077 }
li button { min-height:66px; height:66px; gap:3px; padding:6px 4px; background:#1c374b; color:#b4cbda; font-size:11px; border-radius:8px; align-content:center }
li button strong { color:#eff8ff; font-size:12px; white-space:nowrap }
.step-label { max-width:100%; overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
li.done button { background:#16434b; color:#99efe0 }
li.active button,li button[aria-pressed=true] { background:#23536a; color:white; border-color:#74ccdf; box-shadow:none }
li.warn button { background:#603d29; color:#ffe8bb }
.number { background:#436175 }
.done .number { background:#0b8877 }
.active .number { background:#3977d7 }
.warn .number { background:#a9551e }
#flow-detail { grid-column:1/-1 }
@media(max-width:1060px){.decision-flow{grid-template-columns:1fr}.story strong{font-size:17px}li button{min-height:52px}.number{display:none}}
</style>
