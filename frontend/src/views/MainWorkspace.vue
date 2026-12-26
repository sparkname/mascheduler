<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { Sunny, Moon, BellFilled, Refresh } from '@element-plus/icons-vue'
import { VueFlow, useVueFlow } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import type { NodeMouseEvent } from '@vue-flow/core'
import { api } from '../api/client'
import type { TaskListItem } from '../types'
import { useTaskStore } from '../stores/taskStore'
import AgentNode from '../components/AgentNode.vue'
import HITLModal from '../components/HITLModal.vue'
import AgentPanel from '../components/AgentPanel.vue'
import StrategyComparePanel from '../components/StrategyComparePanel.vue'

const props = withDefaults(defineProps<{ initialTab?: string }>(), {
  initialTab: 'benchmark',
})

const store = useTaskStore()
const route = useRoute()
const router = useRouter()
const { fitView } = useVueFlow()

const isDark = ref(localStorage.getItem('mas_theme') === 'dark')
if (isDark.value) document.documentElement.classList.add('dark')

const requirementText = ref('')
const policy = ref('Ours')
const dagMode = ref<'planner' | 'preset_hitl'>('planner')
const launching = ref(false)
const demoLaunching = ref(false)
const activeTab = ref<string>(props.initialTab || 'benchmark')
const historyTasks = ref<TaskListItem[]>([])
const selectedHistoryTask = ref<string>('')
const faultTargetNode = ref('B')
let metricsTicker: number | null = null
const tickNow = ref(Date.now())

function applyTheme() {
  document.documentElement.classList.toggle('dark', isDark.value)
  localStorage.setItem('mas_theme', isDark.value ? 'dark' : 'light')
}

function toggleTheme() {
  isDark.value = !isDark.value
  applyTheme()
}

async function refreshHistory() {
  try {
    historyTasks.value = await api.listTasks(false)
  } catch {
    /* ignore */
  }
}

function syncUrlTask(id: string) {
  const query = { ...route.query, task: id }
  router.replace({ path: route.path, query }).catch(() => {})
}

async function launchTask() {
  if (launching.value) return
  if (dagMode.value === 'planner' && !requirementText.value.trim()) {
    ElMessage.warning('请输入研发需求描述，或切换使用内置 7 节点预设')
    return
  }
  launching.value = true
  try {
    const reqText =
      dagMode.value === 'preset_hitl'
        ? requirementText.value.trim() || '实现字符串清洗模块（含沙箱单测与文档审查 HITL 演示）'
        : requirementText.value.trim()
    const res = await api.createTask({
      requirement: reqText,
      policy: policy.value,
      auto_start: true,
      preset_dag_id: dagMode.value === 'preset_hitl' ? 'hitl_7node' : null,
    })
    selectedHistoryTask.value = res.task_id
    syncUrlTask(res.task_id)
    await store.openTask(res.task_id)
    await refreshHistory()
    void nextTick(() => setTimeout(() => fitView({ padding: 0.16, duration: 300 }), 500))
    ElMessage.success(`任务 ${res.task_id} 已创建并启动调度`)
  } catch (err: any) {
    ElMessage.error(`创建任务失败：${err?.message || err}`)
  } finally {
    launching.value = false
  }
}

// One-click browser demo: preset 7-node DAG + inject B fault BEFORE starting the job (zero race)
async function launchHitlDemo() {
  if (demoLaunching.value) return
  demoLaunching.value = true
  try {
    const res = await api.createTask({
      requirement: '实现字符串清洗模块 clean_text（HITL 故障注入与断点续传演示）',
      policy: 'Ours',
      auto_start: false,
      preset_dag_id: 'hitl_7node',
    })
    await api.injectFault(res.task_id, 'B', 'always_fail_tests')
    await api.startTask(res.task_id)
    selectedHistoryTask.value = res.task_id
    syncUrlTask(res.task_id)
    await store.openTask(res.task_id)
    await refreshHistory()
    ElMessage.warning('已启动 7 节点演示并预注入节点 B 故障：B 将黄闪弹窗，请修改 Prompt 后指定 CoderAgent-2 恢复')
  } catch (err: any) {
    ElMessage.error(`启动演示失败：${err?.message || err}`)
  } finally {
    demoLaunching.value = false
  }
}

async function onHistoryChange(id: string) {
  if (!id) return
  syncUrlTask(id)
  try {
    await store.openTask(id)
    void nextTick(() => fitView({ padding: 0.16, duration: 300 }))
  } catch (err: any) {
    ElMessage.error(`加载任务失败：${err?.message || err}`)
  }
}

async function replayBenchmarkTask(id: string) {
  selectedHistoryTask.value = ''
  syncUrlTask(id)
  window.scrollTo({ top: 0, behavior: 'smooth' })
  await store.openTask(id)
  void nextTick(() => setTimeout(() => fitView({ padding: 0.16, duration: 300 }), 300))
}

function onNodeDragStop(ev: { node: { id: string; position: { x: number; y: number } } }) {
  store.handleNodeDragStop(ev.node.id, ev.node.position)
}

function onNodeClick(ev: NodeMouseEvent) {
  const id = ev.node.id
  store.selectedNodeId = id
}

async function injectFaultManual() {
  if (!store.taskId) return
  const nid = faultTargetNode.value || (store.nodes.find((n) => n.data.preferred_role === 'CoderAgent')?.id ?? '')
  if (!nid) {
    ElMessage.warning('请先选择要注入故障的节点编号')
    return
  }
  try {
    await api.injectFault(store.taskId, nid, 'always_fail_tests')
    ElMessage.warning(`已设置节点 ${nid} 故障注入标志：下次执行代码时将注入逻辑缺陷供测试检出`)
  } catch (err: any) {
    ElMessage.error(`注入故障失败：${err?.message || err}`)
  }
}

const selectedNode = computed(() => {
  if (!store.selectedNodeId) return null
  return store.nodes.find((n) => n.id === store.selectedNodeId)?.data || null
})

const statusTagType = computed(() => {
  switch (store.jobSummary.status) {
    case 'SUCCESS':
      return 'success'
    case 'FAILED':
    case 'PARTIAL_SUCCESS':
      return 'danger'
    case 'WAITING_HUMAN':
      return 'warning'
    case 'RUNNING':
      return 'primary'
    default:
      return 'info'
  }
})

const liveMakespan = computed(() => {
  if (store.jobSummary.status === 'RUNNING' && store.nodes.length > 0) {
    const base = Number(store.jobSummary.makespan_sec || 0)
    // Increment from snapshot base using local monotonic offset
    const dt = (tickNow.value - lastBaseTick) / 1000
    return base + Math.max(0, dt)
  }
  return Number(store.jobSummary.makespan_sec || 0)
})
let lastBaseTick = Date.now()
watch(
  () => store.jobSummary.makespan_sec,
  () => {
    lastBaseTick = Date.now()
  },
)

function formatTokens(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n || 0)
}

function formatCreated(iso: string | null): string {
  if (!iso) return ''
  return iso.replace('T', ' ').slice(5, 16)
}

watch(
  () => store.nodes.length,
  (cnt, prev) => {
    if (cnt !== prev && cnt > 0) {
      void nextTick(() => setTimeout(() => fitView({ padding: 0.16, duration: 300 }), 350))
    }
  },
)

watch(
  () => route.query.task,
  (qid) => {
    if (typeof qid === 'string' && qid && qid !== store.taskId) {
      void store.openTask(qid).catch(() => {})
    }
  },
)

onMounted(async () => {
  applyTheme()
  store.startBackgroundPolling()
  metricsTicker = window.setInterval(() => {
    tickNow.value = Date.now()
  }, 1000)
  await refreshHistory()

  const urlTask = typeof route.query.task === 'string' ? route.query.task : null
  const savedTask = urlTask || store.restoreLastTaskId()
  if (savedTask) {
    try {
      await store.openTask(savedTask)
      selectedHistoryTask.value = savedTask
      return
    } catch {
      ElMessage.info('上次浏览的任务不存在，已回退到最新历史任务')
    }
  }
  // Restore most relevant recent task if available (never auto-create / re-run)
  if (historyTasks.value.length > 0) {
    const running = historyTasks.value.find((t) =>
      ['RUNNING', 'WAITING_HUMAN'].includes(t.status),
    )
    const candidate = running || historyTasks.value[0]
    if (candidate) {
      try {
        await store.openTask(candidate.task_id)
        selectedHistoryTask.value = candidate.task_id
        syncUrlTask(candidate.task_id)
      } catch {
        /* ignore */
      }
    }
  }
})

onBeforeUnmount(() => {
  store.stopSse()
  store.stopBackgroundPolling()
  if (metricsTicker) window.clearInterval(metricsTicker)
})
</script>

<template>
  <div class="workspace">
    <!-- Top bar -->
    <header class="topbar">
      <div class="brand">
        <div class="brand-title">多智能体动态任务调度系统</div>
        <div class="brand-sub">MAS Scheduler · 三合一实时监控工作台</div>
      </div>

      <div class="req-area">
        <el-input
          v-model="requirementText"
          size="large"
          placeholder="输入研发需求（如：实现一个支持并发扣减的秒杀库存模块），或选右侧预设后点启动…"
          maxlength="4000"
          show-word-limit
          clearable
          data-testid="requirement-input"
          @keyup.enter="launchTask"
        />
      </div>

      <el-select v-model="dagMode" size="large" style="width: 175px" title="拆解模式">
        <el-option label="Planner 实时拆解" value="planner" />
        <el-option label="内置 7 节点预设" value="preset_hitl" />
      </el-select>
      <el-select v-model="policy" size="large" style="width: 125px" data-testid="policy-select">
        <el-option label="Ours 多维" value="Ours" />
        <el-option label="B1 轮询" value="B1" />
        <el-option label="B2 负载" value="B2" />
        <el-option label="B3 能力" value="B3" />
      </el-select>
      <el-button type="primary" size="large" :loading="launching" data-testid="start-task-btn" @click="launchTask">
        启动任务
      </el-button>
      <el-button size="large" type="warning" plain :loading="demoLaunching" data-testid="hitl-demo-btn" @click="launchHitlDemo">
        一键 HITL 故障演示
      </el-button>
    </header>

    <!-- History & utility bar -->
    <div class="subbar">
      <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
        <span style="font-size: 13px; color: var(--dash-muted); font-weight: 600">历史回放：</span>
        <el-select
          v-model="selectedHistoryTask"
          filterable
          clearable
          placeholder="下拉切换最近 50 条任务回放（不会重跑任务）"
          style="width: 460px"
          data-testid="history-select"
          @change="onHistoryChange"
        >
          <el-option
            v-for="t in historyTasks"
            :key="t.task_id"
            :value="t.task_id"
            :label="`[${t.status}] ${t.requirement.slice(0, 38)} · ${t.policy} · ${formatCreated(t.created_at)}`"
          />
        </el-select>
        <el-button size="small" circle title="刷新历史列表" @click="refreshHistory">
          <el-icon><Refresh /></el-icon>
        </el-button>
        <el-divider direction="vertical" />
        <router-link to="/" style="font-size: 13px; text-decoration: none" :style="{ color: route.path === '/' ? '#2563eb' : 'var(--dash-muted)' }">
          主工作台 /
        </router-link>
        <router-link to="/benchmark" style="font-size: 13px; text-decoration: none" :style="{ color: route.path === '/benchmark' ? '#2563eb' : 'var(--dash-muted)' }">
          /benchmark 路由
        </router-link>
        <router-link to="/debug" target="_blank" style="font-size: 13px; color: var(--dash-muted); text-decoration: none">
          极简 /debug
        </router-link>
      </div>
      <el-button size="small" @click="toggleTheme" :icon="isDark ? Sunny : Moon">
        {{ isDark ? '切换浅色（投影推荐）' : '切换深色主题' }}
      </el-button>
    </div>

    <!-- Metric cards -->
    <section class="metric-grid" data-testid="metric-cards">
      <div class="metric-card">
        <div class="m-label">任务状态</div>
        <div class="m-value" style="display: flex; align-items: center; gap: 8px">
          <el-tag :type="statusTagType" effect="dark" size="large" data-testid="job-status-tag">
            {{ store.jobSummary.status }}
          </el-tag>
        </div>
        <div class="m-foot">
          <span class="sse-dot" :class="{ ok: store.sseConnected }" data-testid="sse-status"></span>
          <span style="font-size: 12px; color: store.sseConnected ? '#16a34a' : '#dc2626'">
            {{ store.sseConnected ? 'SSE 实时已连接' : 'SSE 断线自动重连中' }}
          </span>
        </div>
      </div>

      <div class="metric-card">
        <div class="m-label">执行进度</div>
        <div class="m-value">{{ store.successCount }} / {{ store.totalNodes }}</div>
        <el-progress :percentage="store.progressPercent" :stroke-width="7" />
        <div class="m-foot">终态节点 {{ store.terminalCount }} / {{ store.totalNodes }}（含失败/跳过）</div>
      </div>

      <div class="metric-card">
        <div class="m-label">累计 Token</div>
        <div class="m-value" data-testid="metric-tokens">{{ formatTokens(store.jobSummary.total_tokens) }}</div>
        <div class="m-foot">{{ store.jobSummary.total_tokens }} tokens（含 L0 传输重试与降级调用）</div>
      </div>

      <div class="metric-card">
        <div class="m-label">Makespan 耗时</div>
        <div class="m-value" data-testid="metric-makespan">{{ liveMakespan.toFixed(1) }}s</div>
        <div class="m-foot">从首个节点初始化到终态聚合</div>
      </div>

      <div class="metric-card">
        <div class="m-label">累计成本</div>
        <div class="m-value" data-testid="metric-cost">¥{{ store.jobSummary.cost_yuan.toFixed(4) }}</div>
        <div class="m-foot">按缓存命中/高峰时段分离计价</div>
      </div>

      <div class="metric-card">
        <div class="m-label">分配策略 / 预设</div>
        <div class="m-value" style="font-size: 22px" data-testid="metric-policy">{{ store.jobSummary.policy }}</div>
        <div class="m-foot" :title="store.jobSummary.task_id">
          {{ store.jobSummary.case_id ? `用例 ${store.jobSummary.case_id}` : (store.jobSummary.task_id || '未选择任务') }}
        </div>
      </div>
    </section>

    <!-- Main 65/35 split -->
    <section class="main-split">
      <div class="canvas-card">
        <div class="canvas-head">
          <div style="display: flex; align-items: center; gap: 10px; flex-wrap: wrap">
            <span style="font-size: 15px; font-weight: 700">DAG 实时调度画布（Vue Flow + Dagre LR）</span>
            <el-tag v-if="store.nodes.length" size="small" type="info">{{ store.nodes.length }} 节点</el-tag>
          </div>
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap">
            <el-input
              v-model="faultTargetNode"
              size="small"
              placeholder="节点ID 如 B"
              style="width: 112px"
              data-testid="fault-node-input"
            />
            <el-button size="small" type="danger" plain @click="injectFaultManual" data-testid="inject-fault-btn">
              注入必败故障
            </el-button>
            <el-button size="small" plain @click="store.resetPositionsAndRelayout()">重置自动布局</el-button>
          </div>
        </div>

        <!-- Persistent HITL queue banner (survives modal cancel & page refresh) -->
        <transition name="el-fade-in">
          <div v-if="store.hitlQueue.length > 0" class="hitl-banner" data-testid="hitl-queue-banner">
            <el-icon size="18"><BellFilled /></el-icon>
            <span>
              <strong>{{ store.hitlQueue.length }} 个节点处于挂起等待人工状态：</strong>
            </span>
            <el-button
              v-for="h in store.hitlQueue"
              :key="h.node_id"
              size="small"
              type="warning"
              effect="dark"
              :data-node-btn="h.node_id"
              @click="store.openHitlForNode(h.node_id)"
            >
              处理 {{ h.node_id }}
            </el-button>
          </div>
        </transition>

        <div class="flow-wrap" data-testid="dag-canvas" :data-current-task-id="store.taskId">
          <VueFlow
            :nodes="store.nodes as any"
            :edges="store.edges as any"
            @update:nodes="(val: any) => (store.nodes = val)"
            @update:edges="(val: any) => (store.edges = val)"
            :min-zoom="0.2"
            :max-zoom="2.2"
            :default-viewport="{ zoom: 0.85 }"
            fit-view-on-init
            @node-drag-stop="onNodeDragStop"
            @node-click="onNodeClick"
          >
            <Background pattern-color="#cbd5e1" :gap="22" />
            <Controls position="bottom-right" />

            <template #node-agentNode="nodeProps">
              <AgentNode v-bind="nodeProps" />
            </template>
          </VueFlow>

          <div v-if="store.nodes.length === 0" class="empty-canvas-tip">
            <div style="font-size: 18px; font-weight: 700; margin-bottom: 8px">画布暂无节点</div>
            <div style="color: #64748b; margin-bottom: 16px">
              在顶部输入自然语言研发需求并点击「启动任务」，或点击「一键 HITL 故障演示」体验暂停—编辑—断点续传闭环
            </div>
            <el-button type="primary" plain @click="launchHitlDemo" :loading="demoLaunching">
              启动 7 节点 HITL 演示
            </el-button>
          </div>
        </div>

        <!-- Legend bar per §8.2 -->
        <div class="legend-bar" data-testid="status-legend">
          <span class="lg"><i style="background: #94a3b8"></i>PENDING 灰蓝待办</span>
          <span class="lg"><i style="background: #fcd34d"></i>HITL 阻塞下游（浅黄+小锁）</span>
          <span class="lg"><i style="background: #0ea5e9"></i>READY 浅蓝呼吸</span>
          <span class="lg"><i style="background: #2563eb"></i>RUNNING 深蓝脉冲</span>
          <span class="lg"><i style="background: #16a34a"></i>SUCCESS 绿对勾</span>
          <span class="lg"><i style="background: #dc2626"></i>FAILED 红叉</span>
          <span class="lg"><i style="background: #f59e0b"></i>WAITING_HUMAN 琥珀黄闪+铃铛</span>
          <span class="lg"><i style="background: #cbd5e1; border: 1px dashed #94a3b8"></i>SKIPPED 灰虚线</span>
        </div>
      </div>

      <div class="right-col">
        <AgentPanel />
      </div>
    </section>

    <!-- Bottom strategy comparison / detail tabs -->
    <section class="bottom-tabs-card">
      <el-tabs v-model="activeTab" type="border-card" data-testid="bottom-tabs">
        <el-tab-pane label="策略对比控制台（B1 / B2 / B3 / Ours + 消融）" name="benchmark" data-testid="benchmark-tab-pane">
          <StrategyComparePanel @replay-task="replayBenchmarkTask" />
        </el-tab-pane>
        <el-tab-pane label="节点详情与手动干预" name="nodeDetail">
          <div v-if="selectedNode" style="display: grid; grid-template-columns: 1fr 1fr; gap: 18px">
            <el-descriptions title="选中节点详情" :column="1" border size="small">
              <el-descriptions-item label="node_id">{{ selectedNode.node_id }}</el-descriptions-item>
              <el-descriptions-item label="标题">{{ selectedNode.title }}</el-descriptions-item>
              <el-descriptions-item label="状态">{{ selectedNode.status }}（blocked_by_hitl={{ String(selectedNode.blocked_by_hitl) }}）</el-descriptions-item>
              <el-descriptions-item label="目标描述 goal_description">{{ selectedNode.goal_description }}</el-descriptions-item>
              <el-descriptions-item label="补充约束">{{ selectedNode.extra_constraints || '—' }}</el-descriptions-item>
              <el-descriptions-item label="依赖上游">{{ (selectedNode.depends_on || []).join(', ') || '无（根节点）' }}</el-descriptions-item>
              <el-descriptions-item label="指派实例">{{ selectedNode.assigned_agent_id || '未指派' }}</el-descriptions-item>
              <el-descriptions-item label="重试次数">{{ selectedNode.retry_count }} / {{ selectedNode.max_retries }}</el-descriptions-item>
              <el-descriptions-item label="评分 critic_score">{{ selectedNode.critic_score ?? '—' }}</el-descriptions-item>
              <el-descriptions-item label="产物目录 output_ref">{{ selectedNode.output_ref || '—' }}</el-descriptions-item>
              <el-descriptions-item label="输出摘要">{{ selectedNode.output_summary || '—' }}</el-descriptions-item>
            </el-descriptions>
            <div style="padding: 12px">
              <h4>手动 HITL 干预入口</h4>
              <p style="color: var(--dash-muted); font-size: 13px; line-height: 1.6">
                可随时对 READY / RUNNING 等节点点击「人工主动挂起」，配合画布上方的「注入必败故障」演示完整干预闭环。
              </p>
              <div style="display: flex; gap: 10px; flex-wrap: wrap; margin-bottom: 12px">
                <el-button
                  type="warning"
                  @click="api.suspendNode(store.taskId, selectedNode.node_id, '用户在节点详情面板手动挂起').then(() => store.reconcileFromSnapshot()).catch((e: any) => ElMessage.error(`挂起失败：${e?.message || e}`))"
                >
                  人工主动挂起该节点
                </el-button>
                <el-button type="primary" plain @click="store.openHitlForNode(selectedNode.node_id)">
                  打开 HITL 编辑弹窗
                </el-button>
              </div>
            </div>
          </div>
          <el-empty v-else description="在画布上点击任意节点即可查看目标描述、上游依赖、评分与产物目录，并进行手动挂起干预" />
        </el-tab-pane>
      </el-tabs>
    </section>

    <!-- HITL modal queue driven -->
    <HITLModal />
  </div>
</template>

<style scoped>
.workspace {
  padding: 14px 18px 26px;
  max-width: 1920px;
  margin: 0 auto;
}

.topbar {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  background: var(--dash-card);
  border: 1px solid var(--dash-border);
  border-radius: 12px;
  padding: 12px 16px;
  box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
}
.brand {
  min-width: 235px;
}
.brand-title {
  font-size: 20px;
  font-weight: 800;
  letter-spacing: 0.3px;
}
.brand-sub {
  font-size: 12px;
  color: var(--dash-muted);
  margin-top: 2px;
}
.req-area {
  flex: 1;
  min-width: 280px;
}

.subbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-top: 10px;
  padding: 0 2px;
  flex-wrap: wrap;
  gap: 8px;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(6, 1fr);
  gap: 10px;
  margin: 12px 0;
}
.metric-card {
  background: var(--dash-card);
  border: 1px solid var(--dash-border);
  border-radius: 10px;
  padding: 10px 14px;
}
.m-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--dash-muted);
}
.m-value {
  font-size: 25px;
  font-weight: 800;
  margin: 4px 0 6px;
  font-variant-numeric: tabular-nums;
}
.m-foot {
  font-size: 11px;
  color: var(--dash-muted);
  margin-top: 4px;
  display: flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.sse-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: #ef4444;
  display: inline-block;
}
.sse-dot.ok {
  background: #16a34a;
  box-shadow: 0 0 6px rgba(22, 163, 74, 0.6);
}

.main-split {
  display: grid;
  grid-template-columns: minmax(0, 65fr) minmax(0, 35fr);
  gap: 12px;
  align-items: start;
}
.canvas-card {
  background: var(--dash-card);
  border: 1px solid var(--dash-border);
  border-radius: 12px;
  overflow: hidden;
}
.canvas-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 14px;
  border-bottom: 1px solid var(--dash-border);
}
.hitl-banner {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  background: #fef3c7;
  color: #92400e;
  padding: 8px 14px;
  border-bottom: 1px solid #fcd34d;
  font-size: 13px;
  animation: hitl-blink 1.6s ease-in-out infinite;
}
.flow-wrap {
  position: relative;
  height: 600px;
  background: #f8fafc;
}
html.dark .flow-wrap {
  background: #0f172a;
}
.empty-canvas-tip {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  pointer-events: none;
  text-align: center;
  padding: 20px;
}
.empty-canvas-tip button {
  pointer-events: auto;
}
.legend-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 18px;
  padding: 9px 14px;
  border-top: 1px solid var(--dash-border);
  font-size: 12px;
  color: var(--dash-muted);
}
.lg {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.lg i {
  width: 12px;
  height: 12px;
  border-radius: 3px;
  display: inline-block;
}
.right-col {
  min-height: 600px;
}

.bottom-tabs-card {
  margin-top: 14px;
  background: var(--dash-card);
  border-radius: 12px;
  overflow: hidden;
}
</style>
