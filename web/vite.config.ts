import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

const proxy = {
  '/api': { target: process.env.SAFETY_API_ORIGIN ?? 'http://127.0.0.1:8000', ws: true },
}

export default defineConfig({
  plugins: [vue()],
  server: { proxy },
  preview: { proxy },
  test: { environment: 'jsdom' },
})
