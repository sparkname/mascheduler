<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import * as echarts from 'echarts'
import { api } from '../api/client'
import type { BenchmarkCase, BenchmarkReport } from '../types'
import { useTaskStore } from '../stores/taskStore'

const emit = defineEmits<{
  (e: 'replay-task', taskId: string): void
}>()

const store = useTaskStore()

const ALL_POLICIES = [
  { key: 'B1', label: 'B1 轮询', desc: '固定顺序轮转，不看标签/信誉/负载' },
  { key: 'B2', label: 'B2 负载优先', desc: '只选占用率最低实例，不看能力标签' },
  { key: 'B3', label: 'B3 能力贪婪', desc: '只按 Cap 选最高，不看信誉 EWMA' },
  { key: 'Ours', label: 'Ours 多维加权', desc: 'Cap/Rep/LoadFree/Sem 四维加权' },
]

const selectedPolicies = ref<string[]>(['B1', 'B2', 'B3', 'Ours'])
const includeAblation = ref(false)
const ablationPolicies = ref<string[]>([])
const rangeMode = ref<'all' | 'easy' | 'medium' | 'hard' | 'custom'>('custom')
const customCaseIds = ref<string[]>(['S01', 'S02'])
const repeat = ref(3)
const concurrency = ref(2)
const maxRetries = ref(1)

const cases = ref<BenchmarkCase[]>([])
const batchId = ref<string | null>(null)
const report = ref<BenchmarkReport>({
  batch_id: null,
  status: 'empty',
  total_planned: 0,
  completed_count: 0,
  policy_stats: [],
  runs: [],
  batches: [],
})
const submitting = ref(false)
const autoFollowLatest = ref(false)
let pollTimer: number | null = null

const rootEl = ref<HTMLDivElement | null>(null)
const chartInstances: Array<echarts.ECharts | null> = [null, null, null, null]
let resizeObserver: ResizeObserver | null = null

const effectivePolicies = computed(() => {
  const list = [...selectedPolicies.value]
  if (includeAblation.value) list.push(...ablationPolicies.value)
  return Array.from(new Set(list))
})

const resolvedCaseIds = computed(() => {
  if (rangeMode.value === 'all') return cases.value.map((c) => c.id)
  if (rangeMode.value === 'easy') return cases.value.filter((c) => c.level === 'easy').map((c) => c.id)
  if (rangeMode.value === 'medium') return cases.value.filter((c) => c.level === 'medium').map((c) => c.id)
  if (rangeMode.value === 'hard') return cases.value.filter((c) => c.level === 'hard').map((c) => c.id)
  return customCaseIds.value
})

function policyDisplayName(p: string): string {
  const base = ALL_POLICIES.find((x) => x.key === p)
  if (base) return base.label
  const names: Record<string, string> = {
    A1: 'A1 Ours w/o Load',
    A2: 'A2 Ours w/o Rep',
    A3: 'A3 Ours w/o Cap',
    A4: 'A4 Ours w/o L2',
  }
  return names[p] || p
}

async function fetchReport(id?: string | null) {
  try {
    const res = await api.getBenchmarkRuns(id ?? batchId.value)
    report.value = res
    if (!batchId.value && res.batch_id) batchId.value = res.batch_id
    renderCharts()
  } catch {
    /* transient */
  }
}

async function submitRun() {
  const policies = effectivePolicies.value
  const cids = resolvedCaseIds.value
  if (policies.length === 0) {
    ElMessage.warning('请至少勾选一个策略')
    return
  }
  if (cids.length === 0) {
    ElMessage.warning('请至少勾选一个测试用例')
    return
  }
  submitting.value = true
  try {
    const res = await api.startBenchmark({
      policies,
      case_ids: cids,
      repeat: repeat.value,
      concurrency: concurrency.value,
      cache_enabled: false,
      auto_hitl: false,
      max_retries: maxRetries.value,
    })
    batchId.value = res.batch_id
    report.value = {
      ...report.value,
      batch_id: res.batch_id,
      status: 'running',
      total_planned: res.total_planned,
      completed_count: 0,
      runs: [],
      policy_stats: [],
    }
    ElMessage.success(
      `已提交批次 ${res.batch_id}：${policies.length} 策略 × ${cids.length} 用例 × ${repeat.value} 次 = ${res.total_planned} 次运行（auto_hitl=false，cache=false）`,
    )
    renderCharts()
  } catch (err: any) {
    if (err?.status === 409) {
      ElMessage.warning(`无法启动新批次：${err.message}。请等待当前批次结束。`)
    } else {
      ElMessage.error(`提交失败：${err?.message || err}`)
    }
  } finally {
    submitting.value = false
  }
}

async function runQuickDemo() {
  selectedPolicies.value = ['B1', 'B2', 'B3', 'Ours']
  includeAblation.value = false
  rangeMode.value = 'custom'
  customCaseIds.value = ['S01', 'S02']
  repeat.value = 1
  concurrency.value = 4
  maxRetries.value = 1
  await submitRun()
}

async function runAblationPreset() {
  selectedPolicies.value = []
  includeAblation.value = true
  ablationPolicies.value = ['A1', 'A2', 'A3', 'A4']
  rangeMode.value = 'custom'
  customCaseIds.value = ['S01']
  repeat.value = 1
  await submitRun()
}

function renderCharts() {
  const stats = report.value.policy_stats
  const labels = stats.map((s) => policyDisplayName(s.policy))
  const palette = labels.map((_, i) => ['#94a3b8', '#0ea5e9', '#f59e0b', '#2563eb', '#8b5cf6', '#ec4899', '#10b981', '#64748b'][i % 8])

  const configs: any[] = [
    {
      unit: '%',
      max: 105,
      data: stats.map((s) => s.success_rate),
      name: '成功率 %',
      color: '#16a34a',
    },
    {
      unit: 's',
      data: stats.map((s) => s.makespan_mean),
      name: 'Makespan(s)',
      color: '#2563eb',
    },
    {
      unit: '',
      data: stats.map((s) => s.tokens_mean),
      name: '平均 Token',
      color: '#f59e0b',
    },
    {
      unit: '',
      max: 1.05,
      data: stats.map((s) => s.jain_mean),
      name: 'Jain 公平指数',
      color: '#8b5cf6',
    },
  ]

  chartInstances.forEach((inst, idx) => {
    if (!inst) return
    const cfg = configs[idx]
    inst.setOption(
      {
        title: {
          text: cfg.name,
          left: 'center',
          top: 4,
          textStyle: { fontSize: 13, fontWeight: 700 },
        },
        tooltip: { trigger: 'axis' },
        grid: { left: cfg.unit === '' ? 46 : 44, right: 14, top: 34, bottom: 48 },
        xAxis: { type: 'category', data: labels, axisLabel: { fontSize: 10, rotate: 22 } },
        yAxis: {
          type: 'value',
          max: cfg.max,
          axisLabel: { fontSize: 10 },
        },
        series: [
          {
            type: 'bar',
            data: (cfg.data as number[]).map((v: number, i: number) => ({ value: v, itemStyle: { color: palette[i] || cfg.color } })),
            barMaxWidth: 42,
            label: { show: true, position: 'top', fontSize: 10, formatter: '{c}' },
          },
        ],
      },
      { notMerge: true },
    )
  })
}

onMounted(async () => {
  try {
    cases.value = await api.listBenchmarkCases()
  } catch {
    /* ignore */
  }
  const boxes = rootEl.value
    ? Array.from(rootEl.value.querySelectorAll<HTMLDivElement>('.chart-box'))
    : []
  boxes.forEach((el, i) => {
    if (i < 4) chartInstances[i] = echarts.init(el)
  })
  resizeObserver = new ResizeObserver(() => {
    chartInstances.forEach((c) => c?.resize())
  })
  boxes.forEach((el) => resizeObserver?.observe(el))
  // Load latest known batch summary so charts are not blank when opening console
  await fetchReport(null)
  renderCharts()

  pollTimer = window.setInterval(() => {
    // Always refresh selected batch (3s poll per §8.4); also refresh batch list
    if (batchId.value || autoFollowLatest.value) {
      void fetchReport(batchId.value)
    }
  }, 3000)
})

watch(
  () => report.value.policy_stats,
  () => renderCharts(),
  { deep: true },
)

onBeforeUnmount(() => {
  if (pollTimer) window.clearInterval(pollTimer)
  resizeObserver?.disconnect()
  chartInstances.forEach((c) => c?.dispose())
})

function exportCsv() {
  if (report.value.runs.length === 0) {
    ElMessage.warning('当前批次暂无已完成运行可导出')
    return
  }
  const header = [
    'batch_id',
    'policy',
    'case_id',
    'repeat_idx',
    'success',
    'case_score',
    'first_pass_rate',
    'makespan_sec',
    'total_tokens',
    'cost_yuan',
    'jain_index',
    'task_id',
  ]
  const lines = [header.join(',')]
  for (const r of report.value.runs) {
    lines.push(
      [
        r.batch_id,
        r.policy,
        r.case_id,
        r.repeat_idx,
        r.success ? 1 : 0,
        r.case_score,
        r.first_pass_rate,
        r.makespan_sec,
        r.total_tokens,
        r.cost_yuan,
        r.jain_index,
        r.task_id || '',
      ].join(','),
    )
  }
  const blob = new Blob(['\uFEFF' + lines.join('\n')], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${report.value.batch_id || 'benchmark'}_results.csv`
  a.click()
  URL.revokeObjectURL(url)
}

function replayRow(row: any) {
  if (row.task_id) {
    emit('replay-task', row.task_id)
  }
}

const batchStatusType = computed(() => {
  if (report.value.status === 'finished') return 'success'
  if (report.value.status === 'running') return 'primary'
  return 'info'
})
</script>

<template>
  <div ref="rootEl" class="strategy-console" data-testid="strategy-console">
    <!-- Control toolbar -->
    <div class="ctrl-card">
      <div class="ctrl-row">
        <div class="ctrl-group">
          <span class="grp-label">策略多选</span>
          <el-checkbox-group v-model="selectedPolicies">
            <el-checkbox v-for="p in ALL_POLICIES" :key="p.key" :value="p.key" :title="p.desc">
              {{ p.label }}
            </el-checkbox>
          </el-checkbox-group>
        </div>
        <div class="ctrl-group">
          <el-checkbox v-model="includeAblation">附加消融变体 A1–A4</el-checkbox>
          <el-checkbox-group v-if="includeAblation" v-model="ablationPolicies">
            <el-checkbox value="A1">A1 w/o Load</el-checkbox>
            <el-checkbox value="A2">A2 w/o Rep</el-checkbox>
            <el-checkbox value="A3">A3 w/o Cap</el-checkbox>
            <el-checkbox value="A4">A4 w/o L2</el-checkbox>
          </el-checkbox-group>
          <el-button size="small" plain @click="runAblationPreset" :loading="submitting">
            仅跑消融实验预设
          </el-button>
        </div>
      </div>

      <div class="ctrl-row" style="margin-top: 8px">
        <div class="ctrl-group">
          <span class="grp-label">用例范围</span>
          <el-select v-model="rangeMode" style="width: 150px" data-testid="case-range-select">
            <el-option label="全部 30 用例" value="all" />
            <el-option label="简单 10 (S01–S10)" value="easy" />
            <el-option label="中等 10 (M01–M10)" value="medium" />
            <el-option label="复杂 10 (C01–C10)" value="hard" />
            <el-option label="自定义勾选" value="custom" />
          </el-select>
          <el-select
            v-if="rangeMode === 'custom'"
            v-model="customCaseIds"
            multiple
            collapse-tags
            collapse-tags-tooltip
            placeholder="选择用例编号"
            style="width: 340px"
            data-testid="case-custom-select"
          >
            <el-option
              v-for="c in cases"
              :key="c.id"
              :value="c.id"
              :label="`${c.id} ${c.title}（${c.level_label}）`"
            />
          </el-select>
          <span style="font-size: 12px; color: var(--dash-muted)">
            当前 {{ resolvedCaseIds.length }} 个用例，全部使用冻结 DAG（隔离 Planner 拆解随机性）
          </span>
        </div>
      </div>

      <div class="ctrl-row" style="margin-top: 10px">
        <div class="ctrl-group">
          <span class="grp-label">重复次数</span>
          <el-input-number v-model="repeat" :min="1" :max="10" size="default" data-testid="bench-repeat" />
        </div>
        <div class="ctrl-group">
          <span class="grp-label">并发批数</span>
          <el-input-number v-model="concurrency" :min="1" :max="8" size="default" />
        </div>
        <div class="ctrl-group">
          <span class="grp-label">单节点重试上限</span>
          <el-input-number v-model="maxRetries" :min="0" :max="5" size="default" />
        </div>
        <div class="ctrl-group">
          <el-tag type="warning" size="small">auto_hitl = false</el-tag>
          <el-tag type="warning" size="small">cache_enabled = false</el-tag>
        </div>
        <div style="margin-left: auto; display: flex; gap: 8px; flex-wrap: wrap">
          <el-button size="small" @click="fetchReport(batchId)" plain>刷新汇总</el-button>
          <el-button size="small" @click="exportCsv" plain>导出 CSV</el-button>
          <el-button type="primary" plain :loading="submitting" @click="runQuickDemo" data-testid="bench-quick-demo-btn">
            快速演示（4策略 × S01/S02 × 1次）
          </el-button>
          <el-button type="danger" size="large" :loading="submitting" @click="submitRun" data-testid="bench-submit-btn">
            一键跑批
          </el-button>
        </div>
      </div>
    </div>

    <!-- Batch progress -->
    <div class="batch-bar" v-if="report.batch_id || report.status !== 'empty'">
      <div style="display: flex; align-items: center; gap: 12px; flex-wrap: wrap">
        <el-tag :type="batchStatusType" effect="dark">
          {{ report.status === 'running' ? '批次执行中（每3秒刷新）' : report.status }}
        </el-tag>
        <span style="font-weight: 700">批次：{{ report.batch_id || '—' }}</span>
        <span>已完成 {{ report.completed_count }} / {{ report.total_planned || '?' }}</span>
        <el-progress
          v-if="report.total_planned"
          :percentage="Math.min(100, Math.round((report.completed_count / report.total_planned) * 100))"
          style="width: 220px"
          :stroke-width="10"
        />
      </div>
      <div v-if="report.batches && report.batches.length" style="display: flex; align-items: center; gap: 8px">
        <span style="font-size: 12px; color: var(--dash-muted)">切换历史批次：</span>
        <el-select
          size="small"
          style="width: 210px"
          :model-value="batchId"
          placeholder="选择历史批次"
          @change="(val: string) => { batchId = val; void fetchReport(val) }"
        >
          <el-option
            v-for="b in report.batches"
            :key="b.batch_id"
            :value="b.batch_id"
            :label="`${b.batch_id} (${b.status})`"
          />
        </el-select>
      </div>
    </div>

    <!-- Four side-by-side ECharts -->
    <div class="four-charts" data-testid="benchmark-four-charts">
      <div v-for="idx in 4" :key="idx" class="chart-box" :data-chart-index="idx - 1"></div>
    </div>

    <!-- Summary table -->
    <el-table :data="report.policy_stats" size="small" border stripe style="margin-bottom: 10px" data-testid="policy-summary-table">
      <el-table-column label="策略 / 变体" min-width="140">
        <template #default="scope">
          <span style="font-weight: 700">{{ policyDisplayName(scope.row.policy) }}</span>
        </template>
      </el-table-column>
      <el-table-column prop="runs" label="完成次数" width="90" align="center" />
      <el-table-column label="成功率（均值）" width="140" align="center">
        <template #default="scope">
          <span style="color: #16a34a; font-weight: 700">{{ scope.row.success_rate }}%</span>
          <span style="font-size: 11px; color: #94a3b8"> ±{{ scope.row.success_rate_std }}</span>
        </template>
      </el-table-column>
      <el-table-column label="Makespan 均值(s)" width="140" align="center">
        <template #default="scope">{{ scope.row.makespan_mean }}s</template>
      </el-table-column>
      <el-table-column label="平均 Token" width="130" align="center">
        <template #default="scope">{{ scope.row.tokens_mean }}</template>
      </el-table-column>
      <el-table-column label="Jain 公平指数" width="130" align="center">
        <template #default="scope">{{ scope.row.jain_mean }}</template>
      </el-table-column>
      <el-table-column label="运行时综合分" min-width="120" align="center">
        <template #default="scope">
          {{ scope.row.case_score_mean }}
          <el-tooltip content="第 4 步展示运行时节点通过率/评分综合分；第 5 步实验终考将替换为密封 test_case.py CaseScore">
            <span style="color: #94a3b8; cursor: help"> ⓘ</span>
          </el-tooltip>
        </template>
      </el-table-column>
      <el-table-column label="累计成本" min-width="100" align="center">
        <template #default="scope">¥{{ scope.row.cost_sum.toFixed(3) }}</template>
      </el-table-column>
    </el-table>

    <!-- Individual run rows -->
    <div class="run-table-title">每次运行明细（点击任意行可在上方画布回放该次执行的完整 DAG 轨迹）</div>
    <el-table
      :data="report.runs"
      size="small"
      max-height="240"
      stripe
      @row-click="replayRow"
      style="cursor: pointer"
      data-testid="benchmark-runs-table"
    >
      <el-table-column prop="policy" label="策略" width="90">
        <template #default="scope">{{ policyDisplayName(scope.row.policy) }}</template>
      </el-table-column>
      <el-table-column prop="case_id" label="用例" width="70" />
      <el-table-column prop="repeat_idx" label="轮次" width="60" align="center" />
      <el-table-column label="是否成功" width="90" align="center">
        <template #default="scope">
          <el-tag size="small" :type="scope.row.success ? 'success' : 'danger'">
            {{ scope.row.success ? '成功' : '未全通过' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column prop="case_score" label="综合分" width="80" align="center" />
      <el-table-column label="首过率" width="80" align="center">
        <template #default="scope">{{ Math.round(scope.row.first_pass_rate * 100) }}%</template>
      </el-table-column>
      <el-table-column label="Makespan(s)" width="100" align="center">
        <template #default="scope">{{ scope.row.makespan_sec.toFixed(1) }}</template>
      </el-table-column>
      <el-table-column prop="total_tokens" label="Token" width="100" align="center" />
      <el-table-column label="Jain" width="80" align="center">
        <template #default="scope">{{ scope.row.jain_index.toFixed(3) }}</template>
      </el-table-column>
      <el-table-column label="成本(¥)" width="90" align="center">
        <template #default="scope">{{ scope.row.cost_yuan.toFixed(4) }}</template>
      </el-table-column>
      <el-table-column label="回放任务 ID" min-width="140">
        <template #default="scope">
          <el-link type="primary" @click.stop="replayRow(scope.row)">{{ scope.row.task_id }}</el-link>
        </template>
      </el-table-column>
    </el-table>
  </div>
</template>

<style scoped>
.strategy-console {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.ctrl-card {
  background: var(--dash-bg);
  border: 1px solid var(--dash-border);
  border-radius: 8px;
  padding: 10px 12px;
}
.ctrl-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}
.ctrl-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.grp-label {
  font-size: 13px;
  font-weight: 700;
  margin-right: 4px;
}
.batch-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 13px;
}
.four-charts {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 10px;
}
.chart-box {
  height: 205px;
  background: var(--dash-card);
  border: 1px solid var(--dash-border);
  border-radius: 8px;
}
.run-table-title {
  font-size: 13px;
  font-weight: 700;
}
</style>
