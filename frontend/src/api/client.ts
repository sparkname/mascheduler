import type {
  AgentMetric,
  BenchmarkCase,
  BenchmarkReport,
  TaskListItem,
  TaskSnapshot,
} from '../types'

const BASE = '/api'

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const resp = await fetch(`${BASE}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
  })
  if (!resp.ok) {
    let detail = `${resp.status} ${resp.statusText}`
    try {
      const body = await resp.json()
      detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail ?? body)
    } catch {
      /* keep default detail */
    }
    const err = new Error(detail) as Error & { status?: number }
    err.status = resp.status
    throw err
  }
  return resp.json() as Promise<T>
}

export interface ResumeBody {
  node_id: string
  goal_description?: string
  extra_constraints?: string
  manual_agent_id?: string
  model_tier?: 'main' | 'pro' | 'light'
  extra_timeout_sec?: number
  force_rerun_downstream?: boolean
}

export interface CreateTaskBody {
  requirement: string
  policy: string
  weights_override?: Record<string, number> | null
  auto_start: boolean
  preset_dag_id?: string | null
}

export interface BenchmarkRunBody {
  policies: string[]
  case_ids: string[]
  repeat: number
  concurrency: number
  cache_enabled: boolean
  auto_hitl: boolean
  max_retries: number
  inner_max_concurrency?: number
}

export const api = {
  health: () => request<Record<string, boolean>>('/health'),
  listTasks: (includeBenchmark = false) =>
    request<TaskListItem[]>(`/tasks?include_benchmark=${includeBenchmark}`),
  createTask: (body: CreateTaskBody) =>
    request<{ task_id: string; status: string }>('/tasks', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getTask: (taskId: string) => request<TaskSnapshot>(`/tasks/${taskId}`),
  startTask: (taskId: string) =>
    request<{ ok: boolean }>(`/tasks/${taskId}/start`, { method: 'POST' }),
  suspendNode: (taskId: string, nodeId: string, reason: string) =>
    request<{ node_id: string; status: string }>(
      `/tasks/${taskId}/nodes/${nodeId}/suspend`,
      { method: 'POST', body: JSON.stringify({ reason }) },
    ),
  resumeTask: (taskId: string, body: ResumeBody) =>
    request<{ ok: boolean; rerun_scope?: string[]; status?: string }>(`/tasks/${taskId}/resume`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  injectFault: (taskId: string, nodeId: string, mode = 'always_fail_tests') =>
    request<{ ok: boolean }>(`/tasks/${taskId}/inject_fault`, {
      method: 'POST',
      body: JSON.stringify({ node_id: nodeId, mode }),
    }),
  listAgents: () => request<AgentMetric[]>('/agents'),
  listBenchmarkCases: () => request<BenchmarkCase[]>('/benchmark/cases'),
  startBenchmark: (body: BenchmarkRunBody) =>
    request<{ batch_id: string; status: string; total_planned: number }>('/benchmark/run', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  getBenchmarkRuns: (batchId?: string | null) =>
    request<BenchmarkReport>(`/benchmark/runs${batchId ? `?batch_id=${encodeURIComponent(batchId)}` : ''}`),
}
