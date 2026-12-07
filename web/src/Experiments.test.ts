import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from './App.vue'

let localStorageDescriptor: PropertyDescriptor | undefined
beforeEach(() => {
  localStorageDescriptor = Object.getOwnPropertyDescriptor(window, 'localStorage')
  Object.defineProperty(window, 'localStorage', { configurable: true, value: { getItem: () => null } })
})
afterEach(() => {
  vi.unstubAllGlobals()
  if (localStorageDescriptor) Object.defineProperty(window, 'localStorage', localStorageDescriptor)
  else Reflect.deleteProperty(window, 'localStorage')
})

it('trains a model and displays an equal-budget experiment report', async () => {
  window.history.replaceState(null, '', '#/experiments')
  const requests: { path: string; body?: Record<string, unknown> }[] = []
  const model = { id: 'model-1', status: 'completed', metrics: { validation_mae: 0.4 },
    model_version: 'version-1', covered_patterns: ['cut_in@1.0'] }
  const experiment = { id: 'exp-1', status: 'completed', model_job_id: 'model-1',
    config: { rounds: 1, per_template: 1, seed: 8, smoke: true },
    report: { smoke: true, guided: [{ round: 1, simulations: 1, valid_count: 1, discoveries: 1,
      valid_rate: 1, collisions: 0, simulations_per_discovery: 1, diversity: 0.8, model_version: 'version-1',
      training_sample_count: 5, validation_mae: 0.4, validation_low_ttc_recall: 0.75 }],
    random: [{ round: 1, simulations: 1, valid_count: 1, discoveries: 0,
      valid_rate: 1, collisions: 0, simulations_per_discovery: null, diversity: 0.5, model_version: 'version-1',
      training_sample_count: 4, validation_mae: 0.5, validation_low_ttc_recall: null }],
    frozen_mae: { guided: 0.3, random: 0.6 } } }
  vi.stubGlobal('fetch', vi.fn(async (input: string, options?: RequestInit) => {
    const path = input.split('?')[0]
    const body = typeof options?.body === 'string' ? JSON.parse(options.body) : undefined
    requests.push({ path, body })
    const result = path === '/api/models/train' || path === '/api/models/model-1' ? model
      : path === '/api/experiments' && options?.method === 'POST' ? experiment
      : path === '/api/experiments/exp-1' ? experiment
      : path === '/api/experiments' ? [experiment] : null
    return new Response(JSON.stringify(result))
  }))
  const app = mount(App)
  await flushPromises()
  expect(app.text()).toContain('模型训练与实验')
  await app.find('[name="training_run_ids"]').setValue('run-1, run-2')
  await app.find('[name="frozen_scenario_ids"]').setValue('frozen-1')
  await app.find('[data-testid="train-model"]').trigger('submit')
  await flushPromises()
  expect(requests.find(item => item.path === '/api/models/train')?.body?.training_run_ids)
    .toEqual(['run-1', 'run-2'])
  await app.find('[name="model_id"]').setValue('model-1')
  await app.find('[data-testid="create-experiment"]').trigger('submit')
  await flushPromises()
  expect(app.text()).toContain('冻结测试 MAE')
  expect(app.text()).toContain('模型选择')
  expect(app.text()).toContain('随机对照')
  expect(app.text()).toContain('有效率')
  expect(app.text()).toContain('0.3')
  expect(app.find('[data-testid="smoke-report-badge"]').text()).toContain('缩小预算烟测')
  expect(app.text()).toContain('训练样本')
  expect(app.text()).toContain('低 TTC 召回')
  expect(app.text()).toContain('75.0%')
  app.unmount()
})
