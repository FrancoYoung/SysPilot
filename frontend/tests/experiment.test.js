import test from 'node:test'
import assert from 'node:assert/strict'
import { actionText, autoStages, autoStory, outcome, replayStory } from '../src/experiment.js'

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
