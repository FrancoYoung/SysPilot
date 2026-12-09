<script setup>
import { computed, ref, watch } from 'vue'

const props = defineProps({
  round: Object, auto: Object, plan: Object, trial: Object,
  busy: String, error: String, connected: Boolean,
  engines: Object, priorities: Object, decisions: Object,
})

const titles = ['负载感知', '竞争诊断', '策略选择', '授权执行', '收益复测', '恢复核验']
const selected = ref(null)
const percent = n => n == null ? '无法计算' : n.toFixed(1) + '%'
const metric = (n, unit) => n == null ? '暂无样本' : n + ' ' + unit
const priority = value => props.priorities[value] ?? value
const source = computed(() => props.auto ? '自动对照 · 本地规则'
  : props.engines[props.plan?.engine] ?? (props.trial ? '手动试跑' : '实时观察'))

function evidence(sample) {
  if (!sample) return '等待实验采样。'
  if (sample.phase === 'system') return '整机 CPU ' + sample.system_cpu_percent + '% · 内存 ' + sample.system_memory_percent + '%'
  return '前台 P95 ' + metric(sample.foreground_p95_ms, 'ms') + ' · 后台 ' +
    metric(sample.background_tasks_per_second, '任务/秒') + ' · 定时超时 ' + metric(sample.periodic_misses, '次')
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
    const { samples, diagnosis, pids, verdict, status, message } = auto
    const phase = auto.final_phase ?? round?.phase
    const collecting = Boolean(round) && (phase === 'idle' || phase === 'pressure')
    mark(0, collecting ? '采样中' : '已采样', samples.idle
      ? '无压力 P95 ' + metric(samples.idle.foreground_p95_ms, 'ms') + ' · 竞争时 ' + evidence(samples.pressure ?? round)
      : message, collecting ? 'active' : 'done')
    if (diagnosis) {
      mark(1, '已诊断', '前台 P95 从 ' + metric(diagnosis.baseline, 'ms') + ' 变为 ' +
        metric(diagnosis.current, 'ms') + '。' + diagnosis.reason)
      mark(2, status === 'skipped' ? '不调整' : '降低后台', status === 'skipped' ? message :
        '前台优先。只允许将本轮两个后台进程从普通降至低于普通。')
    }
    if (pids) {
      mark(3, '已执行', '启动时已确认。后台 PID ' + pids.join('、') + ' 已降至低于普通，执行时读回一致。')
      mark(4, '复测中', '保持相同负载，采集 3 秒数据。改善至少 20%、吞吐损失不超过 15%，且两段各有至少 20 个前台样本才保留。', 'active')
    }
    if (verdict) {
      mark(4, verdict.keep ? '短时保留' : '触发回滚', 'P95 改善 ' + percent(verdict.gain) +
        ' · 吞吐损失 ' + percent(verdict.loss) + '。' + verdict.reason + (verdict.keep ? '，保留 2 秒后恢复。' : '。'), verdict.keep ? 'done' : 'warn')
    }
    if (status === 'completed') {
      mark(5, '已恢复', message + '回滚后 ' + evidence(samples.rollback))
    } else if (status === 'failed' || status === 'cancelled' || !round && !status) {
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
  const ready = sample?.phase === 'system' || sample?.foreground_p95_ms != null
  mark(0, ready ? '已采样' : round ? '采样中' : '待开始', sample ? evidence(sample) :
    '输入调度意图可分析本机负载，也可以启动单核自动对照。', ready ? 'done' : 'active')
  if (busy === 'preview') {
    mark(1, '分析中', '正在结合调度意图和本次采样生成建议。', 'active')
    return end()
  }
  if (error && !plan) {
    mark(1, '未完成', error, 'warn')
    return end(true)
  }
  if (!plan && !trial) {
    if (ready) mark(1, '待分析', '输入目标后点击「分析意图」，查看本轮建议。', 'active')
    return end()
  }
  if (plan?.clarification) {
    mark(1, '待补充', plan.clarification, 'warn')
    return end(true)
  }
  mark(1, '已分析', plan?.reason ?? trial.intent?.summary ?? '当前只保留了试跑结果。')
  if (plan && !plan.targets.length) {
    mark(2, '不调整', plan.reason, 'done')
    return end(true)
  }
  const actions = plan ? plan.targets.map(row => 'PID ' + row.pid + ' · ' + priority(row.priority) + ' → ' + priority(row.suggested_priority))
    : (trial.actions ?? []).map(row => row.count + ' 个进程 · ' + priority(row.before) + ' → ' + priority(row.after))
  mark(2, plan ? props.decisions[plan.decision] ?? '已有建议' : '试跑策略', actions.join('；') || '未记录完整调整。')
  if (!trial) {
    if (!round || round.phase !== plan.evidence.phase) {
      mark(3, '已失效', '实验阶段已变化，请重新分析。', 'warn')
      return end(true)
    }
    mark(3, error ? '执行受阻' : busy === 'trial' ? '执行中' : '待确认',
      error || '尚未修改优先级。点击下方「试跑该策略」后才会执行。', error ? 'warn' : 'active')
    return end()
  }
  mark(3, trial.actions?.length ? '已执行' : '未确认', actions.join('；') || '未取得完整执行记录。')
  if (trial.status === 'running') {
    mark(4, '复测中', '试跑前 ' + evidence(trial.before) + '。采样约 5 秒后恢复。', 'active')
    return end()
  }
  mark(4, trial.status === 'completed' ? '已复测' : '未完成',
    trial.report?.summary ?? (trial.after ? evidence(trial.after) : '未取得完整对照数据。'), trial.status === 'completed' ? 'done' : 'warn')
  mark(5, trial.restored ? '已恢复' : '恢复异常', trial.restored ?
    '手动试跑已结束，已恢复优先级。试跑结果不会持续生效。' : '仍有优先级未恢复，请结束实验清理负载。', trial.restored ? 'done' : 'warn')
  return end()
})

watch(() => [props.round?.id, props.plan?.analysis_id, props.auto?.id, props.busy === 'preview'].join('|'), () => { selected.value = null })
const index = computed(() => selected.value ?? flow.value.focus)
const detail = computed(() => flow.value.steps[index.value])
</script>

<template>
  <section class="panel decision-flow" aria-labelledby="flow-title">
    <div class="flow-head">
      <h2 id="flow-title">Agent 决策流程</h2>
      <span>{{ source }}</span>
      <small v-if="!connected">连接中断，显示最近状态</small>
      <small v-else role="status">{{ flow.steps[flow.focus].title }} · {{ flow.steps[flow.focus].label }}</small>
    </div>
    <ol>
      <li v-for="(step, i) in flow.steps" :key="step.title" :class="step.state">
        <button type="button" :aria-pressed="index === i" aria-controls="flow-detail" @click="selected = i === selected ? null : i">
          <span class="number">{{ step.state === 'done' ? '✓' : i + 1 }}</span>
          <strong>{{ step.title }}</strong>
          <span>{{ step.label }}</span>
        </button>
      </li>
    </ol>
    <div id="flow-detail" :class="detail.state">
      <strong>{{ detail.title }}</strong>
      <span>{{ detail.detail }}</span>
      <button v-if="selected != null" type="button" @click="selected = null">跟随进度</button>
    </div>
  </section>
</template>

<style scoped>
.flow-head, #flow-detail { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.flow-head h2 { margin: 0; }
.flow-head span { font-size: 12px; color: #115e59; background: #e6f7f5; border-radius: 20px; padding: 4px 10px; }
.flow-head small { margin-left: auto; color: #475569; }
ol { display: grid; grid-template-columns: repeat(6, 1fr); gap: 18px; list-style: none; padding: 0; margin: 18px 0 12px; }
li { position: relative; min-width: 0; }
li:not(:last-child)::after { content: ''; position: absolute; width: 18px; height: 2px; background: #dce4ed; top: 50%; left: 100%; }
li.done::after { background: #5bbab1; }
.pending { --ink: #64748b; --tint: #f8fafc; }
.done { --ink: #0f766e; --tint: #ecfdf5; }
.active { --ink: #1d4ed8; --tint: #eff6ff; }
.warn { --ink: #92400e; --tint: #fffbeb; }
li button { display: grid; justify-items: center; gap: 4px; width: 100%; padding: 9px 2px; font-size: 12px; background: var(--tint); color: var(--ink); border: 1px solid transparent; }
li button[aria-pressed=true] { border-color: currentColor; box-shadow: 0 0 0 2px var(--tint); }
li strong { font-size: 14px; color: #1e293b; }
.number { border-radius: 50%; background: var(--ink); color: white; width: 20px; line-height: 20px; }
#flow-detail { background: var(--tint); border-radius: 10px; padding: 12px 14px; font-size: 14px; color: #334155; line-height: 1.6; }
#flow-detail strong { color: var(--ink); }
#flow-detail span { flex: 1 1 250px; overflow-wrap: anywhere; }
#flow-detail button { min-height: 30px; padding: 3px 8px; color: #0f766e; background: white; font-size: 13px; }
@media (max-width: 800px) {
  ol { grid-template-columns: repeat(3, 1fr); gap: 8px; }
  li::after { display: none; }
  .flow-head small { margin: 0; }
}
</style>
