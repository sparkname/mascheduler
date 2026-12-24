<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts'
import { useTaskStore } from '../stores/taskStore'

const store = useTaskStore()

const barChartEl = ref<HTMLDivElement | null>(null)
const lineChartEl = ref<HTMLDivElement | null>(null)
const feedEl = ref<HTMLDivElement | null>(null)

let barChart: echarts.ECharts | null = null
let lineChart: echarts.ECharts | null = null
let resizeObserver: ResizeObserver | null = null

const recentLogs = computed(() => store.eventLogs.slice(0, 20))

const ROLE_COLORS: Record<string, string> = {
  PlannerAgent: '#8b5cf6',
  DesignerAgent: '#0284c7',
  CoderAgent: '#2563eb',
  TesterAgent: '#059669',
  DocReviewerAgent: '#db2777',
}

function renderBar() {
  if (!barChart) return
  const list = store.agents
  const labels = list.map((a) => a.agent_id.replace('Agent', ''))
  const succ = list.map((a) => Number(a.success_cnt || 0))
  const fail = list.map((a) => Number(a.fail_cnt || 0))
  barChart.setOption(
    {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { data: ['成功完成', '失败终止'], top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 34, right: 12, top: 28, bottom: 40 },
      xAxis: { type: 'category', data: labels, axisLabel: { fontSize: 10, rotate: 28 } },
      yAxis: { type: 'value', minInterval: 1 },
      series: [
        { name: '成功完成', type: 'bar', stack: 'done', data: succ, itemStyle: { color: '#16a34a' }, barMaxWidth: 24 },
        { name: '失败终止', type: 'bar', stack: 'done', data: fail, itemStyle: { color: '#ef4444' }, barMaxWidth: 24 },
      ],
    },
    { notMerge: true },
  )
}

function renderLine() {
  if (!lineChart) return
  const palette = ['#2563eb', '#0ea5e9', '#8b5cf6', '#059669', '#f59e0b', '#ec4899']
  const history = store.repHistory
  const ids = store.agents.map((a) => a.agent_id)
  const series = ids.map((aid, idx) => ({
    name: aid.replace('Agent', ''),
    type: 'line' as const,
    showSymbol: false,
    smooth: true,
    data: history.map((pt) => pt.values[aid] ?? null),
    itemStyle: { color: palette[idx % palette.length] },
    lineStyle: { width: 2, color: palette[idx % palette.length] },
  }))
  lineChart.setOption(
    {
      tooltip: { trigger: 'axis' },
      legend: { type: 'scroll', top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 10 } },
      grid: { left: 36, right: 14, top: 28, bottom: 24 },
      xAxis: { type: 'category', data: history.map((h) => h.ts), boundaryGap: false, axisLabel: { fontSize: 10 } },
      yAxis: { type: 'value', min: 0, max: 1, axisLabel: { fontSize: 10 } },
      series,
    },
    { notMerge: true },
  )
}

onMounted(() => {
  if (barChartEl.value) barChart = echarts.init(barChartEl.value)
  if (lineChartEl.value) lineChart = echarts.init(lineChartEl.value)
  renderBar()
  renderLine()
  resizeObserver = new ResizeObserver(() => {
    barChart?.resize()
    lineChart?.resize()
  })
  if (barChartEl.value) resizeObserver.observe(barChartEl.value)
  if (lineChartEl.value) resizeObserver.observe(lineChartEl.value)
})

watch(
  () => [store.agents, store.repHistory],
  () => {
    renderBar()
    renderLine()
  },
  { deep: true },
)

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  barChart?.dispose()
  lineChart?.dispose()
})
</script>

<template>
  <div class="agent-panel">
    <!-- Instance cards with slots & reputation -->
    <div class="panel-section">
      <div class="sec-title">
        <span>Agent 实例负载与信誉</span>
        <el-tag size="small" type="info">SSE 500ms 推送 + 10s 轮询校准</el-tag>
      </div>
      <div class="inst-list" data-testid="agent-instance-list">
        <div
          v-for="a in store.agents"
          :key="a.agent_id"
          class="inst-card"
          :data-agent-id="a.agent_id"
        >
          <div class="inst-top">
            <span class="inst-name">
              <span class="dot" :style="{ background: ROLE_COLORS[a.role] || '#64748b' }"></span>
              {{ a.agent_id }}
            </span>
            <span class="inst-rep" :class="{ low: a.reputation < 0.6 }">
              信誉 {{ Number(a.reputation).toFixed(2) }}
            </span>
          </div>
          <div class="inst-slots">
            <span style="font-size: 12px; color: var(--dash-muted)">槽位</span>
            <el-progress
              :percentage="a.max_slots ? Math.round((a.used_slots / a.max_slots) * 100) : 0"
              :stroke-width="10"
              :color="a.used_slots >= a.max_slots ? '#dc2626' : '#2563eb'"
              style="flex: 1"
            />
            <span class="slot-num">{{ a.used_slots }}/{{ a.max_slots }}</span>
          </div>
          <div class="inst-foot">
            <span v-if="a.current_node_id" class="running-now">
              正在执行: {{ a.current_node_id }}
            </span>
            <span v-else style="color: var(--dash-muted)">空闲待命</span>
            <span style="color: var(--dash-muted); font-size: 11px">
              成功率 {{ Math.round(Number(a.success_rate || 0) * 100) }}%
            </span>
          </div>
        </div>
      </div>
    </div>

    <!-- ECharts stacked bar -->
    <div class="panel-section">
      <div class="sec-title">各实例任务完成量堆叠柱状图</div>
      <div ref="barChartEl" style="width: 100%; height: 185px" data-testid="chart-completion-bar"></div>
    </div>

    <!-- ECharts reputation line -->
    <div class="panel-section">
      <div class="sec-title">实例信誉分随时间变化折线图</div>
      <div ref="lineChartEl" style="width: 100%; height: 180px" data-testid="chart-reputation-line"></div>
    </div>

    <!-- Real-time event stream -->
    <div class="panel-section" style="flex: 1; min-height: 180px">
      <div class="sec-title">
        <span>实时事件流（最近 20 条）</span>
        <el-badge v-if="store.hitlQueue.length > 0" :value="store.hitlQueue.length" type="warning">
          <span style="font-size: 12px; color: #d97706">挂起队列</span>
        </el-badge>
      </div>
      <div ref="feedEl" class="event-feed" data-testid="event-feed">
        <div v-if="recentLogs.length === 0" style="color: var(--dash-muted); font-size: 12px; padding: 8px">
          启动或选择一个任务后，实时事件将在此滚动显示…
        </div>
        <div v-for="log in recentLogs" :key="log.id" class="ev-item">
          <span class="ev-time">{{ log.time }}</span>
          <span class="ev-msg" :style="{ color: log.color }">{{ log.message }}</span>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.agent-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  height: 100%;
  overflow-y: auto;
  padding-right: 2px;
}
.panel-section {
  background: var(--dash-card);
  border: 1px solid var(--dash-border);
  border-radius: 10px;
  padding: 10px 12px;
}
.sec-title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 700;
  margin-bottom: 8px;
}
.inst-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.inst-card {
  border: 1px solid var(--dash-border);
  border-radius: 8px;
  padding: 7px 10px;
  background: var(--dash-bg);
}
.inst-top {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
}
.inst-name {
  font-weight: 700;
  font-size: 13px;
  display: flex;
  align-items: center;
  gap: 6px;
}
.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  display: inline-block;
}
.inst-rep {
  font-weight: 700;
  color: #16a34a;
  font-size: 13px;
}
.inst-rep.low {
  color: #dc2626;
}
.inst-slots {
  display: flex;
  align-items: center;
  gap: 8px;
}
.slot-num {
  font-size: 12px;
  font-weight: 700;
  min-width: 28px;
  text-align: right;
}
.inst-foot {
  margin-top: 3px;
  font-size: 11px;
  display: flex;
  justify-content: space-between;
}
.running-now {
  color: #2563eb;
  font-weight: 600;
}
.event-feed {
  max-height: 230px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.ev-item {
  font-size: 12px;
  line-height: 1.45;
  display: flex;
  gap: 8px;
  align-items: flex-start;
}
.ev-time {
  color: var(--dash-muted);
  font-family: Consolas, monospace;
  font-size: 11px;
  flex-shrink: 0;
}
.ev-msg {
  font-weight: 500;
  word-break: break-word;
}
</style>
