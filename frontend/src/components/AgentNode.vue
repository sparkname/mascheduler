<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { Handle, Position } from '@vue-flow/core'
import { ElMessage } from 'element-plus'
import {
  BellFilled,
  CircleCheckFilled,
  CircleCloseFilled,
  Loading,
  Lock,
} from '@element-plus/icons-vue'
import type { NodeDataModel } from '../types'
import { api } from '../api/client'
import { useTaskStore } from '../stores/taskStore'

const props = defineProps<{
  id: string
  data: NodeDataModel
  selected?: boolean
}>()

const store = useTaskStore()
const tickNow = ref(Date.now())
let timer: number | null = null

onMounted(() => {
  timer = window.setInterval(() => {
    tickNow.value = Date.now()
  }, 500)
})
onBeforeUnmount(() => {
  if (timer) window.clearInterval(timer)
})

const ROLE_COLORS: Record<string, string> = {
  PlannerAgent: '#8b5cf6',
  DesignerAgent: '#0284c7',
  CoderAgent: '#2563eb',
  TesterAgent: '#059669',
  DocReviewerAgent: '#db2777',
}

const ROLE_SHORT: Record<string, string> = {
  PlannerAgent: '规划',
  DesignerAgent: '设计',
  CoderAgent: '编码',
  TesterAgent: '测试',
  DocReviewerAgent: '审校',
}

const STATUS_LABELS: Record<string, string> = {
  PENDING: '待办',
  READY: '就绪',
  RUNNING: '运行中',
  WAITING_HUMAN: '待人工',
  SUCCESS: '成功',
  FAILED: '失败',
  SKIPPED: '跳过',
}

const st = computed(() => String(props.data.status || 'PENDING'))
const roleKey = computed(() => {
  const r = String(props.data.preferred_role || '')
  if (ROLE_COLORS[r]) return r
  const aid = String(props.data.assigned_agent_id || '')
  const fromInst = Object.keys(ROLE_COLORS).find((k) => aid.startsWith(k))
  return fromInst || r || 'CoderAgent'
})
const roleColor = computed(() => ROLE_COLORS[roleKey.value] || '#475569')
const roleLabel = computed(() => ROLE_SHORT[roleKey.value] || roleKey.value.replace('Agent', ''))

const durationText = computed(() => {
  if (st.value === 'RUNNING') {
    const start = Number(props.data.runStartedAt || 0)
    const sec = start > 0 ? Math.max(0, (tickNow.value - start) / 1000) : Number(props.data.duration_sec || 0)
    return `${sec.toFixed(1)}s`
  }
  if (props.data.duration_sec !== null && props.data.duration_sec !== undefined) {
    return `${Number(props.data.duration_sec).toFixed(1)}s`
  }
  return '—'
})

const isBlocked = computed(() => st.value === 'PENDING' && !!props.data.blocked_by_hitl)

async function quickSuspend(ev: Event) {
  ev.stopPropagation()
  try {
    await api.suspendNode(store.taskId, props.id, '用户在大屏画布主动挂起')
    ElMessage.info(`已发送挂起指令：${props.id}`)
    setTimeout(() => void store.reconcileFromSnapshot(), 400)
  } catch (e: any) {
    ElMessage.error(`挂起失败：${e?.message || e}`)
  }
}

function handleMainClick() {
  store.selectedNodeId = props.id
  if (st.value === 'WAITING_HUMAN') {
    store.openHitlForNode(props.id)
  }
}
</script>

<template>
  <div
    class="agent-node"
    :class="[`status-${st}`, { 'is-blocked': isBlocked, 'is-selected': selected }]"
    :data-node-id="id"
    :data-status="st"
    @click="handleMainClick"
  >
    <Handle type="target" :position="Position.Left" :style="{ background: roleColor }" />

    <!-- Corner badges -->
    <div v-if="isBlocked" class="corner-badge badge-lock" title="上游挂起阻塞">
      <el-icon size="12"><Lock /></el-icon>
    </div>
    <div v-else-if="st === 'WAITING_HUMAN'" class="corner-badge badge-bell">
      <el-icon size="13" class="ring-bell"><BellFilled /></el-icon>
    </div>
    <div v-else-if="st === 'SUCCESS'" class="corner-badge badge-success">
      <el-icon size="15"><CircleCheckFilled /></el-icon>
    </div>
    <div v-else-if="st === 'FAILED'" class="corner-badge badge-fail">
      <el-icon size="15"><CircleCloseFilled /></el-icon>
    </div>

    <!-- Header: role tag + status -->
    <div class="node-head">
      <el-tag
        size="small"
        effect="dark"
        :style="{ backgroundColor: roleColor, borderColor: roleColor, color: '#fff', fontWeight: 600 }"
      >
        {{ data.preferred_role || roleKey }}
      </el-tag>
      <span class="status-pill" :data-status-pill="st">
        <el-icon v-if="st === 'RUNNING'" size="13" class="spin-icon" style="vertical-align: -2px; margin-right: 3px">
          <Loading />
        </el-icon>
        {{ STATUS_LABELS[st] || st }}
      </span>
    </div>

    <!-- Title -->
    <div class="node-title" :title="data.title">{{ data.title || id }}</div>
    <div class="node-id">{{ id }}</div>

    <!-- Footer metrics -->
    <div class="node-meta">
      <span class="agent-name" :title="data.assigned_agent_id || '未指派实例'">
        {{ data.assigned_agent_id || '未指派实例' }}
      </span>
      <span class="meta-sep">|</span>
      <span :class="{ 'retry-hot': Number(data.retry_count || 0) > 0 }">
        retry: {{ data.retry_count || 0 }}/{{ data.max_retries ?? 3 }}
      </span>
      <span class="meta-sep">|</span>
      <span>{{ durationText }}</span>
    </div>

    <!-- Inline actions -->
    <div class="node-actions" @click.stop>
      <el-button
        v-if="st === 'WAITING_HUMAN'"
        type="warning"
        size="small"
        class="nodrag"
        @click.stop="store.openHitlForNode(id)"
      >
        立即人工处理
      </el-button>
      <el-button
        v-else-if="!['SUCCESS', 'SKIPPED', 'FAILED'].includes(st)"
        link
        type="danger"
        size="small"
        class="nodrag"
        @click="quickSuspend"
      >
        人工挂起
      </el-button>
      <span v-else-if="data.critic_score !== null && data.critic_score !== undefined" class="score-text">
        评分 {{ Number(data.critic_score).toFixed(2) }}
      </span>
      <span v-else-if="isBlocked" class="score-text" style="color: #d97706; font-weight: 700">上游挂起阻塞中</span>
      <span v-else class="score-text">{{ data.output_summary ? '已有产物' : '等待上游' }}</span>
    </div>

    <Handle type="source" :position="Position.Right" :style="{ background: roleColor }" />
  </div>
</template>

<style scoped>
.agent-node.is-selected {
  outline: 3px solid rgba(37, 99, 235, 0.35);
  outline-offset: 2px;
}

.corner-badge {
  position: absolute;
  top: -10px;
  right: -8px;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  background: #fff;
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.15);
}
.badge-lock {
  background: #fef08a;
  color: #a16207;
}
.badge-bell {
  background: #f59e0b;
  color: #fff;
}
.badge-success {
  color: #16a34a;
}
.badge-fail {
  color: #dc2626;
}

.node-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 4px;
  padding-right: 12px;
}
.status-pill {
  font-size: 11px;
  font-weight: 700;
  color: #334155;
  white-space: nowrap;
}

.node-title {
  margin-top: 7px;
  font-size: 14px;
  font-weight: 700;
  line-height: 1.3;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.node-id {
  font-size: 11px;
  color: #64748b;
  margin-top: 1px;
}
html.dark .node-id {
  color: #94a3b8;
}
.node-meta {
  margin-top: 7px;
  font-size: 11px;
  color: #475569;
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}
html.dark .node-meta {
  color: #cbd5e1;
}
.agent-name {
  font-weight: 600;
  max-width: 105px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.meta-sep {
  color: #cbd5e1;
}
.retry-hot {
  color: #d97706;
  font-weight: 700;
}
.node-actions {
  margin-top: 5px;
  min-height: 22px;
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.score-text {
  font-size: 11px;
  color: #64748b;
}
</style>
