<script setup lang="ts">
import { computed } from 'vue'
import { useMarketLabels } from './messages'
import { displayMarket, type MarketReport, type MarketScope } from './market'

// Only the projected fields belong in the DOM, including on the root element.
defineOptions({ inheritAttrs: false })
const { scope, report } = defineProps<{ scope: MarketScope; report: MarketReport | null }>()
const view = computed(() => displayMarket(scope, report))
const { labels, language } = useMarketLabels()
</script>

<template>
  <section class="card min-w-0 p-4 text-sm text-gray-800 dark:text-gray-100" :aria-label="labels.heading">
    <template v-if="view">
      <header class="mb-3 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h3 class="font-semibold">{{ view.product[language] }}</h3>
        <p class="text-xs tabular-nums text-gray-500 dark:text-gray-400">
          {{ scope.from }}<span v-if="scope.to !== scope.from"> – {{ scope.to }}</span> · UTC+8 · CNY
        </p>
      </header>
      <div v-if="view.rows.length" class="max-h-64 overflow-auto">
        <table class="w-full whitespace-nowrap text-right tabular-nums">
          <caption class="sr-only">{{ labels.heading }}</caption>
          <thead class="sticky top-0 bg-gray-50 text-xs text-gray-600 dark:bg-dark-800 dark:text-gray-300">
            <tr>
              <th scope="col" class="p-2 text-left">{{ labels.time }}</th>
              <th v-if="view.hasHistory" scope="col" class="p-2">{{ labels.quote }}</th>
              <th scope="col" class="p-2">{{ labels.low }}</th>
              <th scope="col" class="p-2">{{ labels.median }}</th>
              <th scope="col" class="p-2">{{ labels.shops }}</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-gray-100 dark:divide-dark-700">
            <tr v-for="row in view.rows" :key="row.at" class="first:bg-primary-50 first:font-semibold dark:first:bg-primary-900/20">
              <th scope="row" class="p-2 text-left font-normal"><time :datetime="row.at">{{ row.time }}</time></th>
              <td v-if="view.hasHistory" class="p-2 text-primary-700 dark:text-primary-300">
                {{ row.unavailable ? labels.unavailable : row.quote }}
              </td>
              <td class="p-2">{{ row.low }}</td>
              <td class="p-2">{{ row.median }}</td>
              <td class="p-2">{{ row.shops }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-else role="status" class="text-gray-500 dark:text-gray-400">{{ labels.noSamples }}</p>
    </template>
    <p v-else role="status">{{ labels.invalidScope }}</p>
  </section>
</template>
