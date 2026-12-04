export interface Page<T> {
  items: T[]
  offset: number
  limit: number
}

export interface RequirementDraft {
  code: string
  title: string
  description: string
  category: string
  priority: string
  source: string
}

export interface Requirement extends RequirementDraft {
  id: string
  requirement_id: string
  version: number
  archived: boolean
  created_at: string
}

type Parameter = string | number | boolean | null
export type Spec = { template_id: string; template_version: string; [key: string]: unknown }

export interface Field {
  path: string
  label: string
  unit?: string | null
  default: Parameter
  minimum?: number | null
  maximum?: number | null
  editable?: boolean
}

export interface Schema {
  title?: string
  type?: string
  $ref?: string
  $defs?: Record<string, Schema>
  properties?: Record<string, Schema>
  items?: Schema
  anyOf?: Schema[]
  enum?: Parameter[]
  minLength?: number
  maxLength?: number
  minimum?: number
  maximum?: number
  exclusiveMinimum?: number
  exclusiveMaximum?: number
  'x-cross-field-rules'?: string[]
  'x-cross-field-hints'?: string[]
}

export interface Template {
  template_id: string
  template_version: string
  json_schema: Schema
  form_fields: Field[]
}

export interface Scene {
  id: string
  scenario_id: string
  version: number
  template_id: string
  template_version: string
  fingerprint: string
  spec: Spec
  created_at: string
}

export type RunStatus = 'queued' | 'running' | 'completed' | 'failed' | 'stopped'
export type LabelValue = 'safe' | 'unsafe' | 'unknown'

export interface SafetyLabel {
  id: string
  revision: number
  value: LabelValue
  auto_value: LabelValue
  auto_threshold_s: number
  auto_algorithm_version: string
  manual_operator: string | null
  manual_reason: string | null
}

export interface Run {
  run_id: string
  scenario_version_id: string
  scenario_id?: string
  scenario_version?: number
  status: RunStatus
  visualize: boolean
  stop_requested: boolean
  sim_time_s: number
  finished_at: string | null
  created_at: string
  error: string | null
  min_ttc: number | null
  collision: boolean | null
  out_of_road: boolean | null
  completed: boolean | null
  event_occurred: boolean | null
  valid: boolean | null
  validity_reason: string | null
  termination_reason: string | null
  trajectory_sha256: string | null
  seed: number | null
  policy_version: string | null
  metrics_version: string | null
  metadrive_version: string | null
  metadrive_sha: string | null
  steps: number | null
  label: SafetyLabel | null
}

export interface Link {
  id: string
  requirement_version_id: string
  scenario_version_id: string
  status: 'current' | 'stale'
}

export interface TraceLink extends Link {
  verification_status: 'pending' | 'verified' | 'unavailable'
}

export interface RequirementTrace {
  requirement: Requirement
  links: TraceLink[]
  scenes: Scene[]
  runs: Run[]
}

export interface SceneTrace {
  scenario: Scene
  links: TraceLink[]
  requirements: Requirement[]
  runs: Run[]
}

interface VehicleState {
  position: number[]
  collision?: boolean
}

export interface Trajectory {
  steps: { sim_time_s: number; ego: VehicleState; actors: Record<string, VehicleState> }[]
}

export interface ModelJob {
  id: string
  status: string
  model_version: string | null
  metrics: { validation_mae?: number; covered_templates?: string[] } | null
  covered_patterns: string[] | null
  error: string | null
}

export interface ExperimentRound {
  round: number
  model_version: string
  simulations: number
  valid_count: number
  valid_rate: number
  discoveries: number
  collisions: number
  simulations_per_discovery: number | null
  diversity: number
  training_sample_count: number | null
  validation_mae: number | null
  validation_low_ttc_recall: number | null
}

export interface ExperimentJob {
  id: string
  model_job_id: string
  status: string
  config: { rounds: number; per_template: number; seed: number; smoke: boolean }
  report: { smoke: boolean; guided: ExperimentRound[]; random: ExperimentRound[];
    frozen_mae: { guided: number | null; random: number | null } } | null
  error: string | null
}

type Query = Record<string, string | number | boolean | null | undefined>
type ErrorDetail = { loc: (string | number)[]; msg: string }
const errorMessages: Record<string, string> = {
  unknown_template: '模板或版本未注册', invalid_parameters: '参数未通过校验',
  invalid_bundle: '场景包无效', visual_run_busy: '已有可视化任务，请等待它结束后重试',
  not_found: '未找到记录', conflict: '记录与现有数据冲突', evidence_integrity: '证据完整性校验失败',
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api${path}`, options)
  } catch {
    throw new Error('无法连接后端，请检查 API 是否已启动。')
  }
  if (!response.ok) {
    const { error } = await response.json().catch(() => ({})) as {
      error?: { code: string; message: string; details?: ErrorDetail[] }
    }
    const details = error?.details?.map(item => `${item.loc.join('.') || '场景'} ${item.msg}`).join('；')
    const summary = error ? errorMessages[error.code] ?? error.message : `请求失败（HTTP ${response.status}）`
    const explanation = details || (error?.message === summary ? '' : error?.message)
    throw new Error(explanation ? `${summary} · ${explanation}` : summary)
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}

function query(path: string, values: Query) {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(values)) {
    if (value !== '' && value != null) params.set(name, String(value))
  }
  return `${path}?${params}`
}

function save<T>(path: string, data: unknown, method = 'POST') {
  return request<T>(path, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })
}

const segment = encodeURIComponent
const scenario = (id: string) => `/scenarios/${segment(id)}`
const run = (id: string) => `/runs/${segment(id)}`
const requirement = (id: string) => `/requirements/${segment(id)}`
const version = (id: string, versionId: string) => `${scenario(id)}/versions/${segment(versionId)}`

export const api = {
  trainModel: (data: { training_run_ids: string[]; frozen_scenario_ids: string[];
    seed: number; max_iter_candidates: number[] }) => save<ModelJob>('/models/train', data),
  model: (id: string) => request<ModelJob>(`/models/${segment(id)}`),
  experiments: () => request<ExperimentJob[]>('/experiments'),
  createExperiment: (data: { model_id: string; rounds: number; per_template: number;
    seed: number; smoke: boolean }) => save<ExperimentJob>('/experiments', data),
  experiment: (id: string) => request<ExperimentJob>(`/experiments/${segment(id)}`),
  requirements: (filters: Query) => request<Page<Requirement>>(query('/requirements', filters)),
  requirement: (id: string) => request<Requirement>(requirement(id)),
  requirementVersions: (id: string, filters: Query) => request<Page<Requirement>>(query(`${requirement(id)}/versions`, filters)),
  createRequirement: (draft: RequirementDraft) => save<Requirement>('/requirements', draft),
  reviseRequirement: (id: string, draft: Omit<RequirementDraft, 'code'>) => save<Requirement>(requirement(id), draft, 'PATCH'),
  archiveRequirement: (id: string) => request<void>(requirement(id), { method: 'DELETE' }),
  templates: () => request<Template[]>('/templates'),
  sample: (id: string, count: number, seed: number) => save<Spec[]>(`/templates/${segment(id)}/sample`, { count, seed }),
  scenarios: (filters: Query) => request<Page<Scene>>(query('/scenarios', filters)),
  scenario: (id: string) => request<Scene>(scenario(id)),
  sceneVersions: (id: string, filters: Query) => request<Page<Scene>>(query(`${scenario(id)}/versions`, filters)),
  sceneVersion: (id: string, versionId: string) => request<Scene>(version(id, versionId)),
  createScene: (spec: Spec, id?: string) => save<Scene>(id ? `${scenario(id)}/versions` : '/scenarios', spec),
  link: (requirementVersionId: string, sceneVersionId: string) => save<Link>('/scenarios/links', {
    requirement_version_id: requirementVersionId, scenario_version_id: sceneVersionId,
  }),
  importScene: (file: File, id?: string) => request<Scene>(query('/scenarios/import', { scenario_id: id }), {
    method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: file,
  }),
  exportScene: (id: string, versionId: string) => `/api${version(id, versionId)}/export`,
  runs: (filters: Query) => request<Page<Run>>(query('/runs', filters)),
  run: (id: string) => request<Run>(run(id)),
  start: (sceneVersionId: string, visualize: boolean) => save<Run>('/runs', { scenario_version_id: sceneVersionId, visualize }),
  stop: (id: string) => request<Run>(`${run(id)}/stop`, { method: 'POST' }),
  trajectory: (id: string) => request<Trajectory>(`${run(id)}/trajectory`),
  labels: (id: string) => request<SafetyLabel[]>(`${run(id)}/labels`),
  label: (id: string, value: 'safe' | 'unsafe', operator: string, reason: string) => save<SafetyLabel>('/labels', {
    run_id: id, value, operator, reason,
  }),
  requirementTrace: (id: string) => request<RequirementTrace>(`/trace${requirement(id)}`),
  sceneTrace: (id: string) => request<SceneTrace>(`/trace${scenario(id)}`),
  frames: (id: string) => `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}/api${run(id)}/frames`,
}
