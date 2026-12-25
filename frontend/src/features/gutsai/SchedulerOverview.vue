<script setup lang="ts">
import { computed, shallowRef } from 'vue'
import { useI18n } from 'vue-i18n'
import type { GutsAiCoreStatus } from '@/api/admin/gutsaiCore'
import { coreMessages } from './messages'

const props = defineProps<{ scheduler: GutsAiCoreStatus['scheduler'] }>()
const { t: coreText, locale } = useI18n({ useScope: 'local', messages: coreMessages, fallbackRoot: false })
const hideEmpty = shallowRef(false)

function count(value: number) {
  return Number.isSafeInteger(value) && value >= 0 ? value : null
}

const enabled = computed(() => props.scheduler?.enabled)
const evaluated = computed(() => count(props.scheduler?.evaluated))
const changed = computed(() => count(props.scheduler?.changed))
const note = computed(() => {
  if (evaluated.value === null || changed.value === null) return 'missing'
  if (changed.value > evaluated.value) return 'inconsistent'
  if (evaluated.value === 0) return 'empty'
  return null
})

const rate = computed(() => {
  if (note.value !== null) return null
  return props.scheduler.changed / props.scheduler.evaluated
})

const metrics = computed(() => {
  const options = { style: 'percent', maximumFractionDigits: 2 } as const
  const items = [
    { key: 'evaluated', value: evaluated.value?.toLocaleString(locale.value) },
    { key: 'changed', value: changed.value?.toLocaleString(locale.value) },
    { key: 'ratio', value: rate.value?.toLocaleString(locale.value, options) }
  ] as const
  return items.filter(item => !hideEmpty.value || item.value !== undefined)
})
</script>

<template>
  <section class="card min-w-0 p-5 sm:p-6" aria-labelledby="core-scheduling">
    <div class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex flex-wrap items-center gap-3">
        <h2 id="core-scheduling" class="text-lg font-semibold">{{ coreText('scheduler') }}</h2>
        <span class="flex items-center gap-1.5 text-sm text-gray-600 dark:text-dark-300">
          <span
            class="h-2 w-2 rounded-full"
            :class="enabled === true ? 'bg-teal-500 dark:bg-teal-300' : 'bg-gray-400'"
            aria-hidden="true"
          ></span>
          {{ typeof enabled === 'boolean' ? coreText(enabled ? 'enabled' : 'disabled') : coreText('unavailable') }}
        </span>
      </div>
      <label class="flex min-h-9 cursor-pointer items-center gap-2 text-sm text-gray-600 dark:text-dark-300">
        <input v-model="hideEmpty" type="checkbox" role="switch" class="peer sr-only" />
        <span
          class="track rounded-full bg-gray-300 peer-checked:bg-teal-600 peer-focus-visible:ring-2 peer-focus-visible:ring-teal-500 peer-focus-visible:ring-offset-2 dark:bg-dark-600"
          aria-hidden="true"
        ></span>
        {{ coreText('hideEmpty') }}
      </label>
    </div>
    <p class="mt-1 text-sm text-gray-500 dark:text-dark-400">{{ coreText('process') }}</p>
    <dl v-if="metrics.length" class="metrics mt-6">
      <div v-for="item in metrics" :key="item.key" class="min-w-0">
        <dt class="text-sm text-gray-600 dark:text-dark-300" :title="item.key === 'ratio' ? coreText('ratioHint') : undefined">
          {{ coreText(item.key) }}
        </dt>
        <dd class="mt-1 break-all text-2xl font-semibold tabular-nums tracking-tight sm:text-3xl">
          <template v-if="item.value !== undefined">{{ item.value }}</template>
          <template v-else><span aria-hidden="true">—</span><span class="sr-only">{{ coreText('unavailable') }}</span></template>
        </dd>
      </div>
    </dl>
    <div class="mt-6" aria-live="polite">
      <template v-if="rate !== null">
        <div class="h-1.5 overflow-hidden rounded-full bg-gray-100 dark:bg-dark-700" aria-hidden="true">
          <div class="h-full rounded-full bg-gradient-to-r from-teal-500 to-sky-500" :style="{ width: rate * 100 + '%' }"></div>
        </div>
        <p class="mt-3 text-sm text-gray-500 dark:text-dark-400">{{ coreText('ratioHint') }}</p>
      </template>
      <p v-else-if="note" class="text-sm text-gray-600 dark:text-dark-300">
        {{ coreText(metrics.length ? note : 'noMetrics') }}
      </p>
    </div>
  </section>
</template>

<style scoped>
.metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 7.25rem), 1fr));
  gap: 1rem 0.75rem;
}

.track {
  width: 2rem;
  padding: 3px;
}

.track::after {
  content: '';
  display: block;
  width: 14px;
  height: 14px;
  border-radius: 50%;
  background: white;
}

input:checked + .track::after {
  transform: translateX(12px);
}
</style>
