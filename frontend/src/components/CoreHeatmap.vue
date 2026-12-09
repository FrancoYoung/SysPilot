<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  loads: { type: Array, required: true },
  boundCore: Number,
  connected: Boolean,
})

const expanded = ref(true)
const busiest = computed(() => props.loads.reduce((best, value, index) =>
  value != null && (best == null || value > props.loads[best]) ? index : best, null))
const busyCount = computed(() => props.loads.filter(value => value >= 85).length)
const format = value => value == null ? '—' : value + '%'
const level = value => value == null ? 'waiting' : value >= 85 ? 'high' : value >= 50 ? 'medium' : 'low'
</script>

<template>
  <section class="heatmap" aria-label="逻辑核心实时负载">
    <div class="heading">
      <h3>CPU 核心热力图</h3>
      <span>{{ loads.length }} 个逻辑核心</span>
      <span v-if="!connected">连接中断，显示最近采样</span>
      <span v-else-if="busiest == null">采样中…</span>
      <template v-else>
        <span>最忙 CPU {{ busiest }} · <b>{{ format(loads[busiest]) }}</b></span>
        <span>高负载 <b>{{ busyCount }}</b> 核</span>
      </template>
      <strong v-if="boundCore != null" class="binding">实验绑定 CPU {{ boundCore }} · {{ format(loads[boundCore]) }}</strong>
      <button type="button" :aria-expanded="expanded" aria-controls="core-grid" @click="expanded = !expanded">
        {{ expanded ? '收起' : '展开' }}
      </button>
    </div>
    <div v-show="expanded" id="core-grid">
      <ul>
        <li v-for="(value, index) in loads" :key="index" :class="[level(value), { bound: index === boundCore }]">
          <span>CPU {{ index }}</span>
          <b>{{ format(value) }}</b>
          <small v-if="index === boundCore" aria-label="实验绑定核心"></small>
        </li>
      </ul>
      <div class="legend">
        <span class="low">低于 50%</span>
        <span class="medium">50% 至不足 85%</span>
        <span class="high">高负载 ≥ 85%</span>
        <span>每格为该核心上所有任务的总占用，满载为 100%。</span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.heatmap { margin: 0 0 16px; color: #475569; font-size: 13px; font-variant-numeric: tabular-nums; }
.heading, .legend { display: flex; flex-wrap: wrap; gap: 6px 16px; align-items: center; }
.heading h3 { font-size: 15px; }
.heading button { margin-left: auto; min-height: 30px; padding: 4px 10px; color: #475569; background: white; border-color: #e2e8f0; }
.binding { color: #1d4ed8; }
ul { display: grid; grid-template-columns: repeat(auto-fit, minmax(64px, 1fr)); gap: 6px; margin: 10px 0; padding: 0; list-style: none; }
li { display: grid; position: relative; padding: 7px 2px; gap: 3px; text-align: center; border-radius: 8px; background: var(--bg); color: var(--ink); }
li span { font-size: 11px; }
li b { font-size: 14px; }
.low { --bg: #e0f5ef; --ink: #115e59; --dot: #14b8a6; }
.medium { --bg: #fef0c7; --ink: #854d0e; --dot: #e9a008; }
.high { --bg: #fee2e2; --ink: #991b1b; --dot: #ef4444; }
.waiting { --bg: #f1f5f9; --ink: #64748b; }
.bound { box-shadow: inset 0 0 0 2px #2563eb; }
small { position: absolute; top: 4px; right: 4px; width: 6px; height: 6px; border-radius: 50%; background: #1d4ed8; }
.legend { font-size: 12px; }
.legend span[class]::before { content: ''; display: inline-block; width: 9px; height: 9px; margin-right: 5px; border-radius: 3px; background: var(--dot); }
</style>
