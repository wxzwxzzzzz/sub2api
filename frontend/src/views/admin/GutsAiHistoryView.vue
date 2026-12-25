<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { getHistory, InvalidArchive, kinds, pageSizes, sources, type HistoryPage, type HistoryQuery } from '@/api/admin/gutsaiHistory'
import Icon from '@/components/icons/Icon.vue'
import AppLayout from '@/components/layout/AppLayout.vue'
import { coreEnabled, corePath } from '@/features/gutsai/entry'
import HistoryTable from '@/features/gutsai-history/HistoryTable.vue'
import { useHistoryLabels } from '@/features/gutsai-history/messages'
import { useAuthStore } from '@/stores/auth'

const labels = useHistoryLabels()
const auth = useAuthStore()
const adminId = computed(() => coreEnabled && auth.isAdmin ? auth.user?.id : undefined)
const source = shallowRef<HistoryQuery['source']>('all')
const kind = shallowRef<HistoryQuery['kind']>('all')
const pageSize = shallowRef<HistoryQuery['page_size']>(20)
const page = shallowRef(1)
const reload = shallowRef(0)
const result = shallowRef<HistoryPage | null>(null)
const errorState = shallowRef<'invalid' | 'failed' | null>(null)
const filtered = computed(() => source.value !== 'all' || kind.value !== 'all')
const pages = computed(() => Math.ceil((result.value?.total ?? 0) / pageSize.value))
const state = computed(() => errorState.value ?? result.value?.state ?? 'loading')

function clearFilters() {
  kind.value = 'all'
  source.value = 'all'
}

watch([adminId, source, kind, pageSize], () => { page.value = 1 })

watch([adminId, source, kind, pageSize, page, reload], async ([id, selectedSource, selectedKind, size, current], _, onCleanup) => {
  result.value = null
  errorState.value = null
  if (id == null) return

  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const data = await getHistory({
      page: current, page_size: size, source: selectedSource, kind: selectedKind
    }, controller.signal)
    if (!controller.signal.aborted) result.value = data
  } catch (error) {
    if (!controller.signal.aborted) errorState.value = error instanceof InvalidArchive ? 'invalid' : 'failed'
  }
}, { immediate: true })
</script>

<template>
  <AppLayout>
    <div v-if="adminId != null" class="mx-auto min-w-0 max-w-7xl space-y-5">
      <RouterLink :to="corePath" class="inline-flex items-center gap-2 text-sm font-medium text-teal-700 hover:underline dark:text-teal-300">
        <Icon name="arrowLeft" size="sm" aria-hidden="true" />
        {{ labels.overview }}
      </RouterLink>
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-3">
          <h1 class="text-xl font-semibold tracking-tight">{{ labels.title }}</h1>
          <span class="inline-flex items-center gap-1.5 text-sm text-gray-600 dark:text-dark-300">
            <Icon name="lock" size="sm" aria-hidden="true" />{{ labels.scope }}
          </span>
        </div>
        <button type="button" class="btn btn-secondary btn-sm" :disabled="state === 'loading'" @click="reload++">
          <Icon name="refresh" size="sm" :class="{ 'motion-safe:animate-spin': state === 'loading' }" aria-hidden="true" />
          {{ state === 'failed' ? labels.retry : labels.refresh }}
        </button>
      </div>
      <p class="text-sm leading-6 text-gray-600 dark:text-dark-300">{{ labels.description }}</p>
      <section class="card overflow-hidden" :aria-label="labels.title" :aria-busy="state === 'loading'">
        <div class="flex flex-wrap items-center justify-between gap-3 p-4">
          <div role="group" :aria-label="labels.kind" class="flex rounded-lg bg-gray-100 p-1 dark:bg-dark-900">
            <button
              v-for="option in kinds"
              :key="option"
              type="button"
              class="min-h-9 rounded-md px-3 text-sm font-medium focus-visible:ring-2 focus-visible:ring-teal-500"
              :class="kind === option
                ? 'bg-white text-teal-800 shadow-sm dark:bg-dark-700 dark:text-teal-200'
                : 'text-gray-600 dark:text-dark-300'"
              :aria-pressed="kind === option"
              @click="kind = option"
            >
              {{ labels.kinds[option] }}
            </button>
          </div>
          <div class="flex flex-wrap items-center gap-3 text-sm">
            <label class="flex items-center gap-2">
              <span class="sr-only">{{ labels.source }}</span>
              <select v-model="source" class="input w-auto" :aria-label="labels.source">
                <option v-for="option in sources" :key="option" :value="option">{{ labels.sources[option] }}</option>
              </select>
            </label>
            <label class="flex items-center gap-2">
              <span>{{ labels.size }}</span>
              <select v-model="pageSize" class="input w-auto" :aria-label="labels.size">
                <option v-for="size in pageSizes" :key="size" :value="size">{{ size }}</option>
              </select>
            </label>
          </div>
        </div>

        <div v-if="result && result.state === 'ready'">
          <template v-if="result.items.length">
            <HistoryTable :items="result.items" />
            <nav :aria-label="labels.pagination" class="flex flex-wrap items-center justify-between gap-3 border-t border-gray-100 p-4 text-sm dark:border-dark-700">
              <span class="text-gray-600 dark:text-dark-300" aria-live="polite">{{ result.total }} {{ labels.records }}</span>
              <div class="flex items-center gap-3">
                <button type="button" class="btn btn-secondary btn-sm" :disabled="page <= 1" :aria-label="labels.previous" @click="page--">
                  <Icon name="chevronLeft" size="sm" aria-hidden="true" />
                  <span class="hidden sm:inline">{{ labels.previous }}</span>
                </button>
                <span class="tabular-nums" aria-current="page">{{ page }} / {{ pages }}</span>
                <button type="button" class="btn btn-secondary btn-sm" :disabled="page >= pages" :aria-label="labels.next" @click="page++">
                  <span class="hidden sm:inline">{{ labels.next }}</span>
                  <Icon name="chevronRight" size="sm" aria-hidden="true" />
                </button>
              </div>
            </nav>
          </template>
          <div v-else class="border-t border-gray-100 px-4 py-12 text-center text-sm dark:border-dark-700">
            <p role="status">{{ page > 1 ? labels.emptyPage : filtered ? labels.filteredEmpty : labels.empty }}</p>
            <button v-if="page > 1" type="button" class="btn btn-secondary btn-sm mt-4" @click="page = 1">
              {{ labels.firstPage }}
            </button>
            <button v-else-if="filtered" type="button" class="btn btn-secondary btn-sm mt-4" @click="clearFilters">
              {{ labels.clear }}
            </button>
          </div>
        </div>
        <p
          v-else-if="state !== 'ready'"
          :role="state === 'failed' || state === 'invalid' ? 'alert' : 'status'"
          class="border-t border-gray-100 px-4 py-12 text-center text-sm dark:border-dark-700"
        >
          {{ labels[state] }}
        </p>
      </section>
    </div>
  </AppLayout>
</template>
