<script setup lang="ts">
import { computed, onUnmounted, ref } from 'vue'
import { api, type Requirement, type Scene, type Spec, type Template } from '../api'
import { message } from '../format'
import { scenePath } from '../navigation'

const props = defineProps<{ template: Template; requirement?: Requirement }>()
const emit = defineEmits<{ changed: [] }>()
interface Variant { spec: Spec; scene?: Scene; linked?: boolean; runId?: string; error?: string }
const count = ref(5)
const seed = ref(42)
const items = ref<Variant[]>([])
const busy = ref(false)
const error = ref('')
const generated = computed(() => items.value.filter(item => item.scene).length)
const queued = computed(() => items.value.filter(item => item.runId).length)
let left = false
onUnmounted(() => { left = true })

async function sample() {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { items.value = (await api.sample(props.template.template_id, count.value, seed.value)).map(spec => ({ spec })) }
  catch (err) { error.value = message(err) }
  finally { busy.value = false }
}

async function create(enqueue: boolean) {
  if (busy.value) return
  busy.value = true
  const requirement = props.requirement
  try {
    for (const item of items.value) {
      if (left) return
      item.error = undefined
      try {
        item.scene ??= await api.createScene(item.spec)
        if (requirement && !item.linked) {
          await api.link(requirement.id, item.scene.id)
          item.linked = true
        }
        if (enqueue && !item.runId) item.runId = (await api.start(item.scene.id, false)).run_id
      } catch (err) { item.error = message(err) }
    }
    emit('changed')
  } finally { busy.value = false }
}
</script>

<template>
  <section class="panel form-panel">
    <h2>批量变体</h2>
    <p class="hint">同一模板、数量和种子可复现采样。批量运行采用无画面模式。</p>
    <form class="filters inline-form" data-testid="batch-form" @submit.prevent="sample">
      <label>变体数量<input v-model.number="count" type="number" min="1" max="100" step="1" required></label>
      <label>采样种子<input v-model.number="seed" type="number" step="1" required></label>
      <button :disabled="busy">预览变体</button>
    </form>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <template v-if="items.length">
      <div class="actions">
        <button :disabled="busy || items.every(item => item.scene && (!requirement || item.linked))" @click="create(false)">生成变体</button>
        <button class="primary" data-testid="generate-and-run-batch" :disabled="busy || queued === items.length" @click="create(true)">生成并运行</button>
        <a v-if="queued" href="#/runs">查看运行历史</a>
        <span class="hint" role="status">已生成 {{ generated }}/{{ items.length }} · 已排队 {{ queued }}<template v-if="busy"> · 处理中…</template></span>
      </div>
      <details class="constraints"><summary>查看变体规格和处理状态</summary>
        <ol class="variant-list">
          <li v-for="(item, index) in items" :key="index">
            <span class="mono">种子 {{ item.spec.seed }}</span>
            <a v-if="item.scene" :href="`#${scenePath(item.scene)}`">场景版本 v{{ item.scene.version }}</a>
            <a v-if="item.runId" :href="`#/runs/${item.runId}`">运行 {{ item.runId }}</a>
            <p v-if="item.error" class="error" role="alert">{{ item.error }}</p>
            <details><summary class="hint">规格</summary><pre>{{ JSON.stringify(item.spec, null, 2) }}</pre></details>
          </li>
        </ol>
      </details>
    </template>
  </section>
</template>
