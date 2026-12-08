<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api, type Run, type SafetyLabel, type Scene, type Template, type Trajectory } from '../api'
import TrajectoryView from '../components/TrajectoryView.vue'
import { active, message, safetyNames, shortId, statusNames, templateName, time, ttc, yesNo } from '../format'

const props = defineProps<{ segments: string[]; query: URLSearchParams }>()
const id = props.segments[0]
const result = props.segments[1] === 'result'
const inlineRunId = ref('')
const currentRunId = computed(() => id || inlineRunId.value)
const selectedScene = ref<Scene>()
const launchedScene = ref<Scene>()
const sceneName = (scene: Scene) => {
  const template = templates.value.find(item => item.template_id === scene.template_id)
  return template ? templateName(template) : scene.template_id
}
const runSceneId = computed(() => run.value?.scenario_id ?? (id ? props.query.get('scenario') : launchedScene.value?.scenario_id))
const backToScene = computed(() => {
  const scenario = runSceneId.value
  const version = run.value?.scenario_version_id ?? (id ? props.query.get('version') : launchedScene.value?.id)
  return scenario && version ? `#/scenarios/${scenario}/versions/${version}` : ''
})
const scenes = ref<Scene[]>([])
const templates = ref<Template[]>([])
const sceneOffset = ref(0)
const sceneHasMore = ref(false)
const sceneLoading = ref(false)
const sceneError = ref('')
const scenePickerOpen = ref(false)
const sceneHighlight = ref(0)
const scenePickerRef = ref<HTMLElement>()
const sceneTriggerRef = ref<HTMLButtonElement>()
const sceneListRef = ref<HTMLElement>()
const starting = ref(false)
const listFilters = reactive({ status: '', label: '', scenario_id: props.query.get('scenario_id') ?? '',
  scenario_version_id: props.query.get('scenario_version_id') ?? '', requirement_id: props.query.get('requirement_id') ?? '',
  min_ttc: '', max_ttc: '', collision: '', out_of_road: '' })
const limit = 25
const offset = ref(0)
const records = ref<Run[]>([])
const run = ref<Run>()
const error = ref('')
const actionError = ref('')
const loading = ref(true)
const stopping = ref(false)
const frame = ref('')
const terminalFrame = ref(false)
const stream = ref<'connecting' | 'connected' | 'retrying' | 'closed'>('connecting')
const trajectory = ref<Trajectory>()
const trajectoryError = ref('')
const labels = ref<SafetyLabel[]>([])
const labelError = ref('')
const historyError = ref('')
const labelDraft = reactive({ value: 'safe' as 'safe' | 'unsafe', operator: '', reason: '' })
const labeling = ref(false)
const savingLabel = ref(false)
let socket: WebSocket | undefined
let reconnectTimer: ReturnType<typeof setTimeout> | undefined
let pollTimer: ReturnType<typeof setTimeout> | undefined
let disposed = false
let hidden = false
let stopRevision = 0
let evidenceRequested = false
let reconnectDelay = 500
let terminalAttempted = false

function releaseFrame() {
  if (frame.value) URL.revokeObjectURL(frame.value)
  frame.value = ''
}

function closeFrames() {
  clearTimeout(reconnectTimer)
  const connection = socket
  socket = undefined
  connection?.close()
  releaseFrame()
  terminalFrame.value = false
  terminalAttempted = false
}

function connect() {
  const detail = run.value
  if (disposed || hidden || socket || !detail?.visualize || result || terminalFrame.value) return
  if (!active(detail)) {
    if (terminalAttempted) return
    terminalAttempted = true
  }
  let receivedFrame = false
  const retry = () => {
    socket = undefined
    if (run.value && active(run.value)) {
      stream.value = 'retrying'
      reconnectTimer = setTimeout(async () => {
        try {
          const current = await api.run(currentRunId.value)
          if (disposed || hidden) return
          if (!active(current)) {
            updateRun(current)
            return
          }
        } catch {
          // A failed status request should not prevent a stream retry.
        }
        connect()
      }, reconnectDelay)
      reconnectDelay = Math.min(reconnectDelay * 2, 4000)
    } else {
      stream.value = 'closed'
      connect()
    }
  }
  try {
    const connection = new WebSocket(api.frames(currentRunId.value))
    socket = connection
    connection.binaryType = 'blob'
    connection.onopen = () => {
      if (connection !== socket) return
      stream.value = 'connected'
    }
    connection.onmessage = (event: MessageEvent) => {
      if (connection !== socket || !(event.data instanceof Blob)) return
      receivedFrame = true
      reconnectDelay = 500
      releaseFrame()
      frame.value = URL.createObjectURL(new Blob([event.data], { type: 'image/jpeg' }))
    }
    connection.onclose = event => {
      if (connection !== socket) return
      if (receivedFrame && event.wasClean && event.code === 1000 && event.reason === 'terminal_frame') {
        socket = undefined
        terminalFrame.value = true
        stream.value = 'closed'
      } else retry()
    }
    connection.onerror = () => {
      // Browsers emit close after a connection error.
      if (connection === socket && run.value && active(run.value)) stream.value = 'retrying'
    }
  } catch { retry() }
}

async function loadResult() {
  const detail = run.value
  if (evidenceRequested || !detail || active(detail)) return
  evidenceRequested = true
  if (detail.trajectory_sha256) {
    void api.trajectory(currentRunId.value).then(data => { trajectory.value = data }).catch(err => { trajectoryError.value = message(err) })
  }
  if (detail.label) {
    labelDraft.value = detail.label.value === 'unsafe' ? 'unsafe' : 'safe'
    void loadLabels()
  }
}

function updateRun(data: Run) {
  // A reconnect probe and a status poll can resolve out of order.
  if (run.value && !active(run.value) && active(data)) return
  run.value = data
  if (!active(data)) {
    clearTimeout(reconnectTimer)
    if (result) void loadResult()
    else connect()
    if (!id) void loadList()
  }
}

async function poll(first = false) {
  const revision = stopRevision
  try {
    const data = await api.run(currentRunId.value)
    if (disposed || hidden || revision !== stopRevision || stopping.value) return
    updateRun(data)
    if (first) connect()
    error.value = ''
  } catch (err) {
    if (!disposed && !hidden) error.value = message(err)
  } finally {
    loading.value = false
    if (!disposed && !hidden && revision === stopRevision && (!run.value || active(run.value))) pollTimer = setTimeout(() => poll(!run.value), 900)
  }
}

async function stop() {
  if (!run.value || !active(run.value) || stopping.value) return
  stopRevision += 1
  stopping.value = true
  actionError.value = ''
  try { updateRun(await api.stop(currentRunId.value)) }
  catch (err) { actionError.value = message(err) }
  finally { stopping.value = false }
}

async function loadList(next = 0) {
  loading.value = true
  error.value = ''
  try {
    records.value = (await api.runs({ ...listFilters, offset: next, limit })).items
    offset.value = next
  } catch (err) { error.value = message(err) }
  finally { loading.value = false }
}

async function loadScenes(next = 0) {
  if (sceneLoading.value) return
  sceneLoading.value = true
  sceneError.value = ''
  try {
    const items = (await api.scenarios({ offset: next, limit: limit + 1 })).items
    scenes.value = items.slice(0, limit)
    sceneOffset.value = next
    sceneHasMore.value = items.length > limit
    sceneHighlight.value = Math.max(0, scenes.value.findIndex(scene => scene.id === selectedScene.value?.id))
  } catch (err) { sceneError.value = message(err) }
  finally { sceneLoading.value = false }
}

async function openScenePicker() {
  scenePickerOpen.value = true
  sceneHighlight.value = Math.max(0, scenes.value.findIndex(scene => scene.id === selectedScene.value?.id))
  await nextTick()
  sceneListRef.value?.focus()
}

function closeScenePicker(restoreFocus = true) {
  scenePickerOpen.value = false
  if (restoreFocus) void nextTick(() => sceneTriggerRef.value?.focus())
}

function selectScene(scene: Scene) {
  selectedScene.value = scene
  closeScenePicker()
}

function scenePickerKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    closeScenePicker()
  } else if (scenes.value.length) {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      sceneHighlight.value = Math.max(0, Math.min(scenes.value.length - 1,
        sceneHighlight.value + (event.key === 'ArrowDown' ? 1 : -1)))
      document.getElementById(`scene-option-${scenes.value[sceneHighlight.value].id}`)?.scrollIntoView({ block: 'nearest' })
    } else if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      selectScene(scenes.value[sceneHighlight.value])
    }
  }
}

function outsideScenePicker(event: PointerEvent) {
  if (scenePickerOpen.value && !scenePickerRef.value?.contains(event.target as Node)) closeScenePicker(false)
}

function outsideScenePickerFocus(event: FocusEvent) {
  if (scenePickerOpen.value && !scenePickerRef.value?.contains(event.target as Node)) closeScenePicker(false)
}

async function changeScenePage(direction: -1 | 1) {
  if (sceneLoading.value || (direction < 0 && sceneOffset.value === 0) ||
    (direction > 0 && !sceneHasMore.value)) return
  await loadScenes(sceneOffset.value + direction * limit)
  await nextTick()
  sceneListRef.value?.focus()
}

async function startRun(visualize: boolean) {
  const scene = selectedScene.value
  if (!scene || starting.value || (run.value && active(run.value))) return
  starting.value = true
  actionError.value = ''
  try {
    const created = await api.start(scene.id, visualize)
    clearTimeout(pollTimer)
    closeFrames()
    stopRevision += 1
    run.value = undefined
    launchedScene.value = scene
    inlineRunId.value = created.run_id
    updateRun(created)
    void poll(true)
    void loadList()
  } catch (err) { actionError.value = message(err) }
  finally { starting.value = false }
}

async function rerunVisual() {
  if (!id || !run.value || starting.value) return
  starting.value = true
  actionError.value = ''
  try {
    const created = await api.start(run.value.scenario_version_id, true)
    window.location.hash = `#/runs/${created.run_id}`
  } catch (err) { actionError.value = message(err) }
  finally { starting.value = false }
}

async function loadLabels() {
  historyError.value = ''
  try {
    const history = await api.labels(currentRunId.value)
    const latest = run.value?.label
    labels.value = latest && !history.some(label => label.revision === latest.revision)
      ? [...history.filter(label => label.revision < latest.revision), latest] : history
  } catch (err) { historyError.value = message(err) }
}

async function saveLabel() {
  if (!run.value || savingLabel.value) return
  savingLabel.value = true
  labelError.value = ''
  try {
    const label = await api.label(currentRunId.value, labelDraft.value, labelDraft.operator.trim(), labelDraft.reason.trim())
    run.value.label = label
    labels.value = [...labels.value.filter(previous => previous.revision < label.revision), label]
    labeling.value = false
    labelDraft.reason = ''
    void loadLabels()
  } catch (err) { labelError.value = message(err) }
  finally { savingLabel.value = false }
}

function pageHide() {
  hidden = true
  clearTimeout(pollTimer)
  closeFrames()
}
function pageShow(event: PageTransitionEvent) {
  if (!event.persisted) return
  hidden = false
  if (currentRunId.value) void poll(true)
}
onMounted(() => {
  window.addEventListener('pagehide', pageHide)
  window.addEventListener('pageshow', pageShow)
  document.addEventListener('pointerdown', outsideScenePicker)
  document.addEventListener('focusin', outsideScenePickerFocus)
  if (id) void poll(true)
  else {
    void loadList()
    void loadScenes()
    void api.templates().then(data => { templates.value = data }).catch(() => { /* Scene IDs remain usable. */ })
  }
})
onUnmounted(() => {
  disposed = true
  window.removeEventListener('pagehide', pageHide)
  window.removeEventListener('pageshow', pageShow)
  document.removeEventListener('pointerdown', outsideScenePicker)
  document.removeEventListener('focusin', outsideScenePickerFocus)
  pageHide()
})
</script>

<template>
  <a v-if="id" class="back" href="#/runs">← 返回仿真运行</a>
  <header class="page-header">
    <div><h1>{{ id ? (result ? '运行结果' : '仿真运行详情') : '仿真运行' }}</h1>
      <p v-if="id" class="mono">运行 ID {{ id }}</p><p v-else>选择已生成的场景版本，在此启动并查看仿真运行。</p></div>
    <div class="actions">
      <a v-if="!id && currentRunId" class="button" :href="`#/runs/${currentRunId}`">查看运行详情</a>
      <a v-if="backToScene" class="button" :href="backToScene">查看场景版本</a>
      <a v-if="runSceneId" class="button" :href="`#/trace/scenarios/${runSceneId}`">场景追溯</a>
      <button v-if="run && active(run)" class="danger" :disabled="stopping || run.stop_requested" @click="stop">{{ stopping || run.stop_requested ? '正在停止…' : '停止运行' }}</button>
      <a v-if="run && !active(run) && !result" class="button primary" :href="`#/runs/${currentRunId}/result${id && props.query.size ? `?${props.query}` : ''}`">查看结果</a>
      <button v-if="id && !result && run" class="primary" data-testid="rerun-visual"
        :disabled="starting" @click="rerunVisual">可视化运行</button>
    </div>
  </header>
  <section v-if="!id" class="panel form-panel">
    <h2>选择场景</h2>
    <p class="hint">从场景库选择当前版本，再启动运行。</p>
    <div ref="scenePickerRef" class="scene-picker">
      <span id="scene-picker-label" class="scene-picker-label">已生成的场景</span>
      <button id="scene-picker-trigger" ref="sceneTriggerRef" type="button" class="scene-picker-trigger"
        data-testid="scene-picker-trigger" aria-haspopup="listbox" :aria-expanded="scenePickerOpen"
        aria-controls="scene-picker-options" aria-labelledby="scene-picker-label scene-picker-trigger"
        :disabled="starting || !!(run && active(run))" @click="scenePickerOpen ? closeScenePicker() : openScenePicker()">
        <span>{{ selectedScene ? `${sceneName(selectedScene)} · v${selectedScene.version} · ${shortId(selectedScene.scenario_id)}` : '选择场景版本' }}</span>
        <span aria-hidden="true">▾</span>
      </button>
      <div v-if="scenePickerOpen" class="scene-picker-popover" data-testid="scene-picker-popover">
        <div id="scene-picker-options" ref="sceneListRef" class="scene-picker-options" role="listbox"
          aria-label="已生成的场景" tabindex="0"
          :aria-activedescendant="scenes.length ? `scene-option-${scenes[sceneHighlight]?.id ?? scenes[0].id}` : undefined"
          @keydown="scenePickerKeydown">
          <button v-for="(scene, index) in scenes" :id="`scene-option-${scene.id}`" :key="scene.id" type="button"
            role="option" tabindex="-1" class="scene-picker-option" :class="{ highlighted: index === sceneHighlight }"
            :aria-selected="scene.id === selectedScene?.id" :data-testid="`scene-option-${scene.id}`"
            @pointerenter="sceneHighlight = index" @click="selectScene(scene)">
            <span>{{ sceneName(scene) }} · v{{ scene.version }}</span>
            <span class="mono">{{ shortId(scene.scenario_id) }}</span>
          </button>
        </div>
        <div class="scene-picker-footer">
          <p v-if="sceneError" class="error" role="alert">{{ sceneError }}</p>
          <p v-if="!scenes.length && !sceneLoading && !sceneError" class="hint">暂无已生成的场景</p>
          <template v-if="scenes.length">
            <button type="button" data-testid="scene-previous-page" :aria-disabled="sceneLoading || sceneOffset === 0"
              @click="changeScenePage(-1)">上一页</button>
            <span class="hint" data-testid="scene-page-number">第 {{ sceneOffset / limit + 1 }} 页</span>
            <button type="button" data-testid="scene-next-page" :aria-disabled="sceneLoading || !sceneHasMore"
              @click="changeScenePage(1)">下一页</button>
          </template>
          <button v-else-if="sceneError" type="button" :disabled="sceneLoading" @click="loadScenes()">重试加载</button>
          <p v-if="sceneLoading" class="hint" role="status">正在加载场景…</p>
        </div>
      </div>
    </div>
    <p v-if="!sceneLoading && !sceneError && !scenes.length" class="hint">暂无已生成的场景。<a href="#/scenarios">前往参数化场景</a>创建场景。</p>
    <div class="actions">
      <button :disabled="!selectedScene || starting || !!(run && active(run))" @click="startRun(false)">启动运行</button>
      <button class="primary" :disabled="!selectedScene || starting || !!(run && active(run))" @click="startRun(true)">可视化运行</button>
      <a v-if="selectedScene" :href="`#/scenarios/${selectedScene.scenario_id}/versions/${selectedScene.id}`">查看场景版本</a>
    </div>
  </section>
  <p v-if="loading && (id || currentRunId)" class="hint" role="status">正在加载运行…</p>
  <p v-if="error" class="error" role="alert">{{ error }}</p>
  <p v-if="actionError" class="error" role="alert">{{ actionError }}</p>
  <template v-if="run">
    <section class="run-strip panel" aria-label="运行概览">
      <div><span>运行状态</span><strong data-testid="run-status" class="tag" :data-state="run.status">{{ statusNames[run.status] }}</strong></div>
      <div><span>仿真时间</span><strong data-testid="simulation-time" class="mono">{{ run.sim_time_s.toFixed(1) }} s</strong></div>
      <div><span>运行模式</span><strong>{{ run.visualize ? '可视化运行' : '无画面运行' }}</strong></div>
      <div><span>场景版本<span v-if="run.scenario_version"> v{{ run.scenario_version }}</span></span><strong class="mono" :title="run.scenario_version_id">{{ shortId(run.scenario_version_id) }}</strong></div>
    </section>
    <p v-if="run.error" class="error" role="alert">{{ run.error }}</p>
    <section v-if="run.visualize && !result" class="panel live-panel">
      <div class="live-heading"><h2>实时俯视画面</h2>
        <span data-testid="frame-status" class="frame-status" role="status" :data-stream="stream">
          <template v-if="terminalFrame">末帧</template>
          <template v-else-if="!active(run)">{{ frame ? '最后收到的画面' : '运行已结束' }}</template>
          <template v-else-if="stream === 'retrying'">画面连接中断，正在重连</template>
          <template v-else-if="stream === 'connected'">{{ frame ? '已连接 · 实时' : '已连接 · 等待帧' }}</template>
          <template v-else>正在连接</template>
        </span>
      </div>
      <div class="live-viewport">
        <img v-if="frame" :src="frame" alt="MetaDrive 实时俯视画面">
        <p v-else>{{ active(run) ? '等待 MetaDrive 俯视画面…' : '实时画面已结束，可查看运行结果。' }}</p>
      </div>
      <div class="live-footer"><span>MetaDrive · 俯视</span><span class="mono">RUN / {{ currentRunId }}</span></div>
    </section>
    <p v-if="result && active(run)" class="hint">仿真结束后显示指标和轨迹。</p>
    <template v-if="result && !active(run)">
      <section v-if="run.min_ttc != null" class="panel form-panel">
        <h2>运行指标</h2>
        <dl class="metrics">
          <div><dt>最小 TTC</dt><dd class="mono" data-testid="min-ttc">{{ ttc(run.min_ttc) }}</dd></div>
          <div><dt>碰撞</dt><dd>{{ yesNo(run.collision) }}</dd></div>
          <div><dt>越界</dt><dd>{{ yesNo(run.out_of_road) }}</dd></div>
          <div><dt>任务完成</dt><dd>{{ yesNo(run.completed) }}</dd></div>
          <div><dt>事件发生</dt><dd data-testid="event-observed">{{ yesNo(run.event_occurred) }}</dd></div>
          <div><dt>有效运行</dt><dd>{{ yesNo(run.valid) }}</dd></div>
        </dl>
        <p v-if="run.validity_reason" class="hint">有效性说明：{{ run.validity_reason }}</p>
        <details class="constraints"><summary>运行证据版本</summary>
          <dl class="details"><div><dt>随机种子</dt><dd>{{ run.seed }}</dd></div>
            <div><dt>策略版本</dt><dd>{{ run.policy_version }}</dd></div><div><dt>指标版本</dt><dd>{{ run.metrics_version }}</dd></div>
            <div><dt>MetaDrive 版本</dt><dd>{{ run.metadrive_version }}</dd></div><div><dt>仿真步数</dt><dd>{{ run.steps }}</dd></div>
            <div><dt>结束原因</dt><dd>{{ run.termination_reason }}</dd></div>
            <div class="wide"><dt>MetaDrive SHA</dt><dd class="mono">{{ run.metadrive_sha }}</dd></div>
            <div class="wide"><dt>轨迹 SHA-256</dt><dd class="mono">{{ run.trajectory_sha256 }}</dd></div></dl>
        </details>
      </section>
      <p v-else class="hint">该运行没有已归档的仿真指标。</p>
      <section v-if="run.min_ttc != null" class="panel form-panel">
        <h2>二维俯视轨迹</h2>
        <p v-if="trajectoryError" class="error" role="alert">{{ trajectoryError }}</p>
        <TrajectoryView v-else-if="trajectory" :trajectory="trajectory" />
        <p v-else-if="run.trajectory_sha256" class="hint" role="status">正在加载轨迹…</p>
        <p v-else class="hint">该记录没有已归档的轨迹摘要。重新运行可生成可复验的轨迹证据。</p>
      </section>
      <section v-if="run.label" class="panel form-panel">
        <div class="section-heading"><h2>安全标记</h2>
          <span class="tag" :data-state="run.label.value">{{ safetyNames[run.label.value] }}</span></div>
        <dl class="details"><div><dt>规则初判</dt><dd>{{ safetyNames[run.label.auto_value] }}</dd></div>
          <div><dt>TTC 阈值</dt><dd>{{ ttc(run.label.auto_threshold_s) }}</dd></div>
          <div><dt>算法版本</dt><dd>{{ run.label.auto_algorithm_version }}</dd></div>
          <div><dt>当前标记版本</dt><dd>v{{ run.label.revision }}</dd></div>
          <div v-if="run.label.manual_operator"><dt>操作者</dt><dd>{{ run.label.manual_operator }}</dd></div>
          <div v-if="run.label.manual_reason"><dt>判定依据</dt><dd class="preserve">{{ run.label.manual_reason }}</dd></div></dl>
        <button v-if="!labeling" @click="labeling = true">人工确认或改判</button>
        <form v-else class="label-form" @submit.prevent="saveLabel">
          <fieldset :disabled="savingLabel"><div class="fields">
            <label>安全标记<select v-model="labelDraft.value"><option value="safe">安全</option><option value="unsafe">不安全</option></select></label>
            <label>操作者<input v-model.trim="labelDraft.operator" required maxlength="100"></label>
            <label class="wide">判定依据<textarea v-model.trim="labelDraft.reason" rows="3" required maxlength="16000"></textarea></label>
          </div><div class="actions"><button class="primary">保存标记</button><button type="button" @click="labeling = false">取消</button></div></fieldset>
        </form>
        <p v-if="labelError" class="error" role="alert">{{ labelError }}</p>
        <p v-if="historyError" class="error" role="alert">读取标记历史失败 · {{ historyError }}</p>
        <details v-if="labels.length" class="constraints"><summary>标记历史</summary>
          <ul class="record-list"><li v-for="label in labels" :key="label.revision">
            <span>v{{ label.revision }} · {{ safetyNames[label.value] }}</span>
            <span class="hint">{{ label.manual_operator || '规则初判' }} <template v-if="label.manual_reason">· {{ label.manual_reason }}</template></span>
          </li></ul>
        </details>
      </section>
    </template>
  </template>
  <section v-if="!id" class="panel" aria-label="运行历史">
    <div class="panel-title"><h2>运行历史</h2></div>
    <form class="filters run-filters" aria-label="筛选运行" @submit.prevent="loadList()">
      <label>运行状态<select v-model="listFilters.status"><option value="">全部状态</option>
        <option v-for="(name, key) in statusNames" :key="key" :value="key">{{ name }}</option></select></label>
      <label>安全标记<select v-model="listFilters.label"><option value="">全部标记</option>
        <option v-for="(name, key) in safetyNames" :key="key" :value="key">{{ name }}</option></select></label>
      <label>需求 ID<input v-model.trim="listFilters.requirement_id" placeholder="全部需求"></label>
      <label>场景 ID<input v-model.trim="listFilters.scenario_id" placeholder="全部场景"></label>
      <label>场景版本 ID<input v-model.trim="listFilters.scenario_version_id" placeholder="全部版本"></label>
      <details class="advanced-filters"><summary>指标筛选</summary><div class="fields compact-fields">
        <label>TTC 下限（s）<input v-model="listFilters.min_ttc" type="number" step="any" min="0" max="10"></label>
        <label>TTC 上限（s）<input v-model="listFilters.max_ttc" type="number" step="any" min="0" max="10"></label>
        <label>碰撞<select v-model="listFilters.collision"><option value="">全部</option><option value="true">是</option><option value="false">否</option></select></label>
        <label>越界<select v-model="listFilters.out_of_road"><option value="">全部</option><option value="true">是</option><option value="false">否</option></select></label>
      </div></details>
      <button :disabled="loading">筛选 / 刷新</button>
    </form>
    <div class="table-scroll">
      <table><thead><tr><th>运行 ID</th><th>场景版本 ID</th><th>状态</th><th>运行模式</th><th>最小 TTC</th><th>安全标记</th><th>创建时间</th></tr></thead>
        <tbody><tr v-for="item in records" :key="item.run_id">
          <td class="mono"><a :title="item.run_id" :href="`#/runs/${item.run_id}`">{{ shortId(item.run_id) }}</a></td>
          <td class="mono" :title="item.scenario_version_id">{{ shortId(item.scenario_version_id) }}</td>
          <td><span class="tag" :data-state="item.status">{{ statusNames[item.status] }}</span></td>
          <td>{{ item.visualize ? '可视化' : '无画面' }}</td><td>{{ ttc(item.min_ttc) }}</td>
          <td><span v-if="item.label" class="tag" :data-state="item.label.value">{{ safetyNames[item.label.value] }}</span><span v-else>—</span></td>
          <td>{{ time(item.created_at) }}</td>
        </tr></tbody></table>
    </div>
    <div v-if="!loading && !records.length" class="empty">暂无符合条件的运行记录</div>
    <div v-if="offset || records.length === limit" class="pagination">
      <button :disabled="loading || !offset" @click="loadList(offset - limit)">上一页</button><span>第 {{ offset / limit + 1 }} 页</span>
      <button :disabled="loading || records.length < limit" @click="loadList(offset + limit)">下一页</button>
    </div>
  </section>
</template>
