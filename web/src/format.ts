import type { LabelValue, Run, RunStatus, Template } from './api'

export const statusNames: Record<RunStatus, string> = {
  queued: '排队中', running: '运行中', completed: '已结束', stopped: '已停止', failed: '失败',
}
export const safetyNames: Record<LabelValue, string> = { safe: '安全', unsafe: '不安全', unknown: '未知' }
export const active = (run: Run) => run.status === 'queued' || run.status === 'running'
export const ttc = (value: number | null) => value == null ? '—' : `${value.toFixed(2)} s`
export const yesNo = (value: boolean | null) => value == null ? '—' : value ? '是' : '否'
export const shortId = (id: string) => id.slice(0, 8)
export const time = (value: string) => value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'
export const message = (error: unknown) => error instanceof Error ? error.message : String(error)
export const templateName = (item: Template) => {
  const title = item.json_schema.title
  return title && title !== 'ScenarioSpec' ? title : item.template_id
}
