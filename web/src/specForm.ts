import type { Field, Schema, Spec, Template } from './api'

type Value = Field['default']

function resolve(schema: Schema | undefined, root: Schema): Schema | undefined {
  if (schema?.$ref?.startsWith('#/$defs/')) return root.$defs?.[schema.$ref.slice(8)]
  return schema
}

export function fieldSchema(template: Template, path: string): Schema | undefined {
  const root = template.json_schema
  return path.split('.').reduce<Schema | undefined>((node, key) => {
    const current = resolve(node, root)
    return /^\d+$/.test(key) ? current?.items : current?.properties?.[key]
  }, root)
}

function inputSchema(template: Template, field: Field) {
  const schema = resolve(fieldSchema(template, field.path), template.json_schema)
  return schema?.anyOf?.find(item => item.type !== 'null') ?? schema
}

export function inputType(template: Template, field: Field) {
  const type = inputSchema(template, field)?.type
  if (type) return type
  if (typeof field.default === 'number') return 'number'
  if (typeof field.default === 'boolean') return 'boolean'
  return 'string'
}

export function bounds(template: Template, field: Field) {
  const schema = inputSchema(template, field)
  return {
    minimum: field.minimum ?? schema?.minimum,
    maximum: field.maximum ?? schema?.maximum,
    exclusiveMinimum: schema?.exclusiveMinimum,
    exclusiveMaximum: schema?.exclusiveMaximum,
  }
}

export function enumValues(template: Template, field: Field) {
  return inputSchema(template, field)?.enum
}

function read(spec: unknown, path: string) {
  return path.split('.').reduce<unknown>((value, key) => {
    return value && typeof value === 'object' && Object.hasOwn(value, key) ? (value as Record<string, unknown>)[key] : undefined
  }, spec)
}

export function formValues(template: Template, spec?: Spec) {
  return Object.fromEntries(template.form_fields.map(field => {
    const previous = read(spec, field.path)
    return [field.path, previous === undefined ? field.default : previous as Value]
  }))
}

export function buildSpec(template: Template, values: Record<string, Value>, original?: Spec): Spec {
  const spec: Spec = original ? JSON.parse(JSON.stringify(original)) : {
    template_id: template.template_id, template_version: template.template_version,
  }
  for (const field of template.form_fields) {
    let value = values[field.path]
    const type = inputType(template, field)
    const { minimum, maximum, exclusiveMinimum, exclusiveMaximum } = bounds(template, field)
    if (type === 'integer' || type === 'number') {
      if (value === '' && field.default === null) value = null
      if (value !== null || field.default !== null) {
        const number = typeof value === 'number' || (typeof value === 'string' && value.trim()) ? Number(value) : NaN
        if (!Number.isFinite(number)) throw new Error(`${field.label}请输入数值`)
        if (type === 'integer' && !Number.isSafeInteger(number)) throw new Error(`${field.label}请输入整数`)
        if (minimum != null && number < minimum) throw new Error(`${field.label}不能小于 ${minimum}`)
        if (maximum != null && number > maximum) throw new Error(`${field.label}不能大于 ${maximum}`)
        if (exclusiveMinimum != null && number <= exclusiveMinimum) throw new Error(`${field.label}必须大于 ${exclusiveMinimum}`)
        if (exclusiveMaximum != null && number >= exclusiveMaximum) throw new Error(`${field.label}必须小于 ${exclusiveMaximum}`)
        value = number
      }
    } else if (typeof value === 'string') {
      const schema = inputSchema(template, field)
      if (schema?.minLength != null && value.length < schema.minLength) throw new Error(`${field.label}至少需要 ${schema.minLength} 个字符`)
      if (schema?.maxLength != null && value.length > schema.maxLength) throw new Error(`${field.label}最多允许 ${schema.maxLength} 个字符`)
    }
    const choices = enumValues(template, field)
    if (choices && !choices.includes(value)) throw new Error(`${field.label}不在允许的取值内`)
    const keys = field.path.split('.')
    if (keys.some(key => !key || ['__proto__', 'prototype', 'constructor'].includes(key))) {
      throw new Error(`模板字段路径无效：${field.path}`)
    }
    let target: Record<string, unknown> = spec
    for (const [index, key] of keys.slice(0, -1).entries()) {
      target[key] ??= /^\d+$/.test(keys[index + 1]) ? [] : {}
      target = target[key] as Record<string, unknown>
    }
    target[keys[keys.length - 1]] = value
  }
  return spec
}
