<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { WarningFilled } from '@element-plus/icons-vue'
import { api } from '../api/client'
import { useTaskStore } from '../stores/taskStore'

const store = useTaskStore()

const submitting = ref(false)
const savingDraft = ref(false)
const goalDraft = ref('')
const constraintsDraft = ref('')
const manualAgentId = ref('')
const modelTier = ref<'main' | 'pro'>('main')
const timeoutSec = ref(180)
const forceRerunDownstream = ref(false)
const advancedOpen = ref<string[]>([])
const errorDetailsOpen = ref<string[]>([])

const item = computed(() => store.activeHitlItem)

watch(
  () => [store.hitlModalOpen, item.value?.node_id, item.value?.snapshot_time],
  () => {
    const cur = item.value
    if (!cur) return
    goalDraft.value = cur.draftGoal ?? cur.current_prompt ?? ''
    constraintsDraft.value = cur.draftConstraints ?? cur.extra_constraints ?? ''
    manualAgentId.value = ''
    modelTier.value = 'main'
    const nodeObj = store.nodes.find((n) => n.id === cur.node_id)
    timeoutSec.value = Number(nodeObj?.data.timeout_sec || 180)
    forceRerunDownstream.value = false
    advancedOpen.value = []
    errorDetailsOpen.value = []
  },
  { immediate: true },
)

const visible = computed({
  get: () => store.hitlModalOpen && !!item.value,
  set: (val: boolean) => {
    if (!val) {
      onCancel()
    }
  },
})

const impactN = computed(() => item.value?.affected_downstream.length ?? 0)
const impactM = computed(() => item.value?.completed_upstream_count ?? 0)
const queuePosition = computed(() => {
  if (!item.value) return ''
  const idx = store.hitlQueue.findIndex((h) => h.node_id === item.value?.node_id)
  return store.hitlQueue.length > 1 ? `队列 ${idx + 1} / ${store.hitlQueue.length}` : ''
})

function persistDraftLocal() {
  if (!item.value) return
  store.saveDraft(item.value.node_id, {
    draftGoal: goalDraft.value,
    draftConstraints: constraintsDraft.value,
  })
}

function clearDraftLocal(nodeId: string) {
  try {
    const key = 'mas_hitl_drafts_v1'
    const all = JSON.parse(localStorage.getItem(key) || '{}')
    if (all[store.taskId]) {
      delete all[store.taskId][nodeId]
      localStorage.setItem(key, JSON.stringify(all))
    }
  } catch {
    /* ignore */
  }
}

async function onResume() {
  if (!item.value || submitting.value) return
  submitting.value = true
  const closedNodeId = item.value.node_id
  try {
    const res = await api.resumeTask(store.taskId, {
      node_id: closedNodeId,
      goal_description: goalDraft.value.trim() || undefined,
      extra_constraints: constraintsDraft.value.trim() || undefined,
      manual_agent_id: manualAgentId.value || undefined,
      model_tier: modelTier.value,
      extra_timeout_sec: timeoutSec.value || undefined,
      force_rerun_downstream: forceRerunDownstream.value,
    })
    clearDraftLocal(closedNodeId)
    ElMessage.success(`已恢复 ${closedNodeId}，重跑范围：${(res.rerun_scope || [closedNodeId]).join(', ')}`)
    store.closeHitlModalAndAdvance(closedNodeId)
    setTimeout(() => void store.reconcileFromSnapshot(), 600)
  } catch (err: any) {
    if (err?.status === 409) {
      ElMessage.warning(`恢复冲突（409）：${err.message}，正在刷新最新快照`)
      await store.reconcileFromSnapshot()
    } else {
      ElMessage.error(`恢复失败：${err?.message || err}`)
    }
  } finally {
    submitting.value = false
  }
}

async function onSaveOnly() {
  if (!item.value) return
  savingDraft.value = true
  try {
    persistDraftLocal()
    ElMessage.success(`已保存 ${item.value.node_id} 的修改草稿，节点继续保持挂起`)
    const closedNodeId = item.value.node_id
    store.closeHitlModalAndAdvance(closedNodeId)
  } finally {
    savingDraft.value = false
  }
}

function onCancel() {
  if (!item.value) return
  persistDraftLocal()
  store.closeHitlModalAndAdvance(item.value.node_id)
}
</script>

<template>
  <el-dialog
    v-model="visible"
    width="720px"
    top="6vh"
    :close-on-click-modal="false"
    class="hitl-dialog"
    :show-close="!submitting"
  >
    <template #header>
      <div style="display: flex; align-items: center; gap: 10px">
        <el-tag type="warning" effect="dark" size="large">HITL 人工介入</el-tag>
        <span style="font-size: 18px; font-weight: 700">节点 {{ item?.node_id }} 暂停恢复编辑</span>
        <el-tag v-if="queuePosition" type="info" size="small">{{ queuePosition }}</el-tag>
      </div>
    </template>

    <template v-if="item">
      <!-- Readonly info -->
      <el-alert type="error" :closable="false" show-icon style="margin-bottom: 14px">
        <template #title>
          <span style="font-weight: 700">失败 / 挂起原因：</span>{{ item.reason }}
        </template>
      </el-alert>

      <div class="readonly-grid">
        <div>
          <div class="lbl">当前指派实例</div>
          <div class="val">{{ item.current_agent_id || '（未固定指派）' }}</div>
        </div>
        <div>
          <div class="lbl">挂起快照时间</div>
          <div class="val">{{ item.snapshot_time || '—' }}</div>
        </div>
      </div>

      <el-collapse v-model="errorDetailsOpen" style="margin-bottom: 12px">
        <el-collapse-item
          :title="`近 ${Math.min(3, item.retry_history.length)} 次重试错误摘要（点击展开详情）`"
          name="errs"
        >
          <div v-if="item.retry_history.length === 0" style="color: #64748b; font-size: 13px">
            本次为人工主动挂起，暂无历史重试错误记录。
          </div>
          <div
            v-for="(errLine, idx) in item.retry_history.slice(-3)"
            :key="idx"
            class="err-history-item"
          >
            {{ errLine }}
          </div>
        </el-collapse-item>
      </el-collapse>

      <!-- Editable area -->
      <el-form label-position="top">
        <el-form-item label="1. 修改目标描述 goal_description（可直接改写提示词）">
          <el-input
            v-model="goalDraft"
            type="textarea"
            :rows="5"
            data-testid="hitl-goal-input"
            placeholder="重新描述该子任务要完成的目标与产出要求…"
          />
        </el-form-item>

        <el-form-item label="2. 补充约束 extra_constraints">
          <el-input
            v-model="constraintsDraft"
            data-testid="hitl-constraints-input"
            placeholder="例如：必须使用时间戳单调队列，不允许使用外部依赖库"
            clearable
          />
        </el-form-item>

        <el-form-item label="3. 指定接手 Agent（默认 Auto 按多维加权自动选择）">
          <el-select
            v-model="manualAgentId"
            data-testid="hitl-agent-select"
            placeholder="Auto（按加权算法自动选择）"
            style="width: 100%"
          >
            <el-option label="Auto（按加权算法自动选择）" value="" />
            <el-option-group label="在线实例（含跨角色接手）">
              <el-option
                v-for="a in store.agents"
                :key="a.agent_id"
                :value="a.agent_id"
                :label="`${a.agent_id}（${a.role}，空闲 ${a.max_slots - a.used_slots}/${a.max_slots}，信誉 ${Number(a.reputation).toFixed(2)}）${a.used_slots >= a.max_slots ? ' [当前满槽]' : ''}`"
              />
            </el-option-group>
          </el-select>
        </el-form-item>

        <el-collapse v-model="advancedOpen" style="margin-bottom: 12px">
          <el-collapse-item title="4. 高级选项：模型档位 / 超时时间 / 强制下游重跑" name="adv">
            <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 14px; padding-top: 4px">
              <div>
                <div class="lbl" style="margin-bottom: 6px">模型档位 model_tier</div>
                <el-radio-group v-model="modelTier">
                  <el-radio-button value="main">main（默认主推理）</el-radio-button>
                  <el-radio-button value="pro">pro（攻坚升级）</el-radio-button>
                </el-radio-group>
              </div>
              <div>
                <div class="lbl" style="margin-bottom: 6px">节点超时上限 timeout_sec（秒）</div>
                <el-input-number v-model="timeoutSec" :min="30" :max="1200" :step="30" />
              </div>
            </div>
            <div style="margin-top: 12px">
              <el-checkbox v-model="forceRerunDownstream" data-testid="hitl-force-rerun">
                强制重跑所有下游（force_rerun_downstream，含已 SUCCESS 的下游，自动递增 context_version 绕过旧缓存）
              </el-checkbox>
            </div>
          </el-collapse-item>
        </el-collapse>
      </el-form>

      <!-- Impact scope banner -->
      <div class="impact-banner" data-testid="hitl-impact-banner">
        <el-icon color="#2563eb" size="20"><WarningFilled /></el-icon>
        <div>
          恢复后仅重跑<strong>当前节点</strong>及
          <strong class="num-blue">{{ impactN }}</strong> 个下游节点{{
            impactN > 0 ? `（${item.affected_downstream.join('、')}）` : '（无传递下游）'
          }}；已完成的
          <strong class="num-green">{{ impactM }}</strong> 个上游节点结果将直接复用。
          <template v-if="forceRerunDownstream">（已勾选强制下游重跑）</template>
        </div>
      </div>
    </template>

    <template #footer>
      <div style="display: flex; justify-content: space-between; align-items: center; width: 100%">
        <span style="font-size: 12px; color: #64748b">
          并发保护：重复提交由 Redis 锁 + 数据库 CAS 拦截（409）
        </span>
        <div>
          <el-button @click="onCancel">取消</el-button>
          <el-button :loading="savingDraft" :disabled="submitting" @click="onSaveOnly">
            仅保存不执行
          </el-button>
          <el-button
            type="primary"
            size="large"
            :loading="submitting"
            :disabled="!goalDraft.trim()"
            data-testid="hitl-resume-btn"
            @click="onResume"
          >
            恢复执行
          </el-button>
        </div>
      </div>
    </template>
  </el-dialog>
</template>

<style scoped>
.readonly-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin-bottom: 12px;
}
.lbl {
  font-size: 12px;
  color: #64748b;
  margin-bottom: 4px;
}
html.dark .lbl {
  color: #94a3b8;
}
.val {
  font-size: 14px;
  font-weight: 600;
}
.err-history-item {
  font-family: Consolas, 'Courier New', monospace;
  font-size: 12px;
  background: var(--el-fill-color-light);
  border-radius: 6px;
  padding: 8px 10px;
  margin-bottom: 6px;
  white-space: pre-wrap;
  word-break: break-word;
}
.impact-banner {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 8px;
  padding: 10px 14px;
  font-size: 14px;
  line-height: 1.55;
  color: #1e3a8a;
}
html.dark .impact-banner {
  background: #172554;
  border-color: #1d4ed8;
  color: #dbeafe;
}
.num-blue {
  color: #1d4ed8;
  font-size: 17px;
  margin: 0 3px;
}
html.dark .num-blue {
  color: #93c5fd;
}
.num-green {
  color: #15803d;
  font-size: 17px;
  margin: 0 3px;
}
html.dark .num-green {
  color: #86efac;
}
</style>
