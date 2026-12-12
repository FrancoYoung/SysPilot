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
