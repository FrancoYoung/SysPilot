<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  loads: { type: Array, required: true },
  boundCore: Number,
  isolatedCores: { type: Array, default: () => [] },
  connected: Boolean,
})

const expanded = ref(true)
const busiest = computed(() => props.loads.reduce((best, value, index) =>
  value != null && (best == null || value > props.loads[best]) ? index : best, null))
const busyCount = computed(() => props.loads.filter(value => value >= 85).length)
const isolatedSet = computed(() => new Set(props.isolatedCores ?? []))
const format = value => value == null ? '—' : value + '%'
const level = value => value == null ? 'waiting' : value >= 85 ? 'high' : value >= 50 ? 'medium' : 'low'
</script>

<template>
  <section class="heatmap" aria-label="逻辑核心实时负载">
    <div class="heading">
      <h3>CPU 核心热力图</h3>
      <span>{{ loads.length }} 核</span>
      <span v-if="!connected">连接中断</span>
      <span v-else-if="busiest == null">采样中…</span>
      <template v-else>
        <span>最忙 CPU {{ busiest }} · <b>{{ format(loads[busiest]) }}</b></span>
        <span>高负载 <b>{{ busyCount }}</b> 核</span>
      </template>
      <strong v-if="boundCore != null" class="binding">前台核 CPU {{ boundCore }} · {{ format(loads[boundCore]) }}</strong>
      <strong v-if="isolatedCores?.length" class="isolated-binding">
        后台隔离核 CPU {{ isolatedCores.join(', ') }}
      </strong>
      <button type="button" :aria-expanded="expanded" aria-controls="core-grid" @click="expanded = !expanded">
        {{ expanded ? '收起' : '展开' }}
      </button>
    </div>
    <div v-show="expanded" id="core-grid">
      <ul>
        <li
          v-for="(value, index) in loads"
          :key="index"
          :class="[level(value), { bound: index === boundCore, isolated: isolatedSet.has(index) }]"
        >
          <span>CPU {{ index }}</span>
          <b>{{ format(value) }}</b>
          <small v-if="index === boundCore" class="dot-bound" title="前台实验绑定核心"></small>
          <small v-else-if="isolatedSet.has(index)" class="dot-isolated" title="Agent 后台迁移隔离核心"></small>
        </li>
      </ul>
      <div class="legend">
        <span class="low">&lt; 50%</span>
        <span class="medium">50%–85%</span>
        <span class="high">≥ 85%</span>
        <span v-if="boundCore != null" class="tag-bound">蓝框：前台核心</span>
        <span v-if="isolatedCores?.length" class="tag-isolated">紫框：后台隔离核</span>
      </div>
    </div>
  </section>
</template>

<style scoped>
.heatmap { margin: 0 0 14px; color: #475569; font-size: 12.5px; font-variant-numeric: tabular-nums; }
.heading, .legend { display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; }
.heading h3 { font-size: 14px; margin: 0; color: #0f172a; }
.heading button { margin-left: auto; min-height: 26px; padding: 2px 10px; font-size: 12px; color: #475569; background: white; border: 1px solid #e2e8f0; border-radius: 999px; }
.binding { color: #1d4ed8; font-size: 12px; background: #eff6ff; padding: 2px 8px; border-radius: 999px; }
.isolated-binding { color: #7c3aed; font-size: 12px; background: #f5f3ff; padding: 2px 8px; border-radius: 999px; }
ul { display: grid; grid-template-columns: repeat(auto-fill, minmax(56px, 1fr)); gap: 5px; margin: 8px 0; padding: 0; list-style: none; }
li { display: grid; position: relative; padding: 5px 2px; gap: 2px; text-align: center; border-radius: 7px; background: var(--bg); color: var(--ink); transition: box-shadow 0.25s ease, background 0.25s ease; }
li span { font-size: 10.5px; opacity: 0.85; }
li b { font-size: 12.5px; }
.low { --bg: #e0f5ef; --ink: #115e59; --dot: #14b8a6; }
.medium { --bg: #fef0c7; --ink: #854d0e; --dot: #e9a008; }
.high { --bg: #fee2e2; --ink: #991b1b; --dot: #ef4444; }
.waiting { --bg: #f1f5f9; --ink: #64748b; }
.bound { box-shadow: inset 0 0 0 2px #2563eb; }
.isolated { box-shadow: inset 0 0 0 2px #7c3aed; }
small { position: absolute; top: 3px; right: 3px; width: 6px; height: 6px; border-radius: 50%; }
.dot-bound { background: #1d4ed8; }
.dot-isolated { background: #7c3aed; }
.legend { font-size: 11.5px; color: #64748b; }
.legend span[class]::before { content: ''; display: inline-block; width: 8px; height: 8px; margin-right: 4px; border-radius: 2px; background: var(--dot); }
.tag-bound { --dot: #2563eb; color: #1d4ed8; font-weight: 600; }
.tag-isolated { --dot: #7c3aed; color: #7c3aed; font-weight: 600; }
</style>
