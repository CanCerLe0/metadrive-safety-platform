<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api, type Requirement, type Scene, type Spec, type Template } from '../api'
import BatchVariants from '../components/BatchVariants.vue'
import TemplateForm from '../components/TemplateForm.vue'
import { message, shortId, templateName, time } from '../format'
import { go, scenePath } from '../navigation'

const props = defineProps<{ segments: string[]; query: URLSearchParams }>()
const id = props.segments[0]
const versionId = props.segments[2]
const linkedRequirementId = props.query.get('requirement')
const templates = ref<Template[]>([])
const templateId = ref('')
const preparation = computed(() => templates.value.find(item => item.template_id === templateId.value))
const scene = ref<Scene>()
const versions = ref<Scene[]>([])
const head = ref<Scene>()
const records = ref<Scene[]>([])
const requirement = ref<Requirement>()
const editing = ref(false)
const selectedFile = ref<File>()
const pendingLink = ref<{ scene: Scene; requirement: Requirement }>()
const loading = ref(true)
const busy = ref(false)
const error = ref('')
const actionError = ref('')
const linkNotice = ref('')
const requirementSearch = reactive({ text: '', items: [] as Requirement[], id: '' })
const linkPicker = ref(false)
const filters = reactive({ template_id: '', requirement_id: linkedRequirementId ?? '' })
const limit = 25
const offset = ref(0)
const versionOffset = ref(0)
let left = false
onUnmounted(() => { left = true })
const sceneTemplate = computed(() => templates.value.find(item => item.template_id === scene.value?.template_id))
const canEdit = computed(() => !!scene.value && scene.value.id === head.value?.id
  && scene.value.template_version === sceneTemplate.value?.template_version)
const canLink = computed(() => !!scene.value && scene.value.id === head.value?.id)
const labelFor = (template: string) => {
  const meta = templates.value.find(item => item.template_id === template)
  return meta ? templateName(meta) : template
}

async function loadCatalog(next = 0) {
  error.value = ''
  try {
    records.value = (await api.scenarios({ ...filters, offset: next, limit })).items
    offset.value = next
  } catch (err) { error.value = message(err) }
}

async function loadVersions(next = 0) {
  try {
    versions.value = (await api.sceneVersions(id, { offset: next, limit })).items
    versionOffset.value = next
  } catch (err) { error.value = message(err) }
}

onMounted(async () => {
  try {
    templates.value = await api.templates()
    if (id) {
      head.value = await api.scenario(id)
      scene.value = versionId && versionId !== head.value.id ? await api.sceneVersion(id, versionId) : head.value
      await loadVersions()
    } else {
      if (linkedRequirementId) requirement.value = await api.requirement(linkedRequirementId)
      await loadCatalog()
    }
  } catch (err) { error.value = message(err) }
  finally { loading.value = false }
})

async function act(operation: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  actionError.value = ''
  try { await operation() }
  catch (err) { actionError.value = message(err) }
  finally { busy.value = false }
}

async function retryLink() {
  const pending = pendingLink.value
  if (!pending) return
  await api.link(pending.requirement.id, pending.scene.id)
  pendingLink.value = undefined
  if (!left) go(scenePath(pending.scene))
}

async function afterCreate(created: Scene) {
  if (!id && requirement.value && !requirement.value.archived) {
    pendingLink.value = { scene: created, requirement: requirement.value }
    await retryLink()
  } else if (!left) go(scenePath(created))
}

const create = (spec: Spec) => act(async () => afterCreate(await api.createScene(spec, id)))
const importZip = () => act(async () => {
  if (selectedFile.value) await afterCreate(await api.importScene(selectedFile.value, id))
})

function pickFile(event: Event) {
  selectedFile.value = (event.target as HTMLInputElement).files?.[0]
}

const start = (visualize: boolean) => act(async () => {
  if (!scene.value) return
  const run = await api.start(scene.value.id, visualize)
  if (!left) go(`/runs/${run.run_id}?scenario=${scene.value.scenario_id}&version=${scene.value.id}`)
})

async function searchRequirements() {
  await act(async () => {
    linkPicker.value = true
    requirementSearch.items = (await api.requirements({ text: requirementSearch.text, limit: 25 })).items
    requirementSearch.id = ''
  })
}

const linkExisting = () => act(async () => {
  const item = requirementSearch.items.find(candidate => candidate.id === requirementSearch.id)
  if (!item || !scene.value) return
  await api.link(item.id, scene.value.id)
  linkNotice.value = `已关联 ${item.code} v${item.version}`
  linkPicker.value = false
})
</script>

<template>
  <a v-if="id" href="#/scenarios" class="back">← 返回场景列表</a>
  <header class="page-header">
    <div><h1>{{ scene ? labelFor(scene.template_id) : id ? '场景详情' : '参数化场景' }}</h1>
      <p v-if="scene" class="mono" :title="scene.scenario_id">{{ shortId(scene.scenario_id) }} · 场景版本 v{{ scene.version }}</p>
      <p v-else-if="!id">生成、管理和复验 MetaDrive 原生场景包。</p></div>
    <div v-if="scene" class="actions">
      <button :disabled="busy" @click="start(false)">启动运行</button>
      <button class="primary" data-testid="visual-run" :disabled="busy" @click="start(true)">可视化运行</button>
    </div>
  </header>
  <p v-if="loading" class="hint" role="status">正在加载场景…</p>
  <p v-if="error" class="error" role="alert">{{ error }}</p>
  <p v-if="actionError" class="error" role="alert">{{ actionError }}</p>
  <div v-if="pendingLink" class="panel form-panel">
    <p>场景版本已保存，等待关联需求 {{ pendingLink.requirement.code }}。</p>
    <div class="actions"><button :disabled="busy" @click="act(retryLink)">重试关联</button>
      <a :href="`#${scenePath(pendingLink.scene)}`">查看已保存的场景版本</a></div>
  </div>
  <template v-if="!id && !loading">
    <section class="panel form-panel">
      <div class="section-heading"><h2>生成场景</h2>
        <a v-if="requirement" :href="`#/requirements/${requirement.requirement_id}`">关联需求 {{ requirement.code }} v{{ requirement.version }}</a></div>
      <p v-if="requirement?.archived" class="hint">该需求已归档。可返回需求详情或处理独立场景。</p>
      <label class="template-picker">场景模板
        <select v-model="templateId" name="template_id" :disabled="busy || !!pendingLink" @change="actionError = ''">
          <option value="">选择场景模板</option>
          <option v-for="item in templates" :key="item.template_id" :value="item.template_id">{{ templateName(item) }} · {{ item.template_version }}</option>
        </select>
      </label>
      <TemplateForm v-if="preparation" :key="preparation.template_id" :template="preparation" :busy="busy || !!pendingLink" @save="create" />
    </section>
    <BatchVariants v-if="preparation" :key="preparation.template_id" :template="preparation"
      :requirement="requirement?.archived ? undefined : requirement" @changed="loadCatalog()" />
    <section class="panel">
      <div class="panel-title"><h2>场景库</h2></div>
      <form class="filters" aria-label="筛选场景" @submit.prevent="loadCatalog()">
        <label>场景类型<select v-model="filters.template_id"><option value="">全部类别</option>
          <option v-for="item in templates" :key="item.template_id" :value="item.template_id">{{ templateName(item) }}</option></select></label>
        <label>关联需求 ID<input v-model.trim="filters.requirement_id" placeholder="全部需求"></label>
        <button>筛选</button>
      </form>
      <div class="table-scroll">
        <table><thead><tr><th>场景类型</th><th>场景 ID</th><th>当前版本</th><th>生成时间</th></tr></thead>
          <tbody><tr v-for="item in records" :key="item.id">
            <td><a :href="`#${scenePath(item)}`">{{ labelFor(item.template_id) }}</a></td>
            <td class="mono" :title="item.scenario_id">{{ shortId(item.scenario_id) }}</td>
            <td>v{{ item.version }}</td><td>{{ time(item.created_at) }}</td>
          </tr></tbody></table>
      </div>
      <div v-if="!records.length" class="empty">暂无符合条件的场景</div>
      <div v-if="offset || records.length === limit" class="pagination">
        <button :disabled="!offset" @click="loadCatalog(offset - limit)">上一页</button><span>第 {{ offset / limit + 1 }} 页</span>
        <button :disabled="records.length < limit" @click="loadCatalog(offset + limit)">下一页</button>
      </div>
    </section>
  </template>
  <template v-if="scene">
    <section class="panel form-panel">
      <div class="section-heading"><h2>场景版本 v{{ scene.version }}</h2>
        <span class="tag">{{ scene.id === head?.id ? '当前版本' : '历史版本' }}</span></div>
      <dl class="details"><div><dt>版本 ID</dt><dd class="mono">{{ scene.id }}</dd></div>
        <div><dt>模板</dt><dd>{{ scene.template_id }} · {{ scene.template_version }}</dd></div>
        <div><dt>随机种子</dt><dd>{{ scene.spec.seed }}</dd></div>
        <div><dt>生成时间</dt><dd>{{ time(scene.created_at) }}</dd></div></dl>
      <p v-if="!sceneTemplate" class="hint">模板 {{ scene.template_id }} 当前未注册，参数以只读方式展示。</p>
      <p v-else-if="!canEdit" class="hint">历史场景版本或旧版模板的参数以只读方式展示。</p>
      <div class="actions">
        <button v-if="canEdit" @click="editing = !editing">{{ editing ? '关闭编辑' : '基于此版本编辑' }}</button>
        <a class="button" :href="api.exportScene(scene.scenario_id, scene.id)" download>导出场景 ZIP</a>
        <a class="button" :href="`#/trace/scenarios/${scene.scenario_id}`">场景追溯</a>
        <a class="button" :href="`#/runs?scenario_version_id=${scene.id}`">运行历史</a>
        <button v-if="canLink && !linkPicker" :disabled="busy" @click="searchRequirements">关联现有需求</button>
      </div>
      <p v-if="linkNotice" class="hint" role="status">{{ linkNotice }}</p>
      <template v-if="linkPicker">
        <form class="filters inline-form" @submit.prevent="searchRequirements">
          <label>搜索需求<input v-model.trim="requirementSearch.text" placeholder="需求编号或标题"></label><button :disabled="busy">搜索</button>
        </form>
        <form class="filters inline-form" @submit.prevent="linkExisting">
          <label>当前需求版本<select v-model="requirementSearch.id" required><option value="">选择需求</option>
            <option v-for="item in requirementSearch.items" :key="item.id" :value="item.id">{{ item.code }} · {{ item.title }} · v{{ item.version }}</option>
          </select></label><button :disabled="busy || !requirementSearch.id">保存关联</button>
          <button type="button" @click="linkPicker = false">关闭</button>
        </form>
      </template>
      <details class="constraints"><summary>场景规格</summary><pre>{{ JSON.stringify(scene.spec, null, 2) }}</pre></details>
    </section>
    <section v-if="editing && canEdit && sceneTemplate" class="panel form-panel">
      <h2>生成新版本</h2><p class="hint">保存新版本后，原有需求关联将标为待复验。</p>
      <TemplateForm :template="sceneTemplate" :original="scene.spec" :busy="busy" @save="create" />
    </section>
    <section class="panel form-panel">
      <h2>版本历史</h2>
      <ul class="record-list"><li v-for="item in versions" :key="item.id">
        <a :href="`#${scenePath(item)}`">查看场景版本 v{{ item.version }}</a>
        <span class="hint">{{ item.template_version }} · {{ time(item.created_at) }}</span>
      </li></ul>
      <div v-if="versionOffset || versions.length === limit" class="actions">
        <button :disabled="!versionOffset" @click="loadVersions(versionOffset - limit)">上一页历史</button>
        <button :disabled="versions.length < limit" @click="loadVersions(versionOffset + limit)">下一页历史</button>
      </div>
    </section>
  </template>
  <section v-if="!loading && (!id || canLink)" class="panel form-panel">
    <h2>{{ id ? '从 ZIP 导入新版本' : '导入场景包' }}</h2>
    <p class="hint">选择平台导出的 ZIP，服务端根据场景规格重建并保存原生场景包。</p>
    <form class="filters inline-form" @submit.prevent="importZip">
      <label>场景 ZIP<input type="file" accept=".zip,application/zip" required @change="pickFile"></label>
      <button :disabled="!selectedFile || busy || !!pendingLink">{{ busy ? '处理中…' : '导入 ZIP' }}</button>
    </form>
  </section>
</template>
