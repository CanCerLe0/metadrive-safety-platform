<script setup lang="ts">
import { computed, ref } from 'vue'
import type { Spec, Template } from '../api'
import { message } from '../format'
import { bounds, buildSpec, enumValues, formValues, inputType } from '../specForm'

const props = defineProps<{ template: Template; original?: Spec; busy: boolean }>()
const emit = defineEmits<{ save: [spec: Spec] }>()
const values = ref(formValues(props.template, props.original))
const error = ref('')
const rules = computed(() => props.template.json_schema['x-cross-field-hints'] ?? props.template.json_schema['x-cross-field-rules'] ?? [])
const fields = computed(() => props.template.form_fields.map(field => ({
  ...field, ...bounds(props.template, field), choices: enumValues(props.template, field), type: inputType(props.template, field),
})))

function submit() {
  error.value = ''
  try { emit('save', buildSpec(props.template, values.value, props.original)) }
  catch (err) { error.value = message(err) }
}
</script>

<template>
  <form data-testid="scenario-form" novalidate @submit.prevent="submit">
    <fieldset :disabled="busy">
      <div class="fields compact-fields">
        <label v-for="(field, index) in fields" :key="field.path">
          <span>{{ field.label }} <span v-if="field.unit" class="hint">· {{ field.unit }}</span></span>
          <select v-if="field.choices" v-model="values[field.path]" :name="field.path" :disabled="field.editable === false">
            <option v-for="(choice, i) in field.choices" :key="i" :value="choice">{{ choice }}</option>
          </select>
          <input v-else-if="field.type === 'boolean'" v-model="values[field.path]" :name="field.path" type="checkbox" :disabled="field.editable === false">
          <input v-else v-model="values[field.path]" :name="field.path" :type="['integer', 'number'].includes(field.type) ? 'number' : 'text'"
            :step="field.type === 'integer' ? '1' : 'any'" :readonly="field.editable === false"
            :min="field.minimum" :max="field.maximum" :aria-describedby="`field-hint-${index}`">
          <small :id="`field-hint-${index}`" class="hint">
            <template v-if="field.editable === false">由模板固定</template>
            <template v-else-if="field.minimum != null && field.maximum != null">{{ field.minimum }} – {{ field.maximum }}</template>
            <template v-else-if="field.minimum != null">≥ {{ field.minimum }}</template>
            <template v-else-if="field.maximum != null">≤ {{ field.maximum }}</template>
            <template v-else-if="field.exclusiveMinimum != null">&gt; {{ field.exclusiveMinimum }}</template>
            <template v-else-if="field.exclusiveMaximum != null">&lt; {{ field.exclusiveMaximum }}</template>
          </small>
        </label>
      </div>
      <details v-if="rules.length" class="constraints" open>
        <summary>组合约束</summary>
        <ul><li v-for="rule in rules" :key="rule">{{ rule }}</li></ul>
      </details>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <div class="actions"><button class="primary">{{ busy ? '正在生成…' : original ? '保存新版本' : '生成场景版本' }}</button></div>
    </fieldset>
  </form>
</template>
