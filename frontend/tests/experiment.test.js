import test from 'node:test'
import assert from 'node:assert/strict'
import { actionText, autoStages, autoStory, buildMarkdownReport, outcome, replayStory, replayToStep, stepToReplay } from '../src/experiment.js'

test('重规划刚开始时 A 的数据仅归到 A，B 仍在采样', () => {
  const a = { foreground_p95_ms: 32 }
  const auto = {
    samples: { idle: {}, pressure: {}, attempt_1: a },
    attempt_1: { reason: '降优损失超限', verdict: { loss: 29 } },
    replan: { target_core: 2 },
  }
  const rows = autoStages(auto)
  assert.deepEqual(rows.map(r => r.key), ['idle', 'pressure', 'attempt_1', 'adjusted', 'rollback'])
  assert.equal(rows[2].sample, a)
  assert.equal(rows[3].sample, undefined)
  assert.match(autoStory(auto, 'replan')[1], /29.0%/)
  assert.equal(replayStory('attempt_1', auto)[1], '降优损失超限')
  assert.equal(replayStory('adjusted', auto), null)
})

test('只试了策略 A 时不显示 B，回看时保持最终结论不变', () => {
  const auto = {
    samples: { adjusted: {}, rollback: {} }, status: 'completed',
    verdict: { keep: true, gain: 22, loss: -13 },
  }
  assert.equal(autoStages(auto)[2].label, 'A · 降优')
  assert.match(replayStory('adjusted', auto)[0], /策略 A/)
  assert.match(autoStory(auto, 'rollback')[1], /延迟下降 22.0%，吞吐提高 13.0%/)
  assert.match(replayStory('rollback', auto)[0], /同压恢复/)
})

test('区分前台改善未达标与样本不足', () => {
  const verdict = { gain: 10, loss: -5, keep: false, reason: '前台改善不足 20%' }
  assert.equal(outcome(verdict), '延迟下降 10.0%，吞吐提高 5.0%')
  verdict.reason = '竞争或调度阶段前台样本不足 20 个'
  assert.equal(outcome(verdict), verdict.reason)
})

test('迁核到 CPU 0 和调优预览只列实际改动', () => {
  assert.equal(actionText({ core: 2, suggested_core: 0, priority: 'Normal',
    suggested_priority: 'Normal', trim_memory: true }), 'CPU 2 → CPU 0 · 修剪工作集')
  assert.match(replayStory('after', null, { report: { summary: '本轮达标' } })[1], /本轮达标/)
})

test('回看阶段与 6 步决策管线双向映射一致', () => {
  const auto = { samples: { idle: {}, pressure: {}, attempt_1: {}, adjusted: {}, rollback: {} } }
  assert.equal(replayToStep('attempt_1', auto), 3)
  assert.equal(replayToStep('adjusted', auto), 4)
  assert.equal(stepToReplay(3, auto, null), 'attempt_1')
  assert.equal(stepToReplay(5, auto, null), 'rollback')
  assert.equal(replayToStep('after', null), 4)
  assert.equal(stepToReplay(4, null, { after: {} }), 'after')
})

test('导出 Markdown 实验报告包含指标对比、内存释放、持续执行与读回审计', () => {
  const md = buildMarkdownReport({
    id: '12345678-abcd',
    mode: 'manual',
    core: 0,
    workers: 4,
    window: 5,
    decision: 'ISOLATE_AND_TRIM',
    intent: { summary: '兼顾前台流畅与后台吞吐' },
    rates: { gain: 92.8, loss: -41.7 },
    memory_freed_mb: 713.3,
    execution: { status: 'restored', started_at: '2026-12-13T10:49:00Z', ended_at: '2026-12-13T10:49:20Z' },
    message: '本次采样达到目标。',
    samples: {
      idle: { foreground_samples: 120, foreground_p95_ms: 29.9, background_tasks_per_second: 0, periodic_misses: 0, periodic_tasks: 5 },
      pressure: { foreground_samples: 24, foreground_p95_ms: 404.8, background_tasks_per_second: 50.4, background_memory_mb: 720.8, periodic_misses: 3, periodic_tasks: 5 },
      adjusted: { foreground_samples: 120, foreground_p95_ms: 29.1, background_tasks_per_second: 71.4, background_memory_mb: 7.5, periodic_misses: 0, periodic_tasks: 5 },
      applied: { foreground_samples: 120, foreground_p95_ms: 29.5, background_tasks_per_second: 72.0, background_memory_mb: 6.2, periodic_misses: 0, periodic_tasks: 5 },
    },
    targets: [{ pid: 9001, core: 0, suggested_core: 2, priority: 'Normal', suggested_priority: 'Normal', trim_memory: true, readback: 'Normal', readback_core: 0 }],
  }, { ISOLATE_AND_TRIM: '迁核与工作集修剪' })
  assert.match(md, /# SysPilot 智能调度实验报告/)
  assert.match(md, /释放 713\.3 MiB/)
  assert.match(md, /策略持续执行中/)
  assert.match(md, /\| 9001 \| CPU 0 → CPU 2 · 修剪工作集 \| 普通 \| CPU 0 \|/)
})
