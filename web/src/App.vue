<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import RequirementsPage from './pages/RequirementsPage.vue'
import ScenariosPage from './pages/ScenariosPage.vue'
import RunsPage from './pages/RunsPage.vue'
import TracePage from './pages/TracePage.vue'
import ExperimentsPage from './pages/ExperimentsPage.vue'

const pages = [
  { id: 'requirements', label: '安全需求', icon: '▤', component: RequirementsPage },
  { id: 'scenarios', label: '参数化场景', icon: '▧', component: ScenariosPage },
  { id: 'runs', label: '仿真运行', icon: '▷', component: RunsPage },
  { id: 'trace', label: '证据追溯', icon: '⌘', component: TracePage },
  { id: 'experiments', label: '模型与实验', icon: '◈', component: ExperimentsPage },
]
const hash = ref(window.location.hash)
function updateRoute() { hash.value = window.location.hash }
onMounted(() => window.addEventListener('hashchange', updateRoute))
onUnmounted(() => window.removeEventListener('hashchange', updateRoute))
const route = computed(() => {
  const [path, query] = hash.value.slice(1).split('?')
  const [section, ...segments] = path.split('/').filter(Boolean)
  return { page: pages.find(item => item.id === section) ?? pages[0], segments, query: new URLSearchParams(query) }
})
</script>

<template>
  <div class="shell">
    <aside class="sidebar">
      <a href="#/requirements" class="brand" aria-label="MetaDrive 安全仿真平台">
        <span class="brand-mark" aria-hidden="true"><i></i><i></i><i></i></span>
        <span><strong>MetaDrive</strong><small>安全仿真平台</small></span>
      </a>
      <nav aria-label="工作区">
        <a v-for="page in pages" :key="page.id" :href="`#/${page.id}`"
          :aria-current="page.id === route.page.id ? 'page' : undefined">
          <span aria-hidden="true" class="nav-icon">{{ page.icon }}</span>{{ page.label }}
        </a>
      </nav>
    </aside>
    <div class="workspace">
      <div class="topbar"><span>工作区</span><span aria-hidden="true">/</span><strong>{{ route.page.label }}</strong></div>
      <main class="content">
        <component :is="route.page.component" :key="hash" :segments="route.segments" :query="route.query" />
      </main>
    </div>
  </div>
</template>
