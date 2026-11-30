<script setup lang="ts">
import { computed, ref, watchEffect } from 'vue'
import type { Trajectory } from '../api'

const props = defineProps<{ trajectory: Trajectory }>()
const canvas = ref<HTMLCanvasElement>()
const index = ref(0)
const selected = computed(() => props.trajectory.steps[index.value])
const colors = ['#4ee5c0', '#ffb769', '#aad0ff', '#f3a8e1', '#ecdf78']
const tracks = computed(() => {
  const steps = props.trajectory.steps
  const actors = [...new Set(steps.flatMap(step => Object.keys(step.actors)))].sort()
  return [
    { id: '__ego__', name: '自车', points: steps.map(step => step.ego.position), color: colors[0] },
    ...actors.map((id, i) => ({ id, name: id, points: steps.map(step => step.actors[id]?.position),
      color: colors[1 + i % (colors.length - 1)] })),
  ]
})

watchEffect(() => {
  const surface = canvas.value
  if (!surface) return
  const ctx = surface.getContext('2d')
  if (!ctx) return
  const { width, height } = surface
  const drawn = tracks.value
  const selectedIndex = index.value
  const collision = selected.value?.ego.collision
  let left = Infinity, right = -Infinity, bottom = Infinity, top = -Infinity
  for (const track of drawn) {
    for (const point of track.points) {
      if (!point) continue
      left = Math.min(left, point[0]); right = Math.max(right, point[0])
      bottom = Math.min(bottom, point[1]); top = Math.max(top, point[1])
    }
  }
  ctx.clearRect(0, 0, width, height)
  if (!Number.isFinite(left)) return
  const scale = Math.min((width - 92) / Math.max(right - left, 1), (height - 76) / Math.max(top - bottom, 1))
  const x = (n: number) => width / 2 + (n - (left + right) / 2) * scale
  const y = (n: number) => height / 2 - (n - (bottom + top) / 2) * scale
  const grid = 10 * Math.max(1, Math.ceil(36 / (10 * scale)))
  ctx.strokeStyle = '#2b3a4e'
  ctx.fillStyle = '#b4c4d4'
  ctx.lineWidth = 1
  ctx.font = '12px monospace'
  ctx.beginPath()
  const firstX = Math.ceil((left - 20 / scale) / grid) * grid
  const lastX = right + 20 / scale
  for (let n = firstX; n <= lastX; n += grid) {
    ctx.moveTo(x(n), 18); ctx.lineTo(x(n), height - 34)
    ctx.fillText(`${n}`, x(n) + 3, height - 16)
  }
  const firstY = Math.ceil((top + bottom) / 2 / grid - (height / 2 - 20) / (scale * grid)) * grid
  for (let n = firstY; y(n) >= 20; n += grid) {
    if (y(n) > height - 36) continue
    ctx.moveTo(40, y(n)); ctx.lineTo(width - 20, y(n))
    ctx.fillText(`${n}`, 9, y(n) - 3)
  }
  ctx.stroke()
  ctx.fillText('X / m', width - 55, height - 16)
  ctx.fillText('Y / m', 9, 17)
  for (const track of drawn) {
    ctx.strokeStyle = track.color
    ctx.fillStyle = track.id === '__ego__' && collision ? '#ff766a' : track.color
    ctx.lineWidth = 2.5
    ctx.beginPath()
    let continuous = false
    for (const point of track.points) {
      if (point && continuous) ctx.lineTo(x(point[0]), y(point[1]))
      else if (point) ctx.moveTo(x(point[0]), y(point[1]))
      continuous = !!point
    }
    ctx.stroke()
    const point = track.points[selectedIndex]
    if (point) {
      ctx.beginPath()
      ctx.arc(x(point[0]), y(point[1]), 5.5, 0, Math.PI * 2)
      ctx.fill()
    }
  }
})
</script>

<template>
  <div v-if="trajectory.steps.length" class="trajectory">
    <canvas ref="canvas" width="960" height="340" role="img" aria-label="二维俯视轨迹">二维俯视轨迹</canvas>
    <div class="trajectory-controls"><label>仿真时间<input v-model.number="index" type="range" min="0" :max="trajectory.steps.length - 1"></label>
      <output class="mono">{{ selected?.sim_time_s.toFixed(1) }} s</output></div>
    <ul class="legend"><li v-for="track in tracks" :key="track.id"><span :style="{ background: track.color }"></span>{{ track.name }}</li></ul>
  </div>
  <p v-else class="hint">该轨迹没有可绘制的坐标。</p>
</template>
