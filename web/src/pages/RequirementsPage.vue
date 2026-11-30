<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api, type Requirement, type RequirementDraft } from '../api'
import { message, time } from '../format'
import { go } from '../navigation'

const props = defineProps<{ segments: string[]; query: URLSearchParams }>()
const id = props.segments[0]
const filters = reactive({ text: '', category: '', priority: '', archived: false })
const limit = 25
const offset = ref(0)
const records = ref<Requirement[]>([])
const selected = ref<Requirement>()
const defaults: RequirementDraft = { code: '', title: '', description: '', category: 'general', priority: 'medium', source: '' }
const draft = reactive({ ...defaults })
const editing = ref(false)
const loading = ref(true)
const saving = ref(false)
const error = ref('')
const formError = ref('')
const history = ref<Requirement[]>([])
const historyOffset = ref(0)
const showHistory = ref(false)
let left = false
onUnmounted(() => { left = true })
const priorityNames: Record<string, string> = { high: '高', medium: '中', low: '低' }
const title = computed(() => selected.value?.title ?? (id ? '需求详情' : '安全需求'))

function edit(item?: Requirement) {
  for (const key of Object.keys(draft) as (keyof RequirementDraft)[]) {
    draft[key] = item?.[key] ?? defaults[key]
  }
  formError.value = ''
  editing.value = true
}

async function load(next = 0) {
  loading.value = true
  error.value = ''
  try {
    if (id) selected.value = await api.requirement(id)
    else {
      records.value = (await api.requirements({ ...filters, offset: next, limit })).items
      offset.value = next
    }
  } catch (err) { error.value = message(err) }
  finally { loading.value = false }
}
onMounted(() => load())

async function save() {
  if (saving.value) return
  saving.value = true
  formError.value = ''
  try {
    const { code, ...fields } = draft
    const item = id ? await api.reviseRequirement(id, fields) : await api.createRequirement({ code, ...fields })
    editing.value = false
    if (id) {
      selected.value = item
      if (showHistory.value) await loadHistory()
    } else if (!left) go(`/requirements/${item.requirement_id}`)
  } catch (err) { formError.value = message(err) }
  finally { saving.value = false }
}

async function archive() {
  if (!window.confirm(`归档需求 ${selected.value?.code}？历史证据仍可查询。`)) return
  saving.value = true
  error.value = ''
  try {
    await api.archiveRequirement(id)
    await load()
  } catch (err) { error.value = message(err) }
  finally { saving.value = false }
}

async function loadHistory(next = 0) {
  showHistory.value = true
  error.value = ''
  try {
    history.value = (await api.requirementVersions(id, { offset: next, limit })).items
    historyOffset.value = next
  } catch (err) { error.value = message(err) }
}
</script>

<template>
  <a v-if="id" class="back" href="#/requirements">← 返回需求列表</a>
  <header class="page-header">
    <div><h1>{{ title }}</h1><p v-if="!id">管理安全需求与版本，查看关联场景和仿真证据。</p>
      <p v-else-if="selected" class="mono">{{ selected.code }} <span class="tag">v{{ selected.version }}</span>
        <span v-if="selected.archived" class="tag">已归档</span></p></div>
    <button v-if="!id && !editing" class="primary" data-testid="new-requirement" @click="edit()">＋ 新建需求</button>
    <button v-if="selected && !selected.archived && !editing" class="primary" @click="edit(selected)">编辑需求</button>
  </header>
  <p v-if="error" class="error" role="alert">{{ error }}</p>
  <form v-if="editing" class="panel form-panel" data-testid="requirement-form" @submit.prevent="save">
    <h2>{{ id ? '修订需求' : '新建需求' }}</h2>
    <p v-if="id" class="hint">保存会创建新版本，并将原有场景关联标为待复验。</p>
    <div class="fields">
      <label>需求编号<input v-model.trim="draft.code" name="code" required maxlength="100" :readonly="!!id" placeholder="SR-001"></label>
      <label>标题<input v-model.trim="draft.title" name="title" required maxlength="300"></label>
      <label>分类<input v-model.trim="draft.category" required maxlength="100"></label>
      <label>优先级<input v-model.trim="draft.priority" list="priorities" required maxlength="100"></label>
      <datalist id="priorities"><option value="high">高</option><option value="medium">中</option><option value="low">低</option></datalist>
      <label class="wide">来源<input v-model.trim="draft.source" maxlength="300"></label>
      <label class="wide">描述<textarea v-model.trim="draft.description" rows="3" maxlength="16000"></textarea></label>
    </div>
    <p v-if="formError" class="error" role="alert">{{ formError }}</p>
    <div class="actions"><button class="primary" :disabled="saving">{{ saving ? '保存中…' : '保存需求' }}</button>
      <button type="button" :disabled="saving" @click="editing = false">取消</button></div>
  </form>
  <p v-if="loading" class="hint" role="status">正在加载需求…</p>
  <template v-if="!id">
    <section class="panel">
      <form class="filters" aria-label="筛选需求" @submit.prevent="load()">
        <label>搜索<input v-model.trim="filters.text" placeholder="编号、标题或关键词"></label>
        <label>分类<input v-model.trim="filters.category" placeholder="全部分类"></label>
        <label>优先级<input v-model.trim="filters.priority" placeholder="全部优先级"></label>
        <label class="check"><input v-model="filters.archived" type="checkbox">已归档</label>
        <button :disabled="loading">筛选</button>
      </form>
      <div class="table-scroll">
        <table><thead><tr><th>编号 / 标题</th><th>分类</th><th>优先级</th><th>版本</th><th>操作</th></tr></thead>
          <tbody><tr v-for="item in records" :key="item.id">
            <td><a :href="`#/requirements/${item.requirement_id}`"><strong>{{ item.title }}</strong></a><small class="mono block">{{ item.code }}</small></td>
            <td>{{ item.category }}</td><td>{{ priorityNames[item.priority] ?? item.priority }}</td><td><span class="tag">v{{ item.version }}</span></td>
            <td><a :href="`#/trace/requirements/${item.requirement_id}`">需求追溯</a></td>
          </tr></tbody>
        </table>
      </div>
      <div v-if="!loading && !records.length" class="empty">{{ filters.archived ? '暂无已归档需求' : '暂无符合条件的需求' }}</div>
      <div v-if="offset || records.length === limit" class="pagination">
        <button :disabled="loading || !offset" @click="load(offset - limit)">上一页</button><span>第 {{ offset / limit + 1 }} 页</span>
        <button :disabled="loading || records.length < limit" @click="load(offset + limit)">下一页</button>
      </div>
    </section>
  </template>
  <template v-else-if="selected">
    <section class="panel form-panel">
      <h2>需求详情</h2>
      <dl class="details"><div><dt>分类</dt><dd>{{ selected.category }}</dd></div>
        <div><dt>优先级</dt><dd>{{ priorityNames[selected.priority] ?? selected.priority }}</dd></div>
        <div><dt>来源</dt><dd>{{ selected.source || '—' }}</dd></div>
        <div><dt>更新时间</dt><dd>{{ time(selected.created_at) }}</dd></div></dl>
      <p v-if="selected.description" class="preserve">{{ selected.description }}</p>
      <div class="actions">
        <a v-if="!selected.archived" class="button primary" :href="`#/scenarios?requirement=${selected.requirement_id}`">生成关联场景</a>
        <a class="button" :href="`#/trace/requirements/${selected.requirement_id}`">需求追溯</a>
        <button v-if="!showHistory" @click="loadHistory()">版本历史</button>
        <button v-if="!selected.archived" class="danger" :disabled="saving || editing" @click="archive">归档需求</button>
      </div>
    </section>
    <section v-if="showHistory" class="panel form-panel">
      <h2>版本历史</h2>
      <details v-for="item in history" :key="item.id" class="history-item">
        <summary>v{{ item.version }} · {{ item.title }} <span class="hint">{{ time(item.created_at) }}</span></summary>
        <p>{{ item.category }} · {{ priorityNames[item.priority] ?? item.priority }} · {{ item.source || '无来源' }}</p>
        <p class="preserve">{{ item.description || '无描述' }}</p>
      </details>
      <div v-if="historyOffset || history.length === limit" class="actions">
        <button :disabled="!historyOffset" @click="loadHistory(historyOffset - limit)">上一页历史</button>
        <button :disabled="history.length < limit" @click="loadHistory(historyOffset + limit)">下一页历史</button>
      </div>
    </section>
  </template>
</template>
