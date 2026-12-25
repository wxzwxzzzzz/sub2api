<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Icon from '@/components/icons/Icon.vue'
import { coreEnabled } from '@/features/gutsai/entry'
import { useAuthStore } from '@/stores/auth'
import { rehearsalMessages } from './messages'
import { counters, getSnapshot, type Snapshot } from './snapshot'

const { t: label, locale } = useI18n({ useScope: 'local', messages: rehearsalMessages, fallbackRoot: false })
const auth = useAuthStore()
const adminId = computed(() => coreEnabled && auth.isAdmin ? auth.user?.id : undefined)
const snapshot = shallowRef<Snapshot | null>(null)
const report = computed(() => snapshot.value?.report)
const loading = computed(() => snapshot.value === null)
const details = computed(() => {
  const data = report.value
  if (!data) return null
  return {
    current: data.current_version, candidate: data.candidate_version,
    confirmed: data.last_confirmed_version, id: data.request_id
  }
})
const tone = computed(() => {
  switch (report.value?.state) {
    case 'succeeded': return 'text-teal-700 dark:text-teal-300'
    case 'blocked':
    case 'failed': return 'text-red-700 dark:text-red-300'
    case 'paused':
    case 'rolling_back':
    case 'rolled_back': return 'text-amber-800 dark:text-amber-300'
    default: return 'text-sky-700 dark:text-sky-300'
  }
})

let request: AbortController | undefined
async function refresh() {
  if (adminId.value == null || request || snapshot.value?.state === 'denied') return
  const controller = new AbortController()
  request = controller
  snapshot.value = null
  const result = await getSnapshot(controller.signal)
  if (controller.signal.aborted) return
  snapshot.value = result
  request = undefined
}

watch(adminId, (id, _, onCleanup) => {
  onCleanup(() => {
    request?.abort()
    request = undefined
  })
  snapshot.value = null
  if (id != null) void refresh()
}, { immediate: true })
</script>

<template>
  <section
    v-if="adminId != null"
    class="rehearsal card min-w-0 p-5 sm:p-6"
    :aria-label="label('title')"
    :aria-busy="loading"
  >
    <div class="flex flex-wrap items-center justify-between gap-3">
      <h2 class="flex items-center gap-2 text-lg font-semibold">
        <Icon name="beaker" class="text-teal-700 dark:text-teal-300" aria-hidden="true" />
        {{ label('title') }}
      </h2>
      <button
        type="button"
        class="btn btn-secondary btn-sm min-h-10 max-sm:min-h-11"
        :aria-label="label('refresh')"
        :title="label('refresh')"
        :disabled="loading || snapshot?.state === 'denied'"
        @click="refresh"
      >
        <Icon name="refresh" size="sm" :class="{ 'motion-safe:animate-spin': loading }" aria-hidden="true" />
        <span class="refresh-caption">{{ label('refresh') }}</span>
      </button>
    </div>
    <p class="mt-1 flex items-start gap-1.5 text-sm leading-5 text-gray-600 dark:text-dark-300">
      <Icon name="lock" size="sm" class="mt-0.5 shrink-0" aria-hidden="true" />
      {{ label('scope') }}
    </p>

    <p v-if="!report" role="status" class="mt-4 border-t border-gray-100 pt-4 text-sm leading-6 dark:border-dark-700">
      {{ label(snapshot?.state ?? 'loading') }}
    </p>
    <template v-else>
      <div class="mt-5 flex flex-wrap items-center justify-between gap-2" role="status">
        <div class="min-w-0 border-l-4 border-current pl-3" :class="tone">
          <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            <strong class="font-semibold">{{ label(`phase.${report.state}`) }}</strong>
            <span class="text-sm text-gray-600 dark:text-dark-300">{{ label(`scenario.${report.scenario}`) }}</span>
          </div>
          <p v-if="report.reason" class="mt-1 text-sm">{{ label(`reason.${report.reason}`) }}</p>
          <dl v-if="report.pending" class="mt-1 flex flex-wrap gap-x-2 text-sm">
            <dt class="font-medium">{{ label('pending') }}</dt>
            <dd>{{ label(`action.${report.pending}`) }}</dd>
          </dl>
        </div>
        <p class="text-xs leading-5 text-gray-600 dark:text-dark-300">
          {{ label('captured') }}
          <time class="tabular-nums" :datetime="report.updated_at">{{ report.updated_at.slice(0, 19).replace('T', ' ') }} UTC</time>
        </p>
      </div>

      <dl class="versions mt-5 grid gap-4 text-sm">
        <div v-for="(value, key) in details" :key="key" class="min-w-0">
          <dt class="text-gray-600 dark:text-dark-300">{{ label(key) }}</dt>
          <dd class="mt-1 font-medium">{{ value || label('unverified') }}</dd>
        </div>
      </dl>

      <div class="mt-5 border-t border-gray-100 pt-4 text-sm dark:border-dark-700">
        <h3 class="font-medium">{{ label('remaining') }}</h3>
        <template v-if="report.remaining.known">
          <dl class="counts mt-3 grid gap-x-4 gap-y-3">
            <div v-for="key in counters" :key="key" class="min-w-0">
              <dt class="text-gray-600 dark:text-dark-300">{{ label(`activity.${key}`) }}</dt>
              <dd class="mt-0.5 text-lg font-semibold tabular-nums">{{ report.remaining[key].toLocaleString(locale) }}</dd>
            </div>
          </dl>
          <p class="mt-2 text-xs text-gray-600 dark:text-dark-300">{{ label('overlap') }}</p>
        </template>
        <p v-else class="mt-2 text-amber-800 dark:text-amber-300">{{ label('unverified') }}</p>
      </div>
    </template>
  </section>
</template>

<style scoped>
.rehearsal {
  container-type: inline-size;
  overflow-wrap: anywhere;
}

.versions {
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.counts {
  grid-template-columns: repeat(6, minmax(0, 1fr));
}

@container (max-width: 44rem) {
  .versions { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .counts { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}

@container (max-width: 22rem) {
  .refresh-caption { display: none; }
}

@container (max-width: 18rem) {
  .versions { grid-template-columns: minmax(0, 1fr); }
  .counts { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
