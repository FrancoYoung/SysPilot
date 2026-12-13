export function change(label, percent) {
  if (percent == null || !Number.isFinite(percent)) return label + '暂无对照'
  if (Math.abs(percent) < 0.05) return label + '持平'
  return label + (percent > 0 ? '提高 ' : '下降 ') + Math.abs(percent).toFixed(1) + '%'
}

export function outcome(verdict) {
  if (!verdict) return '正在复测'
  if (verdict.gain == null || verdict.loss == null || verdict.reason?.includes('样本不足')) return verdict.reason
  return change('延迟', -verdict.gain) + '，' + change('吞吐', -verdict.loss)
}

export function autoStages(auto) {
  if (!auto) return []
  const replan = Boolean(auto.samples.attempt_1)
  const rows = [
    ['idle', '无压力'], ['pressure', '同核竞争'],
    ...(replan ? [['attempt_1', 'A · 降优', 'warn']] : []),
    ['adjusted', replan ? 'B · 迁核' : 'A · 降优',
      !auto.verdict ? '' : auto.verdict.keep ? 'good' : 'warn'],
    ['rollback', '同压恢复'],
  ]
  return rows.map(([key, label, tone]) => ({ key, label, tone, sample: auto.samples[key] }))
}

export const priorities = { Idle: '空闲', 'Below Normal': '低于普通', Normal: '普通', 'Above Normal': '高于普通' }
export const priority = p => priorities[p] ?? p ?? '—'

export function actionText(target) {
  if (!target) return ''
  const parts = []
  if (target.suggested_core != null && target.suggested_core !== target.core) {
    parts.push('CPU ' + target.core + ' → CPU ' + target.suggested_core)
  }
  if (target.suggested_priority && target.suggested_priority !== target.priority) {
    parts.push(priority(target.priority) + ' → ' + priority(target.suggested_priority))
  }
  if (target.suggested_eco_qos) parts.push('开启 EcoQoS')
  if (target.suggested_memory_priority != null) parts.push('内存优先级 → ' + target.suggested_memory_priority)
  if (target.trim_memory) parts.push('修剪工作集')
  return parts.join(' · ')
}

export function replayToStep(key, auto) {
  if (!key) return null
  if (auto) {
    return ({ idle: 0, pressure: 1, attempt_1: 3, adjusted: 4, rollback: 5 })[key] ?? null
  }
  return ({ before: 1, after: 4, last: 5 })[key] ?? null
}

export function stepToReplay(stepIndex, auto, trial) {
  if (auto) {
    const map = { 0: 'idle', 1: 'pressure', 2: 'pressure', 3: auto.samples?.attempt_1 ? 'attempt_1' : 'adjusted', 4: 'adjusted', 5: 'rollback' }
    const key = map[stepIndex]
    return key && auto.samples?.[key] ? key : ''
  }
  const map = { 0: 'before', 1: 'before', 2: 'before', 3: 'after', 4: 'after', 5: 'last' }
  const key = map[stepIndex]
  if (key === 'before' && trial?.before) return 'before'
  if (key === 'after' && trial?.after) return 'after'
  return 'last'
}

// The selected snapshot explains a past action. The six steps still show the final outcome.
export function replayStory(key, auto, trial) {
  if (key === 'before' && trial) return ['回看 · 试跑前', '记录调整前的进程位置和优先级，作为本次试跑的对照。']
  if (key === 'after' && trial) return ['回看 · 试跑中', trial.report?.summary ?? '显示恢复设置前的最后一次采样。']
  if (key === 'last') return ['回看 · 停止前', '这是结束实验前最后一次观测到的进程分布。']
  const sample = auto?.samples[key]
  if (!sample) return null
  if (key === 'idle') return ['回看 · 无压力', '只有前台和定时任务，记录加入后台负载前的响应。']
  if (key === 'pressure') return ['回看 · 同核竞争', auto.diagnosis?.reason ?? '后台与前台共用一个逻辑核，作为调度前的对照。']
  if (key === 'attempt_1') return ['回看 · 策略 A 同核降优', auto.attempt_1.reason]
  if (key === 'adjusted') {
    const title = auto.replan ? '策略 B 迁至 CPU ' + auto.replan.target_core : '策略 A 同核降优'
    return ['回看 · ' + title, auto.verdict ? outcome(auto.verdict) : '未取得完整复测结果。']
  }
  if (key === 'rollback') return ['回看 · 同压恢复', '撤销调度设置，保持后台压力，复测前台响应和后台吞吐。']
  return null
}

export function autoStory(auto, phase) {
  const { status, samples, verdict, attempt_1: a, replan } = auto
  if (status && status !== 'completed') {
    return [{ skipped: '无需调整', failed: '实验中止', cancelled: '已停止' }[status] ?? '实验结束', auto.message]
  }
  const name = replan ? '策略 B' : '策略 A'
  if (phase === 'idle') return ['记录无压力表现', '先测前台响应与定时任务，再让后台进程加入同一逻辑核。']
  if (phase === 'pressure') return ['后台加入同核竞争', '无压力 P95 为 ' + samples.idle.foreground_p95_ms + ' ms，正在测量两个后台进程带来的变化。']
  if (phase === 'adjusted') return ['策略 A · 降低后台优先级',
    '前台 P95 从 ' + samples.idle.foreground_p95_ms + ' 升至 ' + samples.pressure.foreground_p95_ms + ' ms。已对 ' + auto.pids.length + ' 个后台进程降优，复测吞吐代价。']
  if (phase === 'replan') return ['策略 B · 后台迁至 CPU ' + replan.target_core,
    'A 的吞吐下降 ' + a.verdict.loss.toFixed(1) + '%，超过 15% 上限。已撤销降优，改试迁核与工作集修剪。']
  if (!verdict) return ['等待实验结果', auto.message]
  if (!verdict.keep) return [status ? '已自动回滚' : '恢复设置，复核中', name + ' 未通过保留条件。' + verdict.reason + '。']
  const result = name + ' 相对同核竞争，' + outcome(verdict) + '。'
  if (phase === 'kept') return [name + ' 达标', result + '短时保留后恢复。']
  return status ? ['已恢复设置，负载已停止', result + '同压力对照已完成。'] :
    ['恢复设置，保留压力', result + '正在复测恢复后的表现。']
}

export function buildMarkdownReport(record, decisions = {}) {
  const fmt = (val, unit = '') => (val == null ? '—' : unit ? `${val} ${unit}` : String(val))
  const misses = s => (s?.periodic_tasks ? `${s.periodic_misses} / ${s.periodic_tasks}` : '—')
  const modeLabel = record.mode === 'auto' ? '一键自动对照（含反思重规划）' : '手动沙箱实验'
  const decisionLabel = record.targets?.length ? (decisions[record.decision] ?? record.decision) : '无调整'
  const finished = record.finished ? new Date(record.finished).toLocaleString('zh-CN', { hour12: false }) : new Date().toLocaleString('zh-CN', { hour12: false })
  const lines = [
    '# SysPilot 智能调度实验报告',
    '',
    `- **实验 ID**：\`${record.id ?? '—'}\``,
    `- **实验模式**：${modeLabel}`,
    `- **结束时间**：${finished}`,
    `- **实验条件**：前台核 \`CPU ${record.core ?? '—'}\` · 后台 \`${record.workers ?? 0}\` 进程 · 采样窗口 \`${record.window ?? '—'}s\``,
    `- **调度策略**：${decisionLabel}`,
  ]
  if (record.intent?.summary) lines.push(`- **调度目标**：${record.intent.summary}`)
  if (record.rates?.gain != null || record.rates?.loss != null) {
    lines.push(`- **核心收益**：${change('前台 P95 ', -(record.rates.gain ?? NaN))}，${change('后台吞吐', -(record.rates.loss ?? NaN))}`)
  }
  const memFreed = record.memory_freed_mb ?? record.verdict?.memory_freed_mb
  if (memFreed != null && Math.abs(memFreed) >= 1) {
    lines.push(`- **物理内存释放**：${memFreed > 0 ? `释放 ${memFreed.toFixed(1)} MiB` : `变化 ${Math.abs(memFreed).toFixed(1)} MiB`}`)
  }
  if (record.execution?.started_at) {
    const start = new Date(record.execution.started_at).toLocaleTimeString('zh-CN', { hour12: false })
    const end = record.execution.ended_at ? new Date(record.execution.ended_at).toLocaleTimeString('zh-CN', { hour12: false }) : '进行中'
    const execState = ({ active: '持续执行中', restored: '已撤销并恢复', restore_failed: '恢复异常', failed: '执行失败' })[record.execution.status] ?? record.execution.status
    lines.push(`- **持续执行记录**：${start} ~ ${end}（${execState}）`)
  }
  lines.push('', '## 1. 结论与依据', '')
  if (record.diagnosis?.reason) lines.push(`- **竞争诊断**：${record.diagnosis.reason}`)
  if (record.attempt_1?.reason) lines.push(`- **策略 A 回滚**：${record.attempt_1.reason}`)
  if (record.replan?.reason) lines.push(`- **策略 B 重规划**：${record.replan.reason}`)
  if (record.message) lines.push(`- **最终结论**：${record.message}`)
  if (record.verdict?.reason) lines.push(`- **判定说明**：${record.verdict.reason}`)

  lines.push('', '## 2. 分阶段实测指标对照', '', '| 阶段 | 前台样本 | 前台 P95 (ms) | 后台吞吐 (任务/秒) | 后台 RSS (MiB) | 定时超时/到期 |', '| :--- | :---: | :---: | :---: | :---: | :---: |')
  const stageDefs = record.mode === 'auto'
    ? [
        ['idle', '无压力参考'],
        ['pressure', '同核竞争'],
        ...(record.samples?.attempt_1 ? [['attempt_1', 'A · 同核降优（已回滚）']] : []),
        ['adjusted', record.samples?.attempt_1 ? 'B · 迁核与修剪工作集' : '调度后复测'],
        ['rollback', '同压力回滚核验'],
      ]
    : [
        ['idle', '无压力基线'],
        ['pressure', '后台施压（调整前）'],
        ['adjusted', '试跑验证（调整后）'],
        ['applied', '策略持续执行中'],
        ['recovery', '解除压力后'],
      ]
  for (const [key, label] of stageDefs) {
    const s = record.samples?.[key]
    if (!s) continue
    lines.push(`| ${label} | ${fmt(s.foreground_samples)} | ${fmt(s.foreground_p95_ms)} | ${fmt(s.background_tasks_per_second)} | ${fmt(s.background_memory_mb)} | ${misses(s)} |`)
  }

  if (record.targets?.length) {
    lines.push('', '## 3. 受管进程调度与 Win32 读回审计', '', '| PID | 调度动作 | 恢复读回优先级 | 恢复读回核心 |', '| :---: | :--- | :---: | :---: |')
    for (const target of record.targets) {
      lines.push(`| ${target.pid} | ${actionText(target) || priority(target.priority)} | ${priority(target.readback)} | ${target.readback_core != null ? `CPU ${target.readback_core}` : '—'} |`)
    }
  }
  lines.push('')
  return lines.join('\n')
}

export function downloadMarkdown(filename, content) {
  const blob = new Blob([content], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
