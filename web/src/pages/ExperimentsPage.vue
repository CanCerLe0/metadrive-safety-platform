<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { api, type ExperimentJob, type ModelJob } from '../api'
import { message } from '../format'

const props = defineProps<{ segments: string[]; query: URLSearchParams }>()
const trainingIds = ref('')
const frozenIds = ref('')
const modelId = ref('')
const seed = ref(42)
const rounds = ref(3)
const perTemplate = ref(50)
const smoke = ref(false)
const model = ref<ModelJob>()
const experiment = ref<ExperimentJob>()
const history = ref<ExperimentJob[]>([])
const busy = ref(false)
const error = ref('')

const ids = (text: string) => [...new Set(text.split(/[\s,，;；]+/).map(item => item.trim()).filter(Boolean))]

async function load() {
  try {
    history.value = await api.experiments()
    if (props.segments[0]) experiment.value = await api.experiment(props.segments[0])
    else if (experiment.value) experiment.value = await api.experiment(experiment.value.id)
    if (modelId.value) model.value = await api.model(modelId.value)
  } catch (err) { error.value = message(err) }
}

async function act(work: () => Promise<void>) {
  busy.value = true
  error.value = ''
  try { await work() }
  catch (err) { error.value = message(err) }
  finally { busy.value = false }
}

function train() {
  return act(async () => {
    model.value = await api.trainModel({
      training_run_ids: ids(trainingIds.value), frozen_scenario_ids: ids(frozenIds.value),
      seed: Number(seed.value), max_iter_candidates: [20, 50, 100],
    })
    modelId.value = model.value.id
  })
}

function start() {
  return act(async () => {
    experiment.value = await api.createExperiment({ model_id: modelId.value,
      rounds: Number(rounds.value), per_template: Number(perTemplate.value),
      seed: Number(seed.value), smoke: smoke.value })
    history.value = [experiment.value, ...history.value]
  })
}

function open(id: string) {
  return act(async () => { experiment.value = await api.experiment(id) })
}

onMounted(load)
</script>

<template>
  <header class="page-header"><div><h1>模型训练与实验</h1>
    <p>按固定预算比较模型选择与随机对照，冻结测试只在完成后用于报告。</p></div>
    <button :disabled="busy" @click="load">刷新状态</button></header>
  <p v-if="error" class="error" role="alert">{{ error }}</p>
  <section class="panel form-panel">
    <h2>训练风险模型</h2>
    <p class="hint">填写有效归档运行 ID 和独立冻结场景 ID；完整协议需要 300 条初始运行与 200 条冻结测试运行。</p>
    <form data-testid="train-model" class="filters" @submit.prevent="train">
      <label>训练运行 ID<textarea v-model="trainingIds" name="training_run_ids" rows="3" required placeholder="以逗号或换行分隔"></textarea></label>
      <label>冻结场景 ID<textarea v-model="frozenIds" name="frozen_scenario_ids" rows="3" required placeholder="以逗号或换行分隔"></textarea></label>
      <button :disabled="busy">排入训练</button>
    </form>
    <p v-if="model">模型任务 {{ model.id }} · {{ model.status }} · 版本 {{ model.model_version ?? '等待训练' }}
      <span v-if="model.metrics?.validation_mae != null"> · 验证 MAE {{ model.metrics.validation_mae.toFixed(3) }}</span>
      <span v-if="model.error"> · {{ model.error }}</span></p>
  </section>
  <section class="panel form-panel">
    <h2>同预算实验</h2>
    <form data-testid="create-experiment" class="filters" @submit.prevent="start">
      <label>已完成模型任务 ID<input v-model.trim="modelId" name="model_id" required></label>
      <label>随机种子<input v-model.number="seed" type="number" required></label>
      <label>轮数<input v-model.number="rounds" type="number" min="1" max="20" required></label>
      <label>每轮每模板次数<input v-model.number="perTemplate" type="number" min="1" max="100" required></label>
      <label><input v-model="smoke" type="checkbox">缩小预算烟测</label>
      <button :disabled="busy">创建实验</button>
    </form>
    <p class="hint">正式协议固定 3 轮，每轮三类模板各 50 条；模型与随机组各 450 次新增仿真。</p>
  </section>
  <section class="panel">
    <h2>实验历史</h2>
    <ul class="record-list"><li v-for="item in history" :key="item.id">
      <button @click="open(item.id)">{{ item.id }}</button><span>{{ item.status }}</span>
    </li></ul>
    <p v-if="!history.length" class="empty">暂无实验任务</p>
  </section>
  <section v-if="experiment" class="panel">
    <h2>实验 {{ experiment.id }}</h2>
    <p>状态：{{ experiment.status }} <span v-if="experiment.error">· {{ experiment.error }}</span></p>
    <template v-if="experiment.report">
      <p v-if="experiment.report.smoke" data-testid="smoke-report-badge">缩小预算烟测 · 非正式协议结果</p>
      <p>冻结测试 MAE：模型选择 {{ experiment.report.frozen_mae.guided ?? '未覆盖' }} ·
        随机对照 {{ experiment.report.frozen_mae.random ?? '未覆盖' }}</p>
      <div class="table-scroll"><table><thead><tr><th>组别</th><th>轮次</th><th>仿真</th><th>有效</th><th>有效率</th>
        <th>风险发现</th><th>碰撞</th><th>每发现成本</th><th>多样性</th><th>训练样本</th><th>验证 MAE</th><th>低 TTC 召回</th><th>模型版本</th></tr></thead><tbody>
        <tr v-for="row in experiment.report.guided" :key="`g-${row.round}`"><td>模型选择</td><td>{{ row.round }}</td>
          <td>{{ row.simulations }}</td><td>{{ row.valid_count }}</td><td>{{ (row.valid_rate * 100).toFixed(1) }}%</td><td>{{ row.discoveries }}</td>
          <td>{{ row.collisions }}</td><td>{{ row.simulations_per_discovery ?? '无发现' }}</td>
          <td>{{ row.diversity.toFixed(3) }}</td><td>{{ row.training_sample_count ?? '未计算' }}</td>
          <td>{{ row.validation_mae?.toFixed(3) ?? '未计算' }}</td>
          <td>{{ row.validation_low_ttc_recall != null ? `${(row.validation_low_ttc_recall * 100).toFixed(1)}%` : '未计算' }}</td>
          <td class="mono">{{ row.model_version }}</td></tr>
        <tr v-for="row in experiment.report.random" :key="`r-${row.round}`"><td>随机对照</td><td>{{ row.round }}</td>
          <td>{{ row.simulations }}</td><td>{{ row.valid_count }}</td><td>{{ (row.valid_rate * 100).toFixed(1) }}%</td><td>{{ row.discoveries }}</td>
          <td>{{ row.collisions }}</td><td>{{ row.simulations_per_discovery ?? '无发现' }}</td>
          <td>{{ row.diversity.toFixed(3) }}</td><td>{{ row.training_sample_count ?? '未计算' }}</td>
          <td>{{ row.validation_mae?.toFixed(3) ?? '未计算' }}</td>
          <td>{{ row.validation_low_ttc_recall != null ? `${(row.validation_low_ttc_recall * 100).toFixed(1)}%` : '未计算' }}</td>
          <td class="mono">{{ row.model_version }}</td></tr>
      </tbody></table></div>
    </template>
  </section>
</template>
