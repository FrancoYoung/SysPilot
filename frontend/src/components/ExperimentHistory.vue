<script setup>
import { actionText, buildMarkdownReport, change, downloadMarkdown } from '../experiment'
import { ref, watch } from 'vue'

const props = defineProps({ revision: Number, decisions: Object, priorities: Object })
const rows = ref([])
const query = ref('')
const filter = ref('')
const offset = ref(0)
const more = ref(false)
const failed = ref(false)
const loading = ref(false)
const pageSize = 8
const statusLabels = { completed: '完成', skipped: '未调整', observed: '仅观察', cancelled: '已停止', failed: '异常' }
const stages = { idle: '无压力', pressure: '调整前', attempt_1: 'A · 降优', adjusted: '调整后', applied: '持续执行中', rollback: '同压力恢复后' }
const trend = (label, n) => n == null ? label + ' —' : change(label, -n)
const priority = value => props.priorities[value] ?? value
let version = 0

function outcome(row) {
  if (row.execution?.status === 'restore_failed') return '持续执行恢复异常'
  if (row.execution?.status === 'restored') return '曾持续执行 · 已恢复'
  if (row.execution?.status === 'active') return '策略持续执行中'
  if (row.status !== 'completed') return statusLabels[row.status] ?? row.status
  if (row.verdict) return row.verdict.keep ? '短时保留后恢复' : '自动回滚'
  return row.restored ? '试跑后恢复' : '恢复待核验'
}

function memoryFreed(row) {
  const explicit = row.memory_freed_mb ?? row.verdict?.memory_freed_mb
  if (explicit != null) return explicit
  const b = row.samples?.pressure?.background_memory_mb
  const a = row.samples?.adjusted?.background_memory_mb
  return b != null && a != null ? Math.round((b - a) * 10) / 10 : null
}

function exportReport(row) {
  const md = buildMarkdownReport(row, props.decisions)
  const shortId = (row.id || 'report').slice(0, 8)
  downloadMarkdown(`syspilot-report-${shortId}.md`, md)
}

async function load(start = 0) {
  const request = ++version
  loading.value = true
  failed.value = false
  try {
    const params = new URLSearchParams({ offset: start, limit: pageSize, id: filter.value })
    const response = await fetch('/api/history?' + params)
    if (!response.ok) throw new Error()
    const result = await response.json()
    if (request !== version) return
    rows.value = result.items
    more.value = result.more
    offset.value = start
  } catch {
    if (request === version) failed.value = true
  } finally {
    if (request === version) loading.value = false
  }
}

function search(id) {
  filter.value = query.value = id.trim()
  load()
}

defineExpose({ search })
watch(() => props.revision, () => load(), { immediate: true })
</script>

<template>
  <section id="experiment-history" class="panel archive" aria-labelledby="history-title">
    <div class="tools">
      <h2 id="history-title">实验历史</h2>
      <form @submit.prevent="search(query)">
        <input v-model="query" aria-label="按实验 ID 或关键字查询" placeholder="按 ID / 模式 / 策略搜索（如 迁核、自动、异常）" maxlength="64">
        <button type="submit">查询</button>
        <button class="secondary" type="button" @click="search('')">{{ filter ? '显示全部' : '刷新' }}</button>
      </form>
    </div>
    <p class="note">按结束时间倒序排列。同一实验中的多次手动试跑分别记录。点击一行查看采样、恢复读回与导出 Markdown 报告。</p>
    <p v-if="failed" role="alert" class="error">暂时无法读取本地历史，请检查 Spring 服务后刷新。</p>
    <p v-else-if="loading" role="status">正在读取实验历史…</p>
    <p v-else-if="!rows.length">{{ filter ? '未找到匹配的实验。' : '暂无记录。完成自动对照或手动试跑后，结果会保存在本机。' }}</p>
    <template v-else>
      <details v-for="row in rows" :key="row.record_id">
        <summary>
          <span>{{ new Date(row.finished).toLocaleString('zh-CN', { hour12: false }) }}</span>
          <strong>{{ row.mode === 'auto' ? '自动对照' : '手动实验' }} · {{ row.targets.length ? decisions[row.decision]?.replace('建议', '') ?? row.decision : '无调整' }}</strong>
          <span>{{ trend('P95 ', row.rates?.gain) }}</span>
          <span>
            {{ trend('吞吐', row.rates?.loss) }}
            <em v-if="memoryFreed(row) >= 10" class="mem-badge">内存 -{{ Math.round(memoryFreed(row)) }} MiB</em>
          </span>
          <b :class="{ caution: row.status === 'failed' || row.verdict?.keep === false || row.execution?.status === 'restore_failed' }">{{ outcome(row) }}</b>
        </summary>
        <div class="body">
          <div class="body-head">
            <p>实验 ID {{ row.id }} · CPU {{ row.core }} · 后台 {{ row.workers }} 进程 · {{ row.window }} 秒窗口</p>
            <button type="button" class="secondary mini-btn" @click="exportReport(row)">导出实验报告 (.md)</button>
          </div>
          <p v-if="row.intent">{{ row.intent.summary }}</p>
          <p v-if="row.execution?.started_at" class="exec-note">
            持续执行记录：{{ new Date(row.execution.started_at).toLocaleTimeString('zh-CN', { hour12: false }) }}
            ~ {{ row.execution.ended_at ? new Date(row.execution.ended_at).toLocaleTimeString('zh-CN', { hour12: false }) : '进行中' }}
            （{{ row.execution.status === 'restored' ? '已撤销并读回恢复' : row.execution.status }}）
          </p>
          <p v-if="row.diagnosis">{{ row.diagnosis.reason }}</p>
          <p>{{ row.message }} {{ row.verdict?.reason }}</p>
          <p v-for="target in row.targets" :key="target.pid">PID {{ target.pid }} · {{ actionText(target) || priority(target.priority) }} · 恢复读回 {{ priority(target.readback) ?? '—' }}<template v-if="target.readback_core != null"> · CPU {{ target.readback_core }}</template></p>
          <div class="table-scroll">
            <table>
              <thead><tr><th>阶段</th><th>前台样本</th><th>P95（ms）</th><th>后台任务/秒</th><th>后台 RSS (MiB)</th><th>定时超时/到期</th></tr></thead>
              <tbody>
                <template v-for="(label, key) in stages" :key="key">
                  <tr v-if="row.samples[key]">
                    <th>{{ key === 'adjusted' && row.samples.attempt_1 ? 'B · 迁核' : label }}</th><td>{{ row.samples[key].foreground_samples ?? '—' }}</td>
                    <td>{{ row.samples[key].foreground_p95_ms ?? '—' }}</td><td>{{ row.samples[key].background_tasks_per_second ?? '—' }}</td>
                    <td>{{ row.samples[key].background_memory_mb ?? '—' }}</td><td>{{ row.samples[key].periodic_misses ?? '—' }} / {{ row.samples[key].periodic_tasks ?? '—' }}</td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <p class="note">变化相对调整前计算。P95 越低越好，吞吐越高越好。</p>
        </div>
      </details>
      <div v-if="offset || more" class="pages">
        <button class="secondary" :disabled="!offset" @click="load(offset - pageSize)">上一页</button>
        第 {{ offset / pageSize + 1 }} 页
        <button class="secondary" :disabled="!more" @click="load(offset + pageSize)">下一页</button>
      </div>
    </template>
  </section>
</template>

<style scoped>
.tools, form, .pages, .body-head { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.tools, .body-head { justify-content: space-between; }
h2 { margin: 0; }
form, .body, .pages { font-size: 14px; }
input { min-width: 0; width: 280px; max-width: 100%; }
details { border-top: 1px solid #e2e8f0; }
summary { display: grid; grid-template-columns: 1.3fr 1.6fr 1fr 1.5fr 1.1fr; gap: 8px; align-items: center; padding: 14px 4px; font-size: 13px; color: #475569; cursor: pointer; }
summary:hover, details[open] { background: #f8fafc; }
summary span:first-child::before { content: '▸ '; }
details[open] summary span:first-child::before { content: '▾ '; }
strong { color: #1e293b; }
b { color: #0f766e; }
.caution { color: #92400e; }
.mem-badge { font-style: normal; margin-left: 6px; padding: 1px 6px; border-radius: 999px; background: #ede9fe; color: #5b21b6; font-size: 11.5px; font-weight: 600; }
.exec-note { color: #0f766e; font-weight: 600; }
.body { padding: 4px 14px 12px; overflow-wrap: anywhere; }
.pages { justify-content: center; margin-top: 12px; }
@media (max-width: 850px) {
  summary { grid-template-columns: 1fr 1fr; }
  summary strong { grid-column: 1 / -1; grid-row: 1; }
}
</style>
