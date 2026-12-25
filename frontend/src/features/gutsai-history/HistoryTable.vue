<script setup lang="ts">
import type { HistoryItem } from '@/api/admin/gutsaiHistory'
import { useHistoryLabels } from './messages'

defineProps<{ items: HistoryItem[] }>()
const labels = useHistoryLabels()
</script>

<template>
  <div class="history-table">
    <table class="w-full table-fixed text-left text-sm tabular-nums" :aria-label="labels.title">
      <thead class="bg-gray-50 text-xs text-gray-600 dark:bg-dark-900 dark:text-dark-300">
        <tr>
          <th scope="col">{{ labels.time }} (UTC)</th>
          <th scope="col">{{ labels.kind }} / {{ labels.source }}</th>
          <th scope="col">{{ labels.model }}</th>
          <th scope="col">{{ labels.input }} / {{ labels.output }}<br />Tokens</th>
          <th scope="col">{{ labels.read }} / {{ labels.write }}<br />Tokens</th>
          <th scope="col" class="amount">{{ labels.amount }}</th>
          <th scope="col">{{ labels.status }}</th>
        </tr>
      </thead>
      <tbody>
        <!-- One row per archive event. Distinct events can have identical public fields. -->
        <tr
          v-for="(item, index) in items"
          :key="index"
          class="border-t border-gray-100 dark:border-dark-700"
          :class="{ payment: item.kind === 'payment' }"
        >
          <td class="when">
            <time :datetime="item.at" :title="item.at">
              {{ item.at.slice(0, 10) }}
              <span class="secondary">{{ item.at.slice(11).replace(/(Z|\+00:00)$/, '') }}<span class="compact"> UTC</span></span>
            </time>
          </td>
          <td class="origin">
            <span class="font-medium">{{ labels.kinds[item.kind] }}</span>
            <div class="mt-1 flex flex-wrap gap-1">
              <span
                v-for="source in item.sources"
                :key="source"
                class="rounded px-1.5 py-0.5 text-xs font-medium"
                :class="source === 'legacy'
                  ? 'bg-sky-50 text-sky-800 dark:bg-sky-950 dark:text-sky-200'
                  : 'bg-teal-50 text-teal-800 dark:bg-teal-950 dark:text-teal-200'"
              >{{ labels.sources[source] }}</span>
            </div>
          </td>
          <td class="model" :class="{ 'empty-model': !item.model }">
            <span class="compact">{{ labels.model }}</span>
            <span>{{ item.model || '—' }}</span>
          </td>
          <td class="tokens">
            <div><span class="compact">{{ labels.input }} · Tokens</span>{{ item.input || '—' }}</div>
            <div class="secondary"><span class="compact">{{ labels.output }} · Tokens</span>{{ item.output || '—' }}</div>
          </td>
          <td class="cache">
            <div><span class="compact">{{ labels.read }} · Tokens</span>{{ item.cache_read || '—' }}</div>
            <div class="secondary"><span class="compact">{{ labels.write }} · Tokens</span>{{ item.cache_write || '—' }}</div>
          </td>
          <td class="amount font-medium">
            <span class="compact">{{ labels.amount }}</span>
            <span v-if="item.amount">{{ item.amount }} {{ item.currency }}</span>
            <span v-else>—</span>
          </td>
          <td class="status">
            <span class="compact">{{ labels.status }}</span>
            <span>{{ item.status ? labels.statuses[item.status] : '—' }}</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.history-table {
  container-type: inline-size;
  overflow-wrap: anywhere;
}
.history-table :is(th, td) {
  padding: 0.9rem 0.8rem;
}
.history-table th {
  font-weight: 500;
}
.history-table th:nth-child(3),
.history-table th:nth-child(6) {
  width: 18%;
}
.when .secondary {
  font-size: 0.8rem;
}
.amount {
  text-align: right;
}
.secondary {
  display: block;
  margin-top: 0.25rem;
  @apply text-gray-600 dark:text-dark-300;
}
.compact {
  display: none;
}
@container (max-width: 54rem) {
  .history-table table,
  .history-table tbody {
    display: block;
  }
  .history-table thead {
    @apply sr-only;
  }
  .history-table tr {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 0.8rem 1rem;
    padding: 1rem;
  }
  .history-table td { padding: 0; min-width: 0; }
  .payment :is(.tokens, .cache, .empty-model) { display: none; }
  .when { text-align: right; }
  .origin { order: -1; }
  .model { grid-column: 1 / -1; }
  .amount { text-align: left; }
  .compact {
    display: block;
    margin-bottom: 0.15rem;
    @apply text-xs font-normal text-gray-500 dark:text-dark-400;
  }
  .when .compact { display: inline; }
  .tokens .secondary, .cache .secondary { margin-top: 0.6rem; color: inherit; }
}
@container (max-width: 25rem) {
  .tokens, .cache, .amount, .status { grid-column: 1 / -1; }
  .tokens > div, .cache > div, .model, .status {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 0.5rem;
  }
  .compact { flex-shrink: 0; }
}
</style>
