<script setup>
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent } from 'echarts/components'
import { init, use } from 'echarts/core'
import { CanvasRenderer } from 'echarts/renderers'
import { computed, onMounted, onUnmounted, ref } from 'vue'

use([LineChart, GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, CanvasRenderer])

const experiment = ref(null)
const proposal = ref(null)
const goal = ref('foreground')
const busy = ref(false)
const error = ref('')
const connected = ref(false)
const timeline = ref(null)
const targets = computed(() => new Map(proposal.value?.targets.map(row => [row.pid, row]) ?? []))
const history = []
let chart
let timer
let observer
let polling = false
let revision = 0

const decisions = {
  DOWNGRADE_BACKGROUND: '建议降低后台优先级',
  RESTORE_BACKGROUND: '建议恢复后台优先级',
  NO_OP: '保持现状',
  INSUFFICIENT_DATA: '采样不足',
}

async function request(path, body) {
  const response = await fetch(`/api/experiment${path}`, body === undefined ? undefined : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (response.status === 204) return null
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : `请求失败（${response.status}）`)
  return data
}

function update(snapshot) {
  if (snapshot?.id !== experiment.value?.id) {
    history.length = 0
    proposal.value = null
  }
  if (snapshot && !history.some(point => point.observed_at === snapshot.observed_at)) {
    history.push({ ...snapshot, pressureStarted: experiment.value?.phase === 'idle' && snapshot.phase === 'pressure' })
    if (history.length > 120) history.shift()
  }
  experiment.value = snapshot
  chart?.setOption({
    series: [
      {
        data: history.map(point => [point.observed_at, point.foreground_p95_ms]),
        markLine: {
          symbol: 'none', label: { formatter: '开始施压' },
          data: history.filter(point => point.pressureStarted).map(point => ({ xAxis: point.observed_at })),
        },
      },
      { data: history.map(point => [point.observed_at, point.background_tasks_per_second]) },
    ],
  })
}

async function poll() {
  if (busy.value || polling) return
  polling = true
  const currentRevision = revision
  try {
    const result = await request('')
    if (currentRevision !== revision) return
    update(result)
    connected.value = true
  } catch {
    if (currentRevision === revision) connected.value = false
  } finally {
    polling = false
  }
}

async function action(name, body = {}) {
  revision += 1
  busy.value = true
  error.value = ''
  proposal.value = null
  try {
    const result = await request(`/${name}`, body)
    if (name === 'preview') proposal.value = result
    else update(result)
    connected.value = true
  } catch (cause) {
    error.value = cause.message
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  chart = init(timeline.value)
  chart.setOption({
    color: ['#087d69', '#435bd0'],
    tooltip: { trigger: 'axis' },
    legend: { bottom: 4 },
    grid: { top: 40, bottom: 65, left: 60, right: 70 },
    xAxis: { type: 'time' },
    yAxis: [{ type: 'value', name: '毫秒' }, { type: 'value', name: '任务/秒' }],
    series: [
      { name: '前台 P95 延迟', type: 'line', yAxisIndex: 0, showSymbol: false },
      { name: '后台吞吐量', type: 'line', yAxisIndex: 1, showSymbol: false },
    ],
  })
  observer = new ResizeObserver(() => chart.resize())
  observer.observe(timeline.value)
  poll()
  timer = setInterval(poll, 1000)
})

onUnmounted(() => {
  clearInterval(timer)
  observer?.disconnect()
  chart?.dispose()
})
</script>

<template>
  <main>
    <header>
      <div>
        <h1>SysPilot 实验看板</h1>
        <p>观察同一逻辑核心上的前台延迟与后台吞吐量。</p>
      </div>
      <span class="status" :class="{ online: connected }">{{ connected ? '实验服务已连接' : '实验服务未连接' }}</span>
    </header>

    <section class="controls" aria-label="实验控制">
      <button v-if="!experiment" :disabled="busy || !connected" @click="action('start')">启动实验</button>
      <template v-else>
        <button :disabled="busy || experiment.phase !== 'idle' || experiment.foreground_p95_ms == null"
          @click="action('baseline')">记录无压力基线</button>
        <button :disabled="busy || experiment.phase !== 'idle' || experiment.baseline_p95_ms == null"
          @click="action('pressure', { workers: 3 })">启动后台压力</button>
        <label>目标
          <select v-model="goal" :disabled="busy" @change="proposal = null">
            <option value="foreground">前台优先</option>
            <option value="background">后台优先</option>
          </select>
        </label>
        <button :disabled="busy" @click="action('preview', { goal })">预览建议</button>
        <button class="secondary" :disabled="busy" @click="action('stop')">结束实验</button>
      </template>
      <p v-if="error" role="alert" class="error">{{ error }}</p>
    </section>

    <section class="panel" aria-labelledby="metrics-title">
      <h2 id="metrics-title">实验指标</h2>
      <div v-if="experiment" class="metrics">
        <div><span>当前阶段</span><strong>{{ experiment.phase === 'idle' ? '无压力' : '后台施压' }}</strong></div>
        <div><span>前台 P95</span><strong>{{ experiment.foreground_p95_ms ?? '暂无样本' }}<small v-if="experiment.foreground_p95_ms != null"> ms</small></strong></div>
        <div><span>后台吞吐量</span><strong>{{ experiment.background_tasks_per_second ?? '采样中' }}<small v-if="experiment.background_tasks_per_second != null"> 任务/秒</small></strong></div>
        <div><span>无压力 P95 基线</span><strong>{{ experiment.baseline_p95_ms ?? '尚未记录' }}<small v-if="experiment.baseline_p95_ms != null"> ms</small></strong></div>
      </div>
      <div ref="timeline" class="timeline" aria-label="前台 P95 延迟与后台吞吐量时间线"></div>
    </section>

    <section v-if="experiment" class="panel" aria-labelledby="process-title">
      <h2 id="process-title">实验进程</h2>
      <p v-if="proposal" role="status">
        <strong>影子预览 · {{ decisions[proposal.decision] }}</strong> {{ proposal.reason }}
        {{ proposal.engine === 'langgraph' ? '（LangGraph）' : '（规则诊断）' }}
      </p>
      <div class="table-scroll">
        <table>
          <thead><tr><th>角色</th><th>名称</th><th>PID</th><th>创建时间</th><th>逻辑核心</th><th>CPU</th><th>原始优先级</th><th>读回优先级</th><th>建议</th><th>状态</th></tr></thead>
          <tbody>
            <tr v-for="row in experiment.processes" :key="`${row.pid}-${row.created_at}`"
              :class="{ target: row.running && targets.get(row.pid)?.created_at === row.created_at }">
              <td>{{ row.role === 'foreground' ? '前台' : '后台工作进程' }}</td><td>{{ row.name }}</td><td>{{ row.pid }}</td>
              <td>{{ new Date(row.created_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 3 }) }}</td><td>{{ row.core }}</td>
              <td>{{ row.cpu_percent == null ? '—' : `${row.cpu_percent.toFixed(1)}%` }}</td>
              <td>{{ row.original_priority }}</td><td>{{ row.priority ?? '—' }}</td>
              <td>{{ row.running && targets.get(row.pid)?.created_at === row.created_at ? targets.get(row.pid).suggested_priority : '—' }}</td>
              <td>{{ row.running ? '运行中' : '已退出' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p class="note">进程 CPU 占用按单核满载 100% 显示。</p>
    </section>
  </main>
</template>

<style>
:root { font-family: system-ui, 'Microsoft YaHei', sans-serif; color: #192433; background: #f1f5f5; }
body { margin: 0; }
main { width: min(1120px, calc(100% - 40px)); margin: 44px auto; }
header { display: flex; justify-content: space-between; align-items: start; flex-wrap: wrap; gap: 12px; }
h1 { margin: 0; font-size: clamp(1.65rem, 4vw, 2.35rem); }
h2 { margin: 0 0 14px; font-size: 1.15rem; }
p { color: #4b596b; margin: 8px 0; }
.status { border-radius: 18px; padding: 7px 12px; background: #eceff2; color: #4b596b; }
.status.online { background: #d9f4eb; color: #075f51; }
.controls { margin: 24px 0 16px; display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
button, select { font: inherit; padding: 9px 12px; border: 1px solid #cbd5df; border-radius: 7px; }
button { background: #087565; color: white; border-color: #087565; cursor: pointer; }
button.secondary, select { background: #fff; color: #253244; border-color: #cbd5df; }
button:disabled { opacity: .48; cursor: default; }
.error { width: 100%; color: #a91b38; }
.panel { margin-bottom: 16px; padding: 20px; border: 1px solid #dce5e7; border-radius: 12px; background: white; }
.metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); gap: 10px; }
.metrics div { display: grid; gap: 6px; padding: 13px; border-radius: 8px; background: #f3f7f7; }
.metrics span, .note { font-size: .87rem; color: #4b596b; }
.metrics strong { font-size: 1.15rem; }
small { font-size: .75em; }
.timeline { height: 315px; margin-top: 12px; }
.table-scroll { overflow: auto; }
table { width: 100%; border-collapse: collapse; white-space: nowrap; }
th, td { text-align: left; padding: 9px; border-bottom: 1px solid #e5ebec; }
th { color: #435266; font-size: .85rem; }
.target { background: #e5f7ee; }
</style>
