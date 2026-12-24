export type NodeStatusValue =
  | 'PENDING'
  | 'READY'
  | 'RUNNING'
  | 'WAITING_HUMAN'
  | 'SUCCESS'
  | 'FAILED'
  | 'SKIPPED'

export interface NodeDataModel {
  node_id: string
  title: string
  goal_description: string
  required_tags?: string[]
  aux_tags?: string[]
  preferred_role?: string | null
  depends_on?: string[]
  extra_constraints?: string
  manual_agent_id?: string | null
  model_tier?: string
  max_retries: number
  retry_count: number
  timeout_sec?: number
  status: NodeStatusValue
  context_version?: number
  assigned_agent_id?: string | null
  critic_score?: number | null
  blocked_by_hitl?: boolean
  output_ref?: string | null
  hitl_reason?: string | null
  depth?: number
  run_count?: number
  dispatch_count?: number
  output_summary?: string | null
  duration_sec?: number | null
  started_at?: string | null
  finished_at?: string | null
  [key: string]: unknown
}

export interface EdgeModel {
  source: string
  target: string
}

export interface HitlItem {
  task_id: string
  node_id: string
  reason: string
  current_prompt: string
  extra_constraints: string
  current_agent_id: string | null
  retry_history: string[]
  affected_downstream: string[]
  snapshot_time?: string
  upstream_count?: number
  completed_upstream_count?: number
  // Local draft fields
  draftGoal?: string
  draftConstraints?: string
}

export interface AgentMetric {
  agent_id: string
  role: string
  tags?: string[]
  aux_tags?: string[]
  max_slots: number
  used_slots: number
  reputation: number
  success_rate: number
  success_cnt?: number
  fail_cnt?: number
  current_node_id?: string | null
}

export interface JobSummary {
  task_id: string
  requirement: string
  status: string
  policy: string
  total_tokens: number
  cost_yuan: number
  makespan_sec: number
  benchmark_batch_id?: string | null
  case_id?: string | null
}

export interface TaskSnapshot extends JobSummary {
  started_at: string | null
  finished_at: string | null
  config_snapshot?: Record<string, unknown>
  depths: Record<string, number>
  edges: EdgeModel[]
  nodes: NodeDataModel[]
  hitl_snapshots: Record<string, Partial<HitlItem> & { current_prompt?: string }>
  last_event_id: string | null
}

export interface TaskListItem {
  task_id: string
  requirement: string
  status: string
  policy: string
  total_tokens: number
  cost_yuan: number
  created_at: string | null
}

export interface BenchmarkCase {
  id: string
  case_id: string
  title: string
  level: 'easy' | 'medium' | 'hard'
  level_label: string
  kind: string
  expected_file: string
  requirement: string
  has_frozen_dag: boolean
}

export interface BenchmarkRunRow {
  batch_id: string
  policy: string
  case_id: string
  repeat_idx: number
  success: boolean
  case_score: number
  first_pass_rate: number
  makespan_sec: number
  total_tokens: number
  cost_yuan: number
  jain_index: number
  task_id?: string | null
  metrics_json?: Record<string, unknown>
  created_at?: string | null
}

export interface PolicyStat {
  policy: string
  runs: number
  success_rate: number
  success_rate_std: number
  makespan_mean: number
  makespan_std: number
  tokens_mean: number
  tokens_std: number
  jain_mean: number
  jain_std: number
  case_score_mean: number
  case_score_std: number
  cost_sum: number
}

export interface BenchmarkReport {
  batch_id: string | null
  status: string
  total_planned: number
  completed_count: number
  policy_stats: PolicyStat[]
  runs: BenchmarkRunRow[]
  batches: Array<{
    batch_id: string
    status: string
    total_planned: number
    policies: string[]
    case_ids: string[]
    repeat: number
    created_at: string
  }>
}

export interface EventLogItem {
  id: string
  time: string
  type: string
  message: string
  nodeId?: string
  color: string
}
