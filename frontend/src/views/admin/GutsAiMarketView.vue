<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import AppLayout from '@/components/layout/AppLayout.vue'
import { coreEnabled } from '@/features/gutsai/entry'
import MarketOverview from '@/features/gutsai-market/MarketOverview.vue'
import { displayPoint, marketProducts, type MarketProduct, type MarketReport } from '@/features/gutsai-market/market'
import { useMarketLabels } from '@/features/gutsai-market/messages'
import { getMarketSnapshot, type MarketSnapshot } from '@/features/gutsai-market/snapshot'
import { useAuthStore } from '@/stores/auth'

const auth = useAuthStore()
const adminId = computed(() => coreEnabled && auth.isAdmin ? auth.user?.id : undefined)
const { labels, language } = useMarketLabels()
const state = shallowRef<MarketSnapshot['state'] | 'loading' | 'failed'>('loading')
const reports = shallowRef<readonly MarketReport[]>([])
const day = shallowRef('')
const expanded = shallowRef<MarketProduct | null>(null)
const dates = computed(() => [...new Set(reports.value.map(r => r.from))].sort().reverse())
const summaries = computed(() => reports.value
  .filter(report => report.from === day.value)
  .map(report => ({
    report,
    product: marketProducts[report.product][language.value],
    latest: displayPoint(report.market[report.market.length - 1], true)
  }))
)

watch(adminId, async (id, _, onCleanup) => {
  state.value = 'loading'
  reports.value = []
  day.value = ''
  expanded.value = null
  if (id == null) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const snapshot = await getMarketSnapshot(controller.signal)
    if (controller.signal.aborted) return
    reports.value = snapshot.reports
    day.value = dates.value[0] ?? ''
    state.value = snapshot.state
  } catch {
    if (!controller.signal.aborted) state.value = 'failed'
  }
}, { immediate: true })
</script>

<template>
  <AppLayout>
    <div v-if="adminId != null" class="mx-auto max-w-6xl space-y-5">
      <header class="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 class="text-xl font-semibold tracking-tight">{{ labels.title }}</h1>
          <p v-if="state === 'ready'" class="mt-1 text-sm text-gray-600 dark:text-gray-300">{{ labels.subtitle }}</p>
        </div>
        <label v-if="state === 'ready'" class="flex items-center gap-2 text-sm">
          {{ labels.date }}
          <select v-model="day" class="input w-auto tabular-nums" @change="expanded = null">
            <option v-for="date in dates" :key="date">{{ date }}</option>
          </select>
        </label>
      </header>

      <p v-if="state !== 'ready'" class="card p-5 text-sm" :role="state === 'failed' || state === 'invalid' ? 'alert' : 'status'">
        {{ labels[state] }}
      </p>
      <div v-else class="card overflow-x-auto">
        <table class="w-full whitespace-nowrap text-right text-sm tabular-nums">
          <caption class="sr-only">{{ labels.title }} · {{ day }}</caption>
          <thead class="bg-gray-50 text-xs text-gray-600 dark:bg-dark-800 dark:text-gray-300">
            <tr>
              <th scope="col" class="p-4 text-left">{{ labels.product }}</th>
              <th scope="col" class="p-4">{{ labels.time }} (UTC+8)</th>
              <th scope="col" class="p-4">{{ labels.low }} (CNY)</th>
              <th scope="col" class="p-4">{{ labels.median }} (CNY)</th>
              <th scope="col" class="p-4">{{ labels.shops }}</th>
            </tr>
          </thead>
          <tbody v-for="{ report, product, latest } in summaries" :key="report.product" class="border-t border-gray-100 dark:border-dark-700">
            <tr>
              <th scope="row" class="p-4 text-left">
                <button
                  type="button"
                  class="text-primary-700 hover:underline dark:text-primary-300"
                  :aria-expanded="expanded === report.product"
                  @click="expanded = expanded === report.product ? null : report.product"
                >
                  <span aria-hidden="true">{{ expanded === report.product ? '▾' : '▸' }}</span>
                  {{ product }}
                </button>
              </th>
              <td class="p-4"><time :datetime="latest.at">{{ latest.time }}</time></td>
              <td class="p-4">{{ latest.low }}</td>
              <td class="p-4 font-semibold">{{ latest.median }}</td>
              <td class="p-4">{{ latest.shops }}</td>
            </tr>
            <tr v-if="expanded === report.product">
              <td colspan="5" class="p-2 text-left">
                <MarketOverview :scope="report" :report="report" />
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </AppLayout>
</template>
