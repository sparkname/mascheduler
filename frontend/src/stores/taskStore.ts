import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import { ElNotification } from 'element-plus'
import type { Edge, Node } from '@vue-flow/core'
import { api } from '../api/client'
import type {
  AgentMetric,
  EdgeModel,
  EventLogItem,
  HitlItem,
  JobSummary,
  NodeDataModel,
  TaskSnapshot,
} from '../types'
import {
  buildStyledEdges,
  computeLayout,
  loadSavedPositions,
  positionKey,
  savePosition,
} from '../utils/layout'

const LAST_TASK_KEY = 'mas_last_task_id_v1'
const HITL_DRAFT_KEY = 'mas_hitl_drafts_v1'

export function loadHitlDrafts(taskId: string): Record<string, Partial<HitlItem>> {
  try {
    const all = JSON.parse(localStorage.getItem(HITL_DRAFT_KEY) || '{}')
    return all[taskId] || {}
  } catch {
    return {}
  }
}

export function saveHitlDraft(taskId: string, nodeId: string, patch: Partial<HitlItem>) {
  try {
    const all = JSON.parse(localStorage.getItem(HITL_DRAFT_KEY) || '{}')
    all[taskId] = { ...(all[taskId] || {}), [nodeId]: { ...(all[taskId]?.[nodeId] || {}), ...patch } }
    localStorage.setItem(HITL_DRAFT_KEY, JSON.stringify(all))
  } catch {
    /* ignore */
  }
}

export const useTaskStore = defineStore('task', () => {
  const taskId = ref<string>('')
  const nodes = ref<Array<Record<string, any>>>([])
  const edges = ref<Array<Record<string, any>>>([])
  const rawEdges = ref<EdgeModel[]>([])
  const agents = ref<AgentMetric[]>([])
  const jobSummary = ref<JobSummary>({
    task_id: '',
    requirement: '',
    status: 'IDLE',
    policy: 'Ours',
    total_tokens: 0,
    cost_yuan: 0,
    makespan_sec: 0,
  })
  const hitlQueue = ref<HitlItem[]>([])
  const activeHitlNodeId = ref<string | null>(null)
  const hitlModalOpen = ref(false)
  const selectedNodeId = ref<string | null>(null)
  const sseConnected = ref(false)
  const everConnected = ref(false)
  const lastEventId = ref<string | null>(null)
  const eventLogs = ref<EventLogItem[]>([])
  const repHistory = ref<Array<{ ts: string; values: Record<string, number> }>>([])
  const isLoadingSnapshot = ref(false)

  let es: EventSource | null = null
  let pollTimer: number | null = null
  let lastRepPointAt = 0
  let logSeq = 0

  const activeHitlItem = computed<HitlItem | null>(() => {
    if (!activeHitlNodeId.value) return hitlQueue.value[0] || null
    return hitlQueue.value.find((h) => h.node_id === activeHitlNodeId.value) || null
  })

  const totalNodes = computed(() => nodes.value.length)
  const successCount = computed<number>(
    () => (nodes.value as Array<Record<string, any>>).filter((n) => n.data?.status === 'SUCCESS').length,
  )
  const terminalCount = computed<number>(
    () =>
      (nodes.value as Array<Record<string, any>>).filter((n) =>
        ['SUCCESS', 'FAILED', 'SKIPPED'].includes(String(n.data?.status)),
      ).length,
  )
  const progressPercent = computed(() =>
    totalNodes.value > 0 ? Math.round((terminalCount.value / totalNodes.value) * 100) : 0,
  )

  function nowTime(): string {
    return new Date().toLocaleTimeString('zh-CN', { hour12: false })
  }

  function pushLog(type: string, message: string, color = '#475569', nodeId?: string) {
    logSeq += 1
    eventLogs.value = [
      {
        id: `${Date.now()}-${logSeq}`,
        time: nowTime(),
        type,
        message,
        color,
        nodeId,
      },
      ...eventLogs.value.slice(0, 79),
    ]
  }

  function statusMap(): Record<string, string> {
    const m: Record<string, string> = {}
    for (const n of nodes.value) m[n.id] = String(n.data.status || 'PENDING')
    return m
  }

  function refreshEdges() {
    edges.value = buildStyledEdges(rawEdges.value, statusMap())
  }

  function upsertNodeData(nodeId: string, patch: Partial<NodeDataModel>) {
    let found = false
    const next = nodes.value.map((n) => {
      if (n.id !== nodeId) return n
      found = true
      return { ...n, data: { ...n.data, ...patch } }
    })
    if (found) {
      // Replace whole node array so Vue Flow reactivity is guaranteed (§8.3)
      nodes.value = next
      refreshEdges()
    }
  }

  function applySnapshot(snap: TaskSnapshot, options: { fullReset: boolean }) {
    taskId.value = snap.task_id
    const prevNodesById = new Map(nodes.value.map((n) => [n.id, n]))
    rawEdges.value = snap.edges

    if (options.fullReset) {
      const positions = loadSavedPositions(snap.task_id)
      const { nodes: laid } = computeLayout(snap.nodes, snap.edges, positions)
      nodes.value = laid
      activeHitlNodeId.value = null
      hitlModalOpen.value = false
      eventLogs.value = []
      repHistory.value = []
    } else {
      const existingIds = new Set(nodes.value.map((n) => n.id))
      const needLayout = snap.nodes.some((n) => !existingIds.has(n.node_id))
      if (needLayout && snap.nodes.length !== nodes.value.length) {
        const positions = loadSavedPositions(snap.task_id)
        const { nodes: laid } = computeLayout(snap.nodes, snap.edges, positions)
        const byId = new Map(nodes.value.map((n) => [n.id, n]))
        // keep positions of nodes that user manually dragged (already in localStorage) else old pos
        nodes.value = laid.map((ln) => {
          const old = byId.get(ln.id)
          if (old && !loadSavedPositions(snap.task_id)[ln.id]) {
            return { ...ln, position: old.position }
          }
          return ln
        })
      } else {
        const incomingById = new Map(snap.nodes.map((n) => [n.node_id, n]))
        nodes.value = nodes.value.map((n) => {
          const raw = incomingById.get(n.id)
          if (!raw) return n
          const merged = { ...n.data, ...raw }
          // Keep local live timer running uninterrupted for RUNNING nodes
          if (n.data.runStartedAt && merged.status === 'RUNNING') {
            merged.runStartedAt = n.data.runStartedAt
          }
          return { ...n, data: merged }
        })
        for (const raw of snap.nodes) {
          if (!prevNodesById.has(raw.node_id) && !existingIds.has(raw.node_id)) {
            nodes.value = [
              ...nodes.value,
              { id: raw.node_id, type: 'agentNode', position: { x: 0, y: 0 }, data: { ...raw } },
            ]
          }
        }
      }
    }

    jobSummary.value = {
      task_id: snap.task_id,
      requirement: snap.requirement,
      status: snap.status,
      policy: snap.policy,
      total_tokens: snap.total_tokens,
      cost_yuan: snap.cost_yuan,
      makespan_sec: snap.makespan_sec,
      benchmark_batch_id: snap.benchmark_batch_id,
      case_id: snap.case_id,
    }
    if (snap.last_event_id && !options.fullReset) {
      // keep lastEventId for reconnect reference
    }
    if (options.fullReset) lastEventId.value = snap.last_event_id

    // Reconcile HITL queue with WAITING_HUMAN nodes + snapshots
    const drafts = loadHitlDrafts(snap.task_id)
    const nextQueue: HitlItem[] = []
    for (const raw of snap.nodes) {
      if (raw.status !== 'WAITING_HUMAN') continue
      const snapItem = snap.hitl_snapshots[raw.node_id] || {}
      const existing = hitlQueue.value.find((h) => h.node_id === raw.node_id)
      const affected = snapItem.affected_downstream || []
      const completedUp = countCompletedUpstream(raw.node_id, raw.depends_on || [], snap)
      const item: HitlItem = {
        task_id: snap.task_id,
        node_id: raw.node_id,
        reason: snapItem.reason || raw.hitl_reason || '等待人工介入',
        current_prompt: snapItem.current_prompt || raw.goal_description,
        extra_constraints: snapItem.extra_constraints || raw.extra_constraints || '',
        current_agent_id: snapItem.current_agent_id || raw.assigned_agent_id || null,
        retry_history: snapItem.retry_history || [],
        affected_downstream: affected,
        snapshot_time: snapItem.snapshot_time,
        upstream_count: (raw.depends_on || []).length,
        completed_upstream_count: completedUp,
      }
      if (existing) {
        item.draftGoal = existing.draftGoal ?? drafts[raw.node_id]?.draftGoal
        item.draftConstraints = existing.draftConstraints ?? drafts[raw.node_id]?.draftConstraints
      } else {
        item.draftGoal = drafts[raw.node_id]?.draftGoal
        item.draftConstraints = drafts[raw.node_id]?.draftConstraints
      }
      nextQueue.push(item)
    }
    hitlQueue.value = nextQueue

    if (activeHitlNodeId.value && !nextQueue.some((h) => h.node_id === activeHitlNodeId.value)) {
      hitlModalOpen.value = false
      activeHitlNodeId.value = null
    }
    refreshEdges()
  }

  function countCompletedUpstream(nodeId: string, directDeps: string[], snap: TaskSnapshot): number {
    const byId = new Map(snap.nodes.map((n) => [n.node_id, n]))
    const visited = new Set<string>()
    const stack = [...directDeps]
    while (stack.length) {
      const cur = stack.pop()!
      if (visited.has(cur)) continue
      visited.add(cur)
      const u = byId.get(cur)
      if (u) stack.push(...(u.depends_on || []))
    }
    let cnt = 0
    for (const id of visited) {
      const n = byId.get(id)
      if (n && n.status === 'SUCCESS') cnt++
    }
    return cnt
  }

  async function openTask(id: string, options: { autoOpenHitl?: boolean } = {}) {
    stopSse()
    taskId.value = id
    isLoadingSnapshot.value = true
    try {
      const snap = await api.getTask(id)
      applySnapshot(snap, { fullReset: true })
      try {
        localStorage.setItem(LAST_TASK_KEY, id)
      } catch {
        /* ignore */
      }
      pushLog('snapshot', `已加载任务快照 ${id}（${snap.nodes.length} 个节点，状态 ${snap.status}）`, '#0ea5e9')
      await refreshAgents()
      connectSse()
      if (options.autoOpenHitl !== false && hitlQueue.value.length > 0) {
        openHitlForNode(hitlQueue.value[0].node_id)
      }
    } finally {
      isLoadingSnapshot.value = false
    }
  }

  async function reconcileFromSnapshot() {
    if (!taskId.value || isLoadingSnapshot.value) return
    try {
      const snap = await api.getTask(taskId.value)
      applySnapshot(snap, { fullReset: false })
    } catch (err) {
      console.warn('reconcile snapshot failed', err)
    }
  }

  function connectSse() {
    if (!taskId.value) return
    stopSse()
    const baseUrl = `/api/tasks/${taskId.value}/events`
    const initCursor = lastEventId.value
    const url = initCursor ? `${baseUrl}?last_event_id=${encodeURIComponent(initCursor)}` : baseUrl
    const source = new EventSource(url)
    es = source

    source.onopen = () => {
      sseConnected.value = true
      if (everConnected.value) {
        // Reconnected after a drop: reconcile via REST snapshot to heal any gap
        void reconcileFromSnapshot()
        pushLog('sse', 'SSE 断线重连成功，已自动对齐最新快照', '#16a34a')
      } else {
        everConnected.value = true
        pushLog('sse', 'SSE 实时事件流已连接', '#16a34a')
      }
    }
    source.onerror = () => {
      sseConnected.value = false
      pushLog('sse_error', 'SSE 连接断开，浏览器正自动重连…', '#dc2626')
    }

    const bind = (type: string, fn: (d: Record<string, unknown>, ev: MessageEvent) => void) => {
      source.addEventListener(type, (rawEv) => {
        const ev = rawEv as MessageEvent
        if (ev.lastEventId) lastEventId.value = ev.lastEventId
        let d: Record<string, unknown> = {}
        try {
          d = JSON.parse(ev.data)
        } catch {
          return
        }
        fn(d, ev)
      })
    }

    bind('dag_initialized', (d) => {
      const rawList = (d.nodes as NodeDataModel[]) || []
      const edgePairs = (d.edges as EdgeModel[]) || []
      rawEdges.value = edgePairs
      const positions = loadSavedPositions(taskId.value)
      const { nodes: laid } = computeLayout(rawList, edgePairs, positions)
      nodes.value = laid
      jobSummary.value.status = 'RUNNING'
      pushLog('dag', `DAG 初始化完成，共 ${rawList.length} 个子任务（Planner 拆解完成）`, '#2563eb')
      refreshEdges()
    })

    bind('node_status_changed', (d) => {
      const nid = String(d.node_id || '')
      if (!nid) return
      const toStatus = String(d.to_status || d.status || 'PENDING') as NodeDataModel['status']
      const prev = nodes.value.find((n) => n.id === nid)
      const patch: Partial<NodeDataModel> = {
        status: toStatus,
        retry_count: (d.retry_count as number | undefined) ?? prev?.data.retry_count ?? 0,
      }
      if (d.agent_id) {
        patch.assigned_agent_id = String(d.agent_id)
        // Do NOT overwrite manual instance label when same
      }
      if (d.critic_score !== undefined && d.critic_score !== null) {
        patch.critic_score = Number(d.critic_score)
      }
      if (toStatus === 'RUNNING') {
        patch.duration_sec = 0
        patch.runStartedAt = Date.now()
        if (prev?.data.runStartedAt && prev.data.status === 'RUNNING') {
          patch.runStartedAt = prev.data.runStartedAt
        }
      } else if (prev?.data.runStartedAt) {
        patch.duration_sec = Number(((Date.now() - Number(prev.data.runStartedAt)) / 1000).toFixed(1))
        patch.runStartedAt = null
      }
      upsertNodeData(nid, patch)
      if (toStatus !== 'WAITING_HUMAN') {
        removeFromHitlQueue(nid)
      }
      const agentTxt = d.agent_id ? ` -> ${d.agent_id}` : ''
      pushLog(
        'status',
        `${nid}：${d.from_status || ''} → ${toStatus}${agentTxt}`,
        statusLogColor(toStatus),
        nid,
      )
    })

    bind('node_retry', (d) => {
      const nid = String(d.node_id || '')
      if (nid) {
        const prev = nodes.value.find((n) => n.id === nid)
        const attempt = Number(d.attempt_no || (prev?.data.retry_count || 0) + 1)
        upsertNodeData(nid, { retry_count: attempt })
      }
      pushLog(
        'retry',
        `${nid} 触发降级重试（第 ${d.attempt_no} 次）：${String(d.error_brief || '').slice(0, 90)}`,
        '#d97706',
        nid,
      )
    })

    bind('hitl_required', (d) => {
      const nid = String(d.node_id || '')
      if (!nid) return
      const item: HitlItem = {
        task_id: String(d.task_id || taskId.value),
        node_id: nid,
        reason: String(d.reason || '等待人工介入'),
        current_prompt: String(d.current_prompt || ''),
        extra_constraints: String(d.extra_constraints || ''),
        current_agent_id: (d.current_agent_id as string) || null,
        retry_history: (d.retry_history as string[]) || [],
        affected_downstream: (d.affected_downstream as string[]) || [],
        snapshot_time: d.snapshot_time as string | undefined,
        completed_upstream_count: computeCompletedUpstreamCount(nid),
      }
      upsertNodeData(nid, { status: 'WAITING_HUMAN', hitl_reason: item.reason, runStartedAt: null })
      enqueueHitl(item)
      pushLog('hitl', `节点 ${nid} 挂起等待人工介入：${item.reason.slice(0, 60)}`, '#f59e0b', nid)
      // §5.1: auto popup if no modal currently open, else notification with click-to-open
      if (!hitlModalOpen.value) {
        openHitlForNode(nid)
      } else if (activeHitlNodeId.value !== nid) {
        ElNotification({
          title: `另一节点 ${nid} 也进入挂起`,
          message: '点击此通知可直接切换到该节点的 HITL 处理窗口',
          type: 'warning',
          duration: 0,
          onClick: () => {
            openHitlForNode(nid)
          },
        })
      }
    })

    bind('hitl_resolved', (d) => {
      const nid = String(d.node_id || '')
      removeFromHitlQueue(nid)
      upsertNodeData(nid, { status: 'READY', blocked_by_hitl: false, hitl_reason: null })
      pushLog('resume', `节点 ${nid} 已恢复，正在局部重跑调度`, '#16a34a', nid)
      ElNotification({
        title: '断点续传已触发',
        message: `节点 ${nid} 已恢复执行（不影响已完成的上游与其他分支）`,
        type: 'success',
        duration: 4000,
      })
      if (hitlQueue.value.length > 0 && !hitlModalOpen.value) {
        openHitlForNode(hitlQueue.value[0].node_id)
      }
    })

    bind('agent_metrics', (d) => {
      const arr = (d.agents as AgentMetric[]) || []
      mergeAgents(arr, true)
    })

    bind('task_finished', (d) => {
      jobSummary.value.status = String(d.status || jobSummary.value.status)
      jobSummary.value.makespan_sec = Number(d.makespan_sec || 0)
      jobSummary.value.total_tokens = Number(d.total_tokens || jobSummary.value.total_tokens)
      jobSummary.value.cost_yuan = Number(d.cost_yuan || jobSummary.value.cost_yuan)
      pushLog(
        'finish',
        `任务终态 ${jobSummary.value.status}：耗时 ${jobSummary.value.makespan_sec.toFixed(1)}s，Token ${jobSummary.value.total_tokens}，成本 ¥${jobSummary.value.cost_yuan.toFixed(4)}`,
        jobSummary.value.status === 'SUCCESS' ? '#16a34a' : '#dc2626',
      )
      ElNotification({
        title: `Job ${jobSummary.value.status}`,
        message: `耗时 ${jobSummary.value.makespan_sec.toFixed(1)}s ｜ Token ${jobSummary.value.total_tokens} ｜ 成本 ¥${jobSummary.value.cost_yuan.toFixed(4)}`,
        type: jobSummary.value.status === 'SUCCESS' ? 'success' : 'warning',
        duration: 6000,
      })
      setTimeout(() => void reconcileFromSnapshot(), 400)
    })

    bind('fault_injected', (d) => {
      pushLog('fault', `已向节点 ${d.node_id} 注入故障（模式 ${d.mode}）`, '#dc2626', String(d.node_id))
    })
  }

  function statusLogColor(st: string): string {
    switch (st) {
      case 'SUCCESS':
        return '#16a34a'
      case 'RUNNING':
        return '#2563eb'
      case 'FAILED':
        return '#dc2626'
      case 'WAITING_HUMAN':
        return '#f59e0b'
      default:
        return '#475569'
    }
  }

  function computeCompletedUpstreamCount(nid: string): number {
    const target = nodes.value.find((n) => n.id === nid)
    if (!target) return 0
    const deps = (target.data.depends_on as string[]) || []
    const visited = new Set<string>()
    const stack = [...deps]
    while (stack.length) {
      const cur = stack.pop()!
      if (visited.has(cur)) continue
      visited.add(cur)
      const u = nodes.value.find((n) => n.id === cur)
      if (u) stack.push(...(((u.data.depends_on as string[]) || [])))
    }
    let cnt = 0
    for (const id of visited) {
      const u = nodes.value.find((n) => n.id === id)
      if (u?.data.status === 'SUCCESS') cnt++
    }
    return cnt
  }

  function mergeAgents(arr: AgentMetric[], fromSse = false) {
    const prevMap = new Map(agents.value.map((a) => [a.agent_id, a]))
    agents.value = arr.map((a) => ({ ...prevMap.get(a.agent_id), ...a }))
    const now = Date.now()
    if (now - lastRepPointAt >= (fromSse ? 1200 : 3500)) {
      lastRepPointAt = now
      const vals: Record<string, number> = {}
      for (const a of agents.value) vals[a.agent_id] = Number(a.reputation)
      repHistory.value = [
        ...repHistory.value.slice(-44),
        { ts: nowTime(), values: vals },
      ]
    }
  }

  async function refreshAgents() {
    try {
      const arr = await api.listAgents()
      mergeAgents(arr, false)
    } catch {
      /* silent */
    }
  }

  function stopSse() {
    if (es) {
      es.close()
      es = null
    }
    sseConnected.value = false
  }

  function startBackgroundPolling() {
    if (pollTimer) window.clearInterval(pollTimer)
    pollTimer = window.setInterval(() => {
      void refreshAgents()
    }, 10000)
  }

  function stopBackgroundPolling() {
    if (pollTimer) {
      window.clearInterval(pollTimer)
      pollTimer = null
    }
  }

  function resetPositionsAndRelayout() {
    if (!taskId.value || nodes.value.length === 0) return
    try {
      localStorage.removeItem(positionKey(taskId.value))
    } catch {
      /* ignore */
    }
    const rawList = nodes.value.map((n) => n.data as unknown as NodeDataModel)
    const { nodes: laid } = computeLayout(rawList, rawEdges.value)
    nodes.value = laid
  }

  function handleNodeDragStop(nodeId: string, position: { x: number; y: number }) {
    if (taskId.value) savePosition(taskId.value, nodeId, position)
  }

  function enqueueHitl(item: HitlItem) {
    const idx = hitlQueue.value.findIndex((h) => h.node_id === item.node_id)
    if (idx >= 0) {
      const next = [...hitlQueue.value]
      next[idx] = { ...item, draftGoal: next[idx].draftGoal, draftConstraints: next[idx].draftConstraints }
      hitlQueue.value = next
    } else {
      hitlQueue.value = [...hitlQueue.value, item]
    }
  }

  function removeFromHitlQueue(nodeId: string) {
    hitlQueue.value = hitlQueue.value.filter((h) => h.node_id !== nodeId)
  }

  function openHitlForNode(nodeId: string) {
    activeHitlNodeId.value = nodeId
    hitlModalOpen.value = true
  }

  function openNextHitl(preferAfterNodeId?: string) {
    if (hitlQueue.value.length === 0) {
      hitlModalOpen.value = false
      activeHitlNodeId.value = null
      return
    }
    let candidate = hitlQueue.value[0]
    if (preferAfterNodeId && hitlQueue.value.length > 1) {
      const others = hitlQueue.value.filter((h) => h.node_id !== preferAfterNodeId)
      if (others.length > 0) candidate = others[0]
    }
    openHitlForNode(candidate.node_id)
  }

  function closeHitlModalAndAdvance(justClosedNodeId?: string) {
    hitlModalOpen.value = false
    activeHitlNodeId.value = null
    // §8.3: after closing/resuming one, auto-check remaining queue items (other nodes)
    const remainingOthers = hitlQueue.value.filter((h) => h.node_id !== justClosedNodeId)
    if (remainingOthers.length > 0) {
      window.setTimeout(() => {
        if (!hitlModalOpen.value) openHitlForNode(remainingOthers[0].node_id)
      }, 250)
    }
  }

  function restoreLastTaskId(): string | null {
    try {
      return localStorage.getItem(LAST_TASK_KEY)
    } catch {
      return null
    }
  }

  return {
    taskId,
    nodes,
    edges,
    rawEdges,
    agents,
    jobSummary,
    hitlQueue,
    activeHitlNodeId,
    activeHitlItem,
    hitlModalOpen,
    selectedNodeId,
    sseConnected,
    lastEventId,
    eventLogs,
    repHistory,
    isLoadingSnapshot,
    totalNodes,
    successCount,
    terminalCount,
    progressPercent,
    openTask,
    reconcileFromSnapshot,
    refreshAgents,
    connectSse,
    stopSse,
    startBackgroundPolling,
    stopBackgroundPolling,
    upsertNodeData,
    upsertNodeStatus: upsertNodeData,
    handleNodeDragStop,
    resetPositionsAndRelayout,
    enqueueHitl,
    removeFromHitlQueue,
    openHitlForNode,
    openNextHitl,
    closeHitlModalAndAdvance,
    saveDraft: (nodeId: string, patch: Partial<HitlItem>) =>
      saveHitlDraft(taskId.value, nodeId, patch),
    restoreLastTaskId,
    pushLog,
  }
})
