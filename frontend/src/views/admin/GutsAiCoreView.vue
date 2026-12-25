<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { CoreProfileMismatch, getCoreStatus, type GutsAiCoreStatus } from '@/api/admin/gutsaiCore'
import NewFeatureBadge from '@/components/common/NewFeatureBadge.vue'
import Icon from '@/components/icons/Icon.vue'
import AppLayout from '@/components/layout/AppLayout.vue'
import { coreEnabled, coreNoticeId, marketPath } from '@/features/gutsai/entry'
import { coreMessages } from '@/features/gutsai/messages'
import SchedulerOverview from '@/features/gutsai/SchedulerOverview.vue'
import { useAdminSettingsStore } from '@/stores/adminSettings'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const settings = useAdminSettingsStore()
const { t: coreText, locale } = useI18n({ useScope: 'local', messages: coreMessages, fallbackRoot: false })
const status = shallowRef<GutsAiCoreStatus | null>(null)
const loading = shallowRef(false)
const errorKey = shallowRef<'loadError' | 'profileMismatch' | null>(null)
const checkedAt = shallowRef<Date | null>(null)
const adminId = computed(() => coreEnabled && auth.isAdmin ? auth.user?.id : undefined)
const version = computed(() => {
  const value = status.value?.version
  if (typeof value !== 'string' || !value.trim() || value.trim() === 'unknown') return coreText('unavailable')
  return value.trim()
})
const disconnected = computed(() => {
  const update = status.value?.update
  return update?.enabled === false && update.state === 'not_configured' && update.reason === 'controller_not_connected'
})

const links = computed(() => {
  const items = [
    {
      path: '/admin/priority-scheduling',
      icon: 'swap',
      label: 'priority',
      visible: !settings.smartOpsHiddenMenuItems.includes('/admin/priority-scheduling')
    },
    { path: '/admin/accounts', icon: 'users', label: 'accounts', visible: true },
    { path: '/admin/usage', icon: 'chartBar', label: 'usage', visible: true },
    { path: '/admin/ops', icon: 'monitorPulse', label: 'monitoring', visible: settings.opsMonitoringEnabled },
    { path: marketPath, icon: 'trendingUp', label: 'market', visible: true }
  ] as const
  return items.filter(item => item.visible)
})

let request: AbortController | undefined
async function refresh() {
  if (adminId.value == null || loading.value) return
  const controller = new AbortController()
  request = controller
  loading.value = true
  errorKey.value = null
  try {
    const data = await getCoreStatus(controller.signal)
    if (controller.signal.aborted) return
    status.value = data
    checkedAt.value = new Date()
  } catch (error) {
    if (controller.signal.aborted) return
    status.value = null
    checkedAt.value = null
    errorKey.value = error instanceof CoreProfileMismatch ? 'profileMismatch' : 'loadError'
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

watch(adminId, (id, _, onCleanup) => {
  onCleanup(() => request?.abort())
  status.value = null
  checkedAt.value = null
  errorKey.value = null
  loading.value = false
  if (id != null) void refresh()
}, { immediate: true })
</script>

<template>
  <AppLayout>
    <div v-if="adminId != null" class="mx-auto max-w-7xl space-y-5">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex items-center gap-3">
          <h1 class="text-xl font-semibold tracking-tight">{{ coreText('overview') }}</h1>
          <NewFeatureBadge :notice-id="coreNoticeId" :user-id="adminId" />
        </div>
        <div class="flex flex-wrap items-center justify-between gap-3 max-sm:w-full">
          <span v-if="checkedAt" class="text-xs text-gray-500 dark:text-dark-400">
            {{ coreText('checked') }}
            <time :datetime="checkedAt.toISOString()">{{ checkedAt.toLocaleTimeString(locale) }}</time>
          </span>
          <button type="button" class="btn btn-secondary btn-sm" :disabled="loading" data-testid="core-refresh" @click="refresh">
            <Icon name="refresh" size="sm" :class="{ 'motion-safe:animate-spin': loading }" aria-hidden="true" />
            {{ coreText(errorKey ? 'retry' : 'refresh') }}
          </button>
        </div>
      </div>

      <p v-if="errorKey" role="alert" class="card p-5 text-sm text-red-700 dark:text-red-300">
        {{ coreText(errorKey) }}
      </p>
      <p v-if="loading" role="status" :class="status ? 'sr-only' : 'card p-5 text-sm'">
        {{ coreText('loading') }}
      </p>

      <template v-if="status">
        <section class="runtime relative isolate overflow-hidden rounded-2xl px-5 py-6 sm:px-7 sm:py-8" :aria-label="coreText('overview')">
          <svg class="tide" viewBox="0 0 560 160" preserveAspectRatio="none" fill="none" aria-hidden="true">
            <g v-for="i in 22" :key="i" :opacity="0.9 - i * 0.03">
              <path :d="`M0 96 C160 ${170-i*5} 240 ${-80+i*7} 366 70 S530 ${110-i*4} 580 53`" stroke="#50f5d5" />
              <path :d="`M0 102 C185 ${-28+i*6} 244 ${212-i*4} 385 83 S516 ${65+i*5} 580 97`" stroke="#71aeff" />
            </g>
          </svg>
          <dl class="flex min-w-0 flex-wrap gap-x-8 gap-y-5 sm:gap-x-14">
            <div class="min-w-0">
              <dt class="text-sm text-slate-300">{{ coreText('version') }}</dt>
              <dd class="mt-2 break-all font-mono text-2xl font-semibold tracking-tight sm:text-3xl">{{ version }}</dd>
            </div>
            <div>
              <dt class="text-sm text-slate-300">{{ coreText('profile') }}</dt>
              <dd class="mt-2 text-2xl font-semibold tracking-tight text-[#50f5d5] sm:text-3xl">
                Core
              </dd>
            </div>
          </dl>
        </section>

        <div class="panels grid gap-5" :aria-busy="loading">
          <SchedulerOverview :scheduler="status.scheduler" />
          <section class="card flex min-w-0 flex-col p-5 sm:p-6" aria-labelledby="core-update">
            <h2 id="core-update" class="flex items-center gap-2 text-lg font-semibold">
              <Icon name="download" aria-hidden="true" />
              {{ coreText('updateCenter') }}
            </h2>
            <div class="my-5 flex-1">
              <p class="font-medium">{{ coreText(disconnected ? 'disconnected' : 'unknownUpdate') }}</p>
              <p id="update-reason" class="mt-1 text-sm leading-6 text-gray-600 dark:text-dark-300">
                {{ coreText(disconnected ? 'disconnectedHint' : 'unknownUpdateHint') }}
              </p>
            </div>
            <button type="button" disabled class="btn btn-secondary w-full" aria-describedby="update-reason">
              <Icon name="lock" size="sm" aria-hidden="true" />
              {{ coreText('update') }}
            </button>
          </section>
        </div>
      </template>

      <nav v-if="status" class="card shortcuts p-5 sm:p-6" aria-labelledby="core-links">
        <h2 id="core-links" class="mb-4 text-lg font-semibold">{{ coreText('links') }}</h2>
        <div class="flex flex-wrap gap-3">
          <RouterLink
            v-for="link in links"
            :key="link.path"
            :to="link.path"
            class="shortcut flex items-center gap-2 rounded-xl border border-gray-200 px-3 py-3.5 text-sm font-medium hover:border-teal-500 hover:bg-teal-50 focus-visible:ring-2 focus-visible:ring-teal-500 dark:border-dark-600 dark:hover:border-teal-400 dark:hover:bg-teal-950"
          >
            <Icon :name="link.icon" class="shrink-0 text-teal-700 dark:text-teal-300" aria-hidden="true" />
            {{ coreText(link.label) }}
            <Icon name="arrowRight" size="sm" class="ml-auto shrink-0" aria-hidden="true" />
          </RouterLink>
        </div>
      </nav>
    </div>
  </AppLayout>
</template>

<style scoped>
.runtime {
  color: #f1f8ff;
  background: radial-gradient(ellipse at 84% 70%, #103e54, transparent 55%), #081526;
}

.tide {
  position: absolute;
  inset: 0 0 0 auto;
  z-index: -1;
  width: 56%;
  height: 100%;
  pointer-events: none;
  mask-image: linear-gradient(to right, transparent, black 42%);
}

.shortcuts {
  container-type: inline-size;
}

.shortcut {
  flex: 1 1 9.5rem;
}

@container (max-width: 51rem) {
  .shortcut {
    flex-basis: 28%;
  }
}

@container (max-width: 35rem) {
  .shortcut {
    flex-basis: max(8.5rem, 42%);
  }
}

@media (min-width: 800px) {
  .panels {
    grid-template-columns: minmax(0, 1.65fr) minmax(17rem, 1fr);
  }
}

@media (max-width: 799px) {
  .tide {
    opacity: 0.32;
    width: 68%;
  }
}
</style>
