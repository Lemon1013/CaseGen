<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute, type LocationQueryRaw } from 'vue-router'
import { ArrowDown, EditPen } from '@element-plus/icons-vue'
import { pageId, type Group } from '../navigation'

const props = defineProps<{
  group: Group
  collapsed: boolean
  projectQuery: LocationQueryRaw
}>()
const emit = defineEmits<{ expandSidebar: [] }>()
const route = useRoute()
const currentPage = computed(() => pageId(route.path))
const active = computed(() => props.group.pages.some(page => page.id === currentPage.value))
const expanded = ref(props.group.id === 'design' || active.value)

watch([active, () => route.path], ([isActive]) => {
  if (isActive) expanded.value = true
})

function openSidebar() {
  expanded.value = true
  emit('expandSidebar')
}

const panel = ref<HTMLElement>()
// Keep the expanded entries visible in the scrolling sidebar without reading
// layout on every animation frame.
let cancelReveal: (() => void) | undefined
watch(expanded, async (open) => {
  cancelReveal?.()
  cancelReveal = undefined
  const wrap = panel.value
  const nav = wrap?.closest('nav')
  if (!open || props.collapsed || !wrap || !nav) return

  await nextTick()
  if (wrap !== panel.value || !expanded.value) return

  const reveal = () => {
    const navRect = nav.getBoundingClientRect()
    const bottomLimit = navRect.bottom - parseFloat(getComputedStyle(nav).paddingBottom)
    const group = wrap.closest('.nav-group')
    const header = group?.querySelector<HTMLElement>('button[aria-controls]')
    const menu = wrap.querySelector<HTMLElement>('.nav-submenu')
    if (!group || !header || !menu) return
    const finalBottom = group.getBoundingClientRect().top + header.getBoundingClientRect().height + menu.getBoundingClientRect().height
    const overflow = finalBottom - bottomLimit
    if (overflow > 0) {
      nav.scrollTo({ top: nav.scrollTop + Math.ceil(overflow), behavior: 'smooth' })
    }
  }

  if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    reveal()
    return
  }
  // The submenu grows over 150ms, so scroll only after the final height exists.
  const onEnd = (event: TransitionEvent) => {
    if (event.target !== wrap || event.propertyName !== 'grid-template-rows') return
    cancelReveal?.()
    cancelReveal = undefined
    reveal()
  }
  const timer = window.setTimeout(() => {
    if (cancelReveal) {
      cancelReveal()
      cancelReveal = undefined
      reveal()
    }
  }, 180)
  wrap.addEventListener('transitionend', onEnd)
  cancelReveal = () => {
    window.clearTimeout(timer)
    wrap.removeEventListener('transitionend', onEnd)
  }
})
</script>

<template>
  <section class="nav-group" :class="{ 'nav-divider': group.id === 'ai', collapsed }">
    <router-link
      v-if="group.pages.length === 1"
      :to="{ path: '/' + group.pages[0]!.id, query: projectQuery }"
      class="nav-item" :class="{ active }"
      :title="group.pages[0]!.label" :aria-label="group.pages[0]!.label"
    >
      <el-icon :size="18"><component :is="group.id === 'ai' ? EditPen : group.icon" /></el-icon>
      <span v-if="!collapsed">{{ group.pages[0]!.label }}</span>
    </router-link>
    <template v-else>
      <el-popover
        :disabled="!collapsed" :persistent="false" placement="right-start" trigger="hover"
        :width="184" :show-after="80" :hide-after="150" :show-arrow="false"
        :popper-style="{ padding: '6px', background: '#18181b', border: '1px solid #303035' }"
      >
        <template #reference>
          <button
            v-show="collapsed"
            type="button" class="nav-item" :aria-label="group.label"
            :class="{ 'group-active': active }" @click="openSidebar"
          >
            <el-icon :size="18"><component :is="group.icon" /></el-icon>
          </button>
        </template>
        <div class="flyout-label">{{ group.label }}</div>
        <router-link
          v-for="page in group.pages" :key="page.id" :to="{ path: '/' + page.id, query: projectQuery }"
          class="nav-item" :class="{ active: currentPage === page.id }"
        >{{ page.label }}</router-link>
      </el-popover>
      <button
        v-show="!collapsed"
        type="button" class="nav-item" :class="{ 'group-active': active }"
        :aria-expanded="expanded" :aria-controls="'nav-' + group.id"
        @click="expanded = !expanded"
      >
        <el-icon :size="18"><component :is="group.icon" /></el-icon>
        {{ group.label }}
        <el-icon class="nav-chevron" :size="13"><ArrowDown /></el-icon>
      </button>
      <div ref="panel" :id="'nav-' + group.id" class="nav-submenu-wrap" :class="{ open: expanded }" :inert="!expanded">
        <div class="nav-submenu-clip">
          <div class="nav-submenu">
            <router-link
              v-for="page in group.pages" :key="page.id" :to="{ path: '/' + page.id, query: projectQuery }"
              class="nav-item" :class="{ active: currentPage === page.id }"
            >{{ page.label }}</router-link>
          </div>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.nav-group { position: relative; flex: none; }
.collapsed .nav-submenu { display: none; }
.collapsed .nav-item { justify-content: center; padding: 0; gap: 0; }

.nav-divider {
  border-top: 1px solid #27272a;
  margin-top: 10px;
  padding-top: 12px;
}

.nav-item {
  box-sizing: border-box;
  width: 100%;
  height: 42px;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 0 13px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: #c4c4cc;
  font: inherit;
  font-size: 14px;
  text-decoration: none;
  white-space: nowrap;
  cursor: pointer;
}

.nav-item:hover, .nav-item:focus-visible {
  background: #202024;
  color: #fff;
}

.nav-item.group-active { color: #fff; font-weight: 600; }
.nav-item.group-active > .el-icon:first-child { color: #34d6aa; }
.nav-chevron { margin-left: auto; color: #8e8e98; transition: transform 150ms ease-out; }
.nav-item[aria-expanded="false"] .nav-chevron { transform: rotate(-90deg); }
.nav-submenu-wrap {
  display: grid;
  grid-template-rows: 0fr;
  transition: grid-template-rows 150ms ease-out;
}
.nav-submenu-wrap.open { grid-template-rows: 1fr; }
.nav-submenu-clip { min-height: 0; overflow: hidden; }
.nav-submenu {
  margin-left: 21px;
  border-left: 1px solid #343438;
  padding: 2px 0 6px 8px;
  opacity: 0;
  transform: translateY(-6px);
  transition: opacity 150ms ease-out, transform 150ms ease-out;
}
.nav-submenu-wrap.open .nav-submenu { opacity: 1; transform: translateY(0); }
.nav-submenu .nav-item { height: 37px; color: #adadb7; }
.nav-submenu .nav-item:hover { color: #fff; }
.nav-item.active {
  color: #59e4bc;
  background: rgba(16, 185, 129, 0.14);
  font-weight: 600;
}
.flyout-label {
  padding: 8px 13px;
  color: #a1a1aa;
  font-size: 12px;
  line-height: 1.7;
}
@media (prefers-reduced-motion: reduce) {
  .nav-chevron { transition: none; }
  .nav-submenu-wrap, .nav-submenu { transition: none; }
}
</style>
