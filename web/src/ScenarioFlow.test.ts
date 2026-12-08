import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App.vue'

const requirement = {
  id: 'req-v1', requirement_id: 'req-1', version: 1, code: 'SR-007', title: '切入安全',
  description: '', category: 'general', priority: 'medium', source: '', archived: false,
}
const template = {
  template_id: 'test_fourth', template_version: '1.0',
  json_schema: { title: '测试注册类别', properties: { seed: { type: 'integer' } },
    'x-cross-field-rules': ['event_spec.start_s + event_spec.duration_s <= map_spec.duration_s'] },
  form_fields: [{ path: 'seed', label: '试验种子', default: 42, minimum: 1, maximum: 99, editable: true },
    { path: 'actor_specs.0.longitudinal_gap_m', label: '试验间距', unit: 'm', default: 15,
      minimum: 5, maximum: 40, editable: true }],
}
const scene = {
  id: 'scene-v1', scenario_id: 'scene-1', version: 1, template_id: 'test_fourth',
  template_version: '1.0', spec: { template_id: 'test_fourth', template_version: '1.0', seed: 7,
    actor_specs: [{ longitudinal_gap_m: 21 }] },
}
const initialRun = { id: 'run-007', run_id: 'run-007', scenario_version_id: scene.id,
  visualize: true, status: 'running', sim_time_s: 1.2, min_ttc: null, label: null }
const finishedRun = { ...initialRun, status: 'completed', sim_time_s: 10, min_ttc: 1.25,
  trajectory_sha256: 'digest', valid: true, event_occurred: true, collision: false,
  label: { revision: 1, value: 'unsafe', auto_value: 'unsafe', auto_threshold_s: 1.5 } }

class TestSocket extends EventTarget {
  static connections: TestSocket[] = []
  onopen: (() => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: (() => void) | null = null
  close = vi.fn()

  constructor(readonly url: string) {
    super()
    TestSocket.connections.push(this)
  }
}

let app: VueWrapper
let savedRequirements: typeof requirement[]
let savedScenes: typeof scene[]
let scenePageDelay: Promise<void> | undefined
let run: Record<string, unknown> | undefined
let labelHistoryFails: boolean
let linkStatus: 'current' | 'stale' | undefined
let verificationStatus: 'pending' | 'verified' | 'unavailable' | undefined
let requests: { path: string; method: string; body?: unknown }[]
let createObjectURL: ReturnType<typeof vi.fn>
let revokeObjectURL: ReturnType<typeof vi.fn>
let localStorageDescriptor: PropertyDescriptor | undefined

function open(hash: string) {
  window.history.replaceState(null, '', hash)
  window.dispatchEvent(new HashChangeEvent('hashchange'))
}

async function clickLink(label: string) {
  const target = app.findAll('a').find(item => item.text() === label)
  expect(target, label).toBeDefined()
  const href = target?.attributes('href')
  if (!href) throw new Error(`Missing link: ${label}`)
  open(href)
  await flushPromises()
}

beforeEach(() => {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  localStorageDescriptor = Object.getOwnPropertyDescriptor(window, 'localStorage')
  const storage = new Map<string, string>()
  Object.defineProperty(window, 'localStorage', { configurable: true, value: {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => { storage.set(key, value) },
  } })
  open('#/requirements')
  savedRequirements = []
  savedScenes = []
  scenePageDelay = undefined
  linkStatus = undefined
  verificationStatus = undefined
  labelHistoryFails = false
  TestSocket.connections = []
  requests = []
  run = undefined
  createObjectURL = vi.fn(() => 'blob:real-frame')
  revokeObjectURL = vi.fn()
  vi.stubGlobal('WebSocket', TestSocket)
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = createObjectURL
    static revokeObjectURL = revokeObjectURL
  })
  vi.stubGlobal('fetch', vi.fn(async (input: string, options?: RequestInit) => {
    const path = input.split('?')[0]
    const method = options?.method ?? 'GET'
    const body = typeof options?.body === 'string' ? JSON.parse(options.body) : undefined
    requests.push({ path, method, body })
    const page = (items: unknown[]) => ({ items, limit: 25, offset: 0 })
    const json = (data: unknown) => new Response(JSON.stringify(data))
    if (path === '/api/requirements' && method === 'POST') {
      savedRequirements.push(requirement)
      return json(requirement)
    }
    if (path === '/api/requirements') return json(page(savedRequirements))
    if (path === '/api/requirements/req-1') return json(requirement)
    if (path === '/api/templates') return json([template])
    if (path === '/api/templates/test_fourth/sample') return json([scene.spec])
    if (path === '/api/scenarios' && method === 'POST') {
      savedScenes.push(scene)
      return json(scene)
    }
    if (path === '/api/scenarios') {
      const params = new URL(input, 'http://local').searchParams
      const offset = Number(params.get('offset') ?? 0)
      const limit = Number(params.get('limit') ?? 25)
      if (offset && scenePageDelay) await scenePageDelay
      return json(page(savedScenes.slice(offset, offset + limit)))
    }
    if (path === '/api/scenarios/scene-1') return json(savedScenes[0] ?? scene)
    if (path.startsWith('/api/scenarios/scene-1/versions/')) return json(savedScenes.find(item => path.endsWith(`/${item.id}`)))
    if (path === '/api/scenarios/scene-1/versions') return json(page(savedScenes))
    if (path === '/api/scenarios/links') {
      linkStatus = 'current'
      return json({ status: linkStatus })
    }
    if (path === '/api/runs' && method === 'POST') {
      const runId = run ? 'run-008' : 'run-007'
      run = { ...initialRun, id: runId, run_id: runId, visualize: body.visualize }
      return json(run)
    }
    if (path === '/api/runs') return json(page(run ? [run] : []))
    if (path === '/api/runs/run-007') return json(run)
    if (path === '/api/runs/run-008') return json(run)
    if (path === '/api/runs/run-007/trajectory') return json({ steps: [
      { sim_time_s: 0, ego: { position: [0, 0] }, actors: {} },
      { sim_time_s: 1, ego: { position: [10, 3.5] }, actors: {} },
    ] })
    if (path === '/api/runs/run-007/labels') {
      return labelHistoryFails ? new Response('', { status: 503 }) : json([finishedRun.label])
    }
    if (path === '/api/labels' && method === 'POST') return json({
      ...finishedRun.label, revision: 2, manual_operator: '复核员', manual_reason: '已核查仿真证据',
    })
    if (path === '/api/trace/requirements/req-1' || path === '/api/trace/scenarios/scene-1') return json({
      requirement, requirements: [requirement], scenario: scene, scenes: savedScenes, runs: run ? [run] : [],
      links: linkStatus ? [{ id: 'link-1', requirement_version_id: requirement.id,
        scenario_version_id: scene.id, status: linkStatus,
        verification_status: verificationStatus ?? (linkStatus === 'current' && run?.valid ? 'verified' : 'pending'),
      }] : [],
    })
    throw new Error(`Unexpected request: ${method} ${path}`)
  }))
})

afterEach(() => {
  app?.unmount()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  if (localStorageDescriptor) Object.defineProperty(window, 'localStorage', localStorageDescriptor)
  else Reflect.deleteProperty(window, 'localStorage')
})

describe('Task 7 需求与仿真证据闭环', () => {
  it('侧栏可收起为图标导航并记住用户选择', async () => {
    app = mount(App)
    await flushPromises()

    expect(app.get('.shell').classes()).not.toContain('sidebar-collapsed')
    await app.get('[data-testid="sidebar-toggle"]').trigger('click')
    expect(app.get('.shell').classes()).toContain('sidebar-collapsed')
    expect(app.get('nav a[href="#/runs"]').attributes('aria-label')).toBe('仿真运行')
    expect(app.get('[data-testid="sidebar-toggle"]').attributes('aria-label')).toBe('展开导航栏')
    expect(window.localStorage.getItem('metadrive.sidebarCollapsed')).toBe('true')
    open('#/runs')
    await flushPromises()
    expect(app.get('nav a[href="#/runs"]').attributes('aria-current')).toBe('page')
    expect(app.get('.shell').classes()).toContain('sidebar-collapsed')

    app.unmount()
    app = mount(App)
    await flushPromises()
    expect(app.get('.shell').classes()).toContain('sidebar-collapsed')
    await app.get('[data-testid="sidebar-toggle"]').trigger('click')
    expect(app.get('.shell').classes()).not.toContain('sidebar-collapsed')
    expect(window.localStorage.getItem('metadrive.sidebarCollapsed')).toBe('false')
  })

  it('收起的侧栏悬停时临时展开，移开后恢复', async () => {
    app = mount(App)
    await flushPromises()
    await app.get('[data-testid="sidebar-toggle"]').trigger('click')
    expect(app.get('.shell').classes()).toContain('sidebar-collapsed')

    await app.get('aside.sidebar').trigger('mouseenter')
    expect(app.get('.shell').classes()).not.toContain('sidebar-collapsed')
    expect(window.localStorage.getItem('metadrive.sidebarCollapsed')).toBe('true')
    await app.get('aside.sidebar').trigger('mouseleave')
    expect(app.get('.shell').classes()).toContain('sidebar-collapsed')

    await app.get('aside.sidebar').trigger('mouseenter')
    await app.get('[data-testid="sidebar-toggle"]').trigger('click')
    await app.get('aside.sidebar').trigger('mouseleave')
    expect(app.get('.shell').classes()).not.toContain('sidebar-collapsed')
    expect(window.localStorage.getItem('metadrive.sidebarCollapsed')).toBe('false')
  })

  it('在场景选择弹层内翻页并保留跨页选择', async () => {
    savedScenes = Array.from({ length: 26 }, (_, index) => ({
      ...scene, id: `scene-v${index + 1}`, scenario_id: `scene-${index + 1}`,
    }))
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    expect(app.get('[role="listbox"]').findAll('[role="option"]')).toHaveLength(25)
    expect(app.get('[data-testid="scene-page-number"]').text()).toBe('第 1 页')
    await app.get('[data-testid="scene-next-page"]').trigger('click')
    await flushPromises()
    expect(app.get('[role="listbox"]').findAll('[role="option"]')).toHaveLength(1)
    expect(app.find('[data-testid="scene-option-scene-v1"]').exists()).toBe(false)
    expect(app.get('[data-testid="scene-page-number"]').text()).toBe('第 2 页')
    expect(app.get('[data-testid="scene-next-page"]').attributes('aria-disabled')).toBe('true')
    await app.get('[data-testid="scene-option-scene-v26"]').trigger('click')
    expect(app.find('[role="listbox"]').exists()).toBe(false)
    expect(app.get('[data-testid="scene-picker-trigger"]').text()).toContain('scene-26')
    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    await app.get('[data-testid="scene-previous-page"]').trigger('click')
    await flushPromises()
    expect(app.get('[role="listbox"]').findAll('[role="option"]')).toHaveLength(25)
    expect(app.get('[data-testid="scene-picker-trigger"]').text()).toContain('scene-26')
    await app.get('[role="listbox"]').trigger('keydown', { key: 'Escape' })
    await app.findAll('button').find(button => button.text() === '启动运行')?.trigger('click')
    await flushPromises()
    expect(requests).toContainEqual({ method: 'POST', path: '/api/runs', body: {
      scenario_version_id: 'scene-v26', visualize: false,
    } })
  })

  it('下一页按钮失去焦点时弹层保持打开', async () => {
    savedScenes = Array.from({ length: 26 }, (_, index) => ({
      ...scene, id: `scene-v${index + 1}`, scenario_id: `scene-${index + 1}`,
    }))
    let releasePage: () => void = () => {}
    scenePageDelay = new Promise<void>(resolve => { releasePage = resolve })
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    await app.get('[data-testid="scene-next-page"]').trigger('click')
    await app.get('.scene-picker').trigger('focusout', { relatedTarget: null })
    const stayedOpen = app.find('[role="listbox"]').exists()
    releasePage()
    await flushPromises()
    expect(stayedOpen).toBe(true)
    expect(app.get('[role="listbox"]').findAll('[role="option"]')).toHaveLength(1)
  })

  it('焦点移出场景选择区时关闭弹层', async () => {
    savedScenes = [scene]
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    document.body.dispatchEvent(new FocusEvent('focusin', { bubbles: true }))
    await flushPromises()
    expect(app.find('[role="listbox"]').exists()).toBe(false)
  })

  it('场景选择支持键盘确认与关闭', async () => {
    savedScenes = [scene, { ...scene, id: 'scene-v2', scenario_id: 'scene-2' }]
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    await app.get('[role="listbox"]').trigger('keydown', { key: 'ArrowDown' })
    await app.get('[role="listbox"]').trigger('keydown', { key: 'Enter' })
    expect(app.get('[data-testid="scene-picker-trigger"]').text()).toContain('scene-2')
    expect(app.find('[role="listbox"]').exists()).toBe(false)
    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    await app.get('[role="listbox"]').trigger('keydown', { key: 'Escape' })
    expect(app.find('[role="listbox"]').exists()).toBe(false)
  })

  it('焦点移到弹层内的翻页按钮时保持弹层打开', async () => {
    savedScenes = Array.from({ length: 26 }, (_, index) => ({
      ...scene, id: `scene-v${index + 1}`, scenario_id: `scene-${index + 1}`,
    }))
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    const next = app.get('[data-testid="scene-next-page"]')
    await app.get('[role="listbox"]').trigger('focusout', { relatedTarget: next.element })
    expect(app.find('[role="listbox"]').exists()).toBe(true)
    await app.get('[role="listbox"]').trigger('keydown', { key: 'Tab' })
    expect(app.find('[data-testid="scene-next-page"]').exists()).toBe(true)
  })

  it('从仿真运行首页选择场景后在本页观看可视化运行', async () => {
    savedScenes = [scene]
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    await app.get('[data-testid="scene-option-scene-v1"]').trigger('click')
    await app.findAll('button').find(button => button.text() === '可视化运行')?.trigger('click')
    await flushPromises()

    expect(requests).toContainEqual({ method: 'POST', path: '/api/runs', body: {
      scenario_version_id: scene.id, visualize: true,
    } })
    expect(window.location.hash).toBe('#/runs')
    expect(app.get('[data-testid="run-status"]').text()).toBe('运行中')
    expect(app.get('a[href="#/runs/run-007"]').text()).toBe('查看运行详情')
    const socket = TestSocket.connections[0]
    socket.onmessage?.(new MessageEvent('message', { data: new Blob(['jpeg']) }))
    await flushPromises()
    expect(app.get('img[alt="MetaDrive 实时俯视画面"]').attributes('src')).toBe('blob:real-frame')
    expect(app.find('form[aria-label="筛选运行"]').exists()).toBe(true)
  })

  it('从仿真运行首页启动无画面运行并在下方保留历史记录', async () => {
    savedScenes = [scene]
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await app.get('[data-testid="scene-picker-trigger"]').trigger('click')
    await app.get('[data-testid="scene-option-scene-v1"]').trigger('click')
    await app.findAll('button').find(button => button.text() === '启动运行')?.trigger('click')
    await flushPromises()

    expect(requests).toContainEqual({ method: 'POST', path: '/api/runs', body: {
      scenario_version_id: scene.id, visualize: false,
    } })
    expect(window.location.hash).toBe('#/runs')
    expect(app.get('[data-testid="run-status"]').text()).toBe('运行中')
    expect(app.find('.live-panel').exists()).toBe(false)
    expect(TestSocket.connections).toHaveLength(0)
    const history = app.get('section[aria-label="运行历史"]')
    expect(app.get('.run-strip').element.compareDocumentPosition(history.element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(app.text()).toContain('运行历史')
  })

  it('从运行历史进入详情后可直接重新可视化运行同一场景版本', async () => {
    run = finishedRun
    open('#/runs')
    app = mount(App)
    await flushPromises()

    await clickLink('run-007')
    expect(app.get('h1').text()).toBe('仿真运行详情')
    expect(app.get('[data-testid="rerun-visual"]').text()).toBe('可视化运行')
    await app.get('[data-testid="rerun-visual"]').trigger('click')
    await flushPromises()

    expect(requests).toContainEqual({ method: 'POST', path: '/api/runs', body: {
      scenario_version_id: 'scene-v1', visualize: true,
    } })
    expect(window.location.hash).toBe('#/runs/run-008')
    await vi.waitFor(() => expect(app.get('.page-header .mono').text()).toContain('run-008'))
    await flushPromises()
    expect(app.get('[data-testid="run-status"]').text()).toBe('运行中')
    expect(TestSocket.connections.at(-1)?.url).toMatch(/\/api\/runs\/run-008\/frames$/)
    TestSocket.connections.at(-1)?.onmessage?.(new MessageEvent('message', { data: new Blob(['jpeg']) }))
    await flushPromises()
    expect(app.get('img[alt="MetaDrive 实时俯视画面"]').attributes('src')).toBe('blob:real-frame')
  })

  it('没有场景时引导先创建场景', async () => {
    open('#/runs')
    app = mount(App)
    await flushPromises()

    expect(app.get('main a[href="#/scenarios"]').text()).toBe('前往参数化场景')
    expect(app.find('[role="listbox"]').exists()).toBe(false)
  })

  it('通过注册元数据创建场景、显示对应运行的俯视帧，并回到需求证据', async () => {
    app = mount(App)
    await flushPromises()
    await app.get('[data-testid="new-requirement"]').trigger('click')
    await app.get('[name="code"]').setValue(requirement.code)
    await app.get('[name="title"]').setValue(requirement.title)
    await app.get('[data-testid="requirement-form"]').trigger('submit')
    await flushPromises()
    expect(app.text()).toContain('SR-007')
    await clickLink('生成关联场景')
    await app.get('[name="template_id"]').setValue(template.template_id)
    expect(app.text()).toContain('测试注册类别')
    expect(app.text()).toContain('试验间距')
    await app.get('[name="seed"]').setValue('100')
    await app.get('[data-testid="scenario-form"]').trigger('submit')
    expect(app.text()).toContain('试验种子不能大于 99')
    expect(savedScenes).toHaveLength(0)
    await app.get('[name="seed"]').setValue('7')
    await app.get('[name="actor_specs.0.longitudinal_gap_m"]').setValue('21')
    await app.get('[data-testid="scenario-form"]').trigger('submit')
    await flushPromises()
    expect(requests).toContainEqual({ method: 'POST', path: '/api/scenarios', body: scene.spec })
    expect(requests).toContainEqual({ method: 'POST', path: '/api/scenarios/links', body: {
      requirement_version_id: requirement.id, scenario_version_id: scene.id,
    } })
    expect(app.text()).toContain('场景版本 v1')
    await clickLink('场景追溯')
    expect(app.text()).toContain('待复验')
    await clickLink('查看场景版本 v1')
    await app.get('[data-testid="visual-run"]').trigger('click')
    await flushPromises()
    expect(requests).toContainEqual({ method: 'POST', path: '/api/runs', body: {
      scenario_version_id: scene.id, visualize: true,
    } })
    expect(app.text()).toContain('run-007')
    const socket = TestSocket.connections[0]
    expect(socket.url).toMatch(/\/api\/runs\/run-007\/frames$/)
    socket.onopen?.()
    socket.onmessage?.(new MessageEvent('message', { data: new Blob(['jpeg']) }))
    await flushPromises()
    expect(app.get('img[alt="MetaDrive 实时俯视画面"]').attributes('src')).toBe('blob:real-frame')
    socket.onclose?.(new CloseEvent('close', { code: 1006 }))
    await flushPromises()
    expect(app.text()).toContain('正在重连')
    await vi.waitFor(() => expect(TestSocket.connections).toHaveLength(2), { timeout: 2000 })
    expect(TestSocket.connections[1].url).toBe(socket.url)
    run = finishedRun
    await vi.waitFor(() => expect(app.text()).toContain('查看结果'), { timeout: 2500 })
    await clickLink('查看结果')
    expect(app.text()).toContain('最小 TTC')
    expect(app.text()).toContain('1.25 s')
    expect(app.text()).toContain('不安全')
    expect(app.get('canvas').attributes('aria-label')).toBe('二维俯视轨迹')
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:real-frame')
    await clickLink('场景追溯')
    expect(app.text()).toContain('已验证')
    await clickLink('SR-007')
    expect(app.text()).toContain('run-007')
    expect(app.text()).toContain('已验证')
    linkStatus = 'stale'
    open('#/requirements')
    await flushPromises()
    expect(app.text()).toContain('SR-007')
    await clickLink('需求追溯')
    expect(app.text()).toContain('待复验')
    await clickLink('返回需求列表')
    expect(app.text()).toContain('SR-007')
  })

  it('从批量变体排队无画面运行', async () => {
    open('#/scenarios')
    app = mount(App)
    await flushPromises()
    await app.get('[name="template_id"]').setValue(template.template_id)
    await app.get('[data-testid="batch-form"]').trigger('submit')
    await flushPromises()
    expect(app.text()).toContain('生成并运行')
    await app.get('[data-testid="generate-and-run-batch"]').trigger('click')
    await flushPromises()
    expect(requests).toContainEqual({ method: 'POST', path: '/api/runs', body: {
      scenario_version_id: scene.id, visualize: false,
    } })
    expect(TestSocket.connections).toHaveLength(0)
  })

  it.each([['pending', '待复验'], ['unavailable', '证据不可用']] as const)(
    '使用追溯服务判定 %s，即使该场景已有运行', async (status, label) => {
      run = finishedRun
      linkStatus = 'current'
      verificationStatus = status
      open('#/trace/requirements/req-1')
      app = mount(App)
      await flushPromises()
      expect(app.text()).toContain(label)
      expect(app.text()).not.toContain('已验证')
    },
  )

  it.each([true, false])('终态重连只把服务端确认的画面显示为末帧 (%s)', async hasRetainedFrame => {
    run = initialRun
    createObjectURL.mockReturnValueOnce('blob:before-disconnect').mockReturnValueOnce('blob:terminal')
    open('#/runs/run-007')
    app = mount(App)
    await flushPromises()
    const first = TestSocket.connections[0]
    first.onmessage?.(new MessageEvent('message', { data: new Blob(['earlier JPEG']) }))
    await flushPromises()
    first.onclose?.(new CloseEvent('close', { code: 1006 }))
    run = finishedRun
    await vi.waitFor(() => expect(TestSocket.connections).toHaveLength(2))
    expect(app.get('[data-testid="frame-status"]').text()).toBe('最后收到的画面')
    expect(app.get('img').attributes('src')).toBe('blob:before-disconnect')

    const terminal = TestSocket.connections[1]
    expect(terminal.url).toBe(first.url)
    if (hasRetainedFrame) terminal.onmessage?.(new MessageEvent('message', { data: new Blob(['terminal JPEG']) }))
    terminal.onclose?.(new CloseEvent('close', {
      code: 1000, wasClean: true, reason: hasRetainedFrame ? 'terminal_frame' : '',
    }))
    await flushPromises()
    expect(app.get('[data-testid="frame-status"]').text()).toBe(hasRetainedFrame ? '末帧' : '最后收到的画面')
    expect(app.get('img').attributes('src')).toBe(hasRetainedFrame ? 'blob:terminal' : 'blob:before-disconnect')
    expect(TestSocket.connections).toHaveLength(2)
  })

  it('保留旧模板版本的规格和导出入口', async () => {
    savedScenes = [{ ...scene, template_version: '0.9', spec: { ...scene.spec, template_version: '0.9' } }]
    open('#/scenarios/scene-1/versions/scene-v1')
    app = mount(App)
    await flushPromises()
    expect(app.text()).toContain('历史场景版本或旧版模板的参数以只读方式展示')
    expect(app.text()).not.toContain('基于此版本编辑')
    expect(app.get('a[download]').attributes('href')).toBe('/api/scenarios/scene-1/versions/scene-v1/export')
  })

  it('标记已保存时单独提示历史读取失败', async () => {
    run = finishedRun
    labelHistoryFails = true
    open('#/runs/run-007/result')
    app = mount(App)
    await flushPromises()
    await app.findAll('button').find(button => button.text() === '人工确认或改判')?.trigger('click')
    const form = app.get('.label-form')
    await form.get('input').setValue('复核员')
    await form.get('textarea').setValue('已核查仿真证据')
    await form.trigger('submit')
    await flushPromises()
    expect(app.text()).toContain('复核员')
    expect(app.text()).toContain('读取标记历史失败')
    expect(app.find('.label-form').exists()).toBe(false)
  })
})
