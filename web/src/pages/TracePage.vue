<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, type Link, type Requirement, type RequirementTrace, type Scene, type SceneTrace } from '../api'
import { message, safetyNames, shortId, statusNames, ttc } from '../format'
import { scenePath } from '../navigation'

const props = defineProps<{ segments: string[]; query: URLSearchParams }>()
const [kind, id] = props.segments
const requirement = ref<RequirementTrace>()
const scenario = ref<SceneTrace>()
const runs = computed(() => requirement.value?.runs ?? scenario.value?.runs ?? [])
const links = computed(() => requirement.value?.links ?? scenario.value?.links ?? [])
const options = ref<{ requirements: Requirement[]; scenarios: Scene[] }>({ requirements: [], scenarios: [] })
const loading = ref(true)
const error = ref('')
const verifiedVersions = computed(() => new Set(runs.value
  .filter(run => run.status === 'completed' && run.valid && run.trajectory_sha256)
  .map(run => run.scenario_version_id)))
const matchedRequirement = (link: Link) => scenario.value?.requirements.find(item => item.id === link.requirement_version_id)
const matchedScene = (link: Link) => requirement.value?.scenes.find(item => item.id === link.scenario_version_id)
const verified = (link: Link) => link.status === 'current' && verifiedVersions.value.has(link.scenario_version_id)

onMounted(async () => {
  try {
    if (kind === 'requirements' && id) requirement.value = await api.requirementTrace(id)
    else if (kind === 'scenarios' && id) scenario.value = await api.sceneTrace(id)
    else {
      const [requirements, scenarios] = await Promise.all([api.requirements({ limit: 10 }), api.scenarios({ limit: 10 })])
      options.value = { requirements: requirements.items, scenarios: scenarios.items }
    }
  } catch (err) { error.value = message(err) }
  finally { loading.value = false }
})
</script>

<template>
  <a v-if="id" class="back" href="#/trace">← 返回证据追溯</a>
  <header class="page-header">
    <div><h1>{{ requirement ? '需求追溯' : scenario ? '场景追溯' : '证据追溯' }}</h1>
      <p v-if="requirement">{{ requirement.requirement.code }} · {{ requirement.requirement.title }} · v{{ requirement.requirement.version }}</p>
      <p v-else-if="scenario" class="mono">{{ scenario.scenario.scenario_id }} · 场景版本 v{{ scenario.scenario.version }}</p>
      <p v-else>从需求或场景查看关联版本、运行证据和复验状态。</p></div>
    <div class="actions">
      <a v-if="requirement" class="button" href="#/requirements">返回需求列表</a>
      <a v-if="requirement" class="button" :href="`#/requirements/${requirement.requirement.requirement_id}`">需求详情</a>
      <a v-if="scenario" class="button" :href="`#${scenePath(scenario.scenario)}`">查看场景版本 v{{ scenario.scenario.version }}</a>
    </div>
  </header>
  <p v-if="loading" class="hint" role="status">正在加载追溯记录…</p>
  <p v-if="error" class="error" role="alert">{{ error }}</p>
  <template v-if="!id && !loading">
    <div class="columns">
      <section class="panel form-panel"><div class="section-heading"><h2>按需求</h2><a href="#/requirements">需求列表</a></div>
        <ul v-if="options.requirements.length" class="record-list"><li v-for="item in options.requirements" :key="item.id">
          <a :href="`#/trace/requirements/${item.requirement_id}`">{{ item.code }}</a><span>{{ item.title }}</span><span class="tag">v{{ item.version }}</span>
        </li></ul><p v-else class="hint">暂无需求。</p></section>
      <section class="panel form-panel"><div class="section-heading"><h2>按场景</h2><a href="#/scenarios">场景列表</a></div>
        <ul v-if="options.scenarios.length" class="record-list"><li v-for="item in options.scenarios" :key="item.id">
          <a :href="`#/trace/scenarios/${item.scenario_id}`">{{ item.template_id }}</a><span class="mono">{{ shortId(item.scenario_id) }}</span><span class="tag">v{{ item.version }}</span>
        </li></ul><p v-else class="hint">暂无场景。</p></section>
    </div>
  </template>
  <template v-if="requirement || scenario">
    <section class="panel">
      <div class="panel-title"><h2>版本关联</h2></div>
      <div class="table-scroll">
        <table><thead><tr><th>需求版本</th><th>场景版本</th><th>复验状态</th><th>依据</th></tr></thead>
          <tbody><tr v-for="link in links" :key="link.id">
            <td v-if="scenario && matchedRequirement(link)">
              <a :href="`#/trace/requirements/${matchedRequirement(link)?.requirement_id}`">{{ matchedRequirement(link)?.code }}</a>
              <span class="tag">v{{ matchedRequirement(link)?.version }}</span>
            </td>
            <td v-else-if="requirement && link.requirement_version_id === requirement.requirement.id">{{ requirement.requirement.code }} v{{ requirement.requirement.version }}</td>
            <td v-else class="mono" :title="link.requirement_version_id">{{ shortId(link.requirement_version_id) }}</td>
            <td v-if="requirement && matchedScene(link)">
              <a :href="`#/trace/scenarios/${matchedScene(link)?.scenario_id}`">{{ matchedScene(link)?.template_id }}</a>
              <a class="tag" :href="`#/scenarios/${matchedScene(link)?.scenario_id}/versions/${link.scenario_version_id}`">v{{ matchedScene(link)?.version }}</a>
            </td>
            <td v-else-if="scenario"><a :href="`#/scenarios/${scenario.scenario.scenario_id}/versions/${link.scenario_version_id}`">
              {{ link.scenario_version_id === scenario.scenario.id ? `v${scenario.scenario.version}` : `历史版本 ${shortId(link.scenario_version_id)}` }}</a></td>
            <td v-else class="mono">{{ link.scenario_version_id }}</td>
            <td><span class="tag" :data-state="verified(link) ? 'safe' : 'pending'">{{ verified(link) ? '已验证' : '待复验' }}</span></td>
            <td>{{ link.status === 'stale' ? '需求或场景版本已变更' : verified(link) ? '关联版本已有可复验的有效运行' : '等待关联版本的可复验运行' }}</td>
          </tr></tbody></table>
      </div>
      <div v-if="!links.length" class="empty">暂无关联版本</div>
    </section>
    <section class="panel">
      <div class="panel-title"><h2>运行证据</h2>
        <a v-if="requirement" :href="`#/runs?requirement_id=${requirement.requirement.requirement_id}`">筛选该需求的运行</a>
        <a v-if="scenario" :href="`#/runs?scenario_id=${scenario.scenario.scenario_id}`">筛选该场景的运行</a>
      </div>
      <div class="table-scroll">
        <table><thead><tr><th>运行 ID</th><th>版本 ID</th><th>状态</th><th>最小 TTC</th><th v-if="requirement">安全标记</th></tr></thead>
          <tbody><tr v-for="run in runs" :key="run.run_id">
            <td class="mono"><a :href="`#/runs/${run.run_id}/result`">{{ run.run_id }}</a></td>
            <td class="mono" :title="run.scenario_version_id">{{ shortId(run.scenario_version_id) }}</td>
            <td><span class="tag" :data-state="run.status">{{ statusNames[run.status] }}</span></td><td>{{ ttc(run.min_ttc) }}</td>
            <td v-if="requirement"><span v-if="run.label" class="tag" :data-state="run.label.value">{{ safetyNames[run.label.value] }}</span><span v-else>—</span></td>
          </tr></tbody></table>
      </div>
      <div v-if="!runs.length" class="empty">暂无已归档的运行证据</div>
    </section>
  </template>
</template>
