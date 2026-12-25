<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import QuotaForecastCard from '@/features/gutsai-forecast/QuotaForecastCard.vue'
import type { ForecastMeter, WeeklyCard } from '@/features/gutsai-forecast/card'
import { useAuthStore } from '@/stores/auth'
import type { Account } from '@/types'

const { extra, planType, subscriptionExpiresAt } = defineProps<{
  extra?: Account['extra']
  planType?: unknown
  subscriptionExpiresAt?: unknown
}>()

// The modal mounts one instance per primary OpenAI OAuth account. Never
// re-expose an open dialog's data after an administrator or session change.
const auth = useAuthStore()
const visible = shallowRef(auth.isAuthenticated && auth.isAdmin && !!auth.user?.id)
watch([() => auth.isAuthenticated, () => auth.isAdmin, () => auth.user?.id], () => {
  visible.value = false
}, { flush: 'sync' })

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

// Only accept zoned upstream times, including RFC3339Nano and explicit offsets.
function timestamp(value: unknown): number {
  if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return NaN
  const local = Date.parse(value.slice(0, 19) + 'Z')
  if (!Number.isFinite(local) || new Date(local).toISOString().slice(0, 19) !== value.slice(0, 19)) return NaN
  return Date.parse(value)
}

const meter = computed<ForecastMeter>(() => {
  const expiry = timestamp(subscriptionExpiresAt)
  return {
    platform: 'openai', type: 'oauth', is_shadow: false,
    plan_type: typeof planType === 'string' ? planType : null,
    subscription_expires_at: Number.isFinite(expiry) ? new Date(expiry).toISOString() : null
  }
})

const snapshot = computed<WeeklyCard | null>(() => {
  if (!visible.value || !extra) return null
  // Prefer the atomic weekly evidence. An invalidated or malformed reading
  // must never fall back to older, independently merged account fields.
  const evidence = extra.codex_7d_permanent_disable_evidence
  if (evidence !== undefined && !record(evidence)) return null
  const versions = extra.codex_usage_field_versions
  if (versions !== undefined && !record(versions)) return null
  const minutes = evidence ? evidence.window_minutes : extra.codex_7d_window_minutes
  const used = evidence ? evidence.used_percent : extra.codex_7d_used_percent
  const absolute = evidence ? evidence.reset_at : extra.codex_7d_reset_at
  const seconds = evidence ? evidence.reset_after_seconds : extra.codex_7d_reset_after_seconds
  if (minutes !== 10080 || typeof used !== 'number' || !Number.isFinite(used) || used < 0 || used > 100) return null

  let observed = timestamp(evidence ? evidence.observed_at : extra.codex_usage_updated_at)
  if (versions) {
    // Field versions are decimal Unix nanoseconds. Avoid precision loss and
    // don't let a newer 5-hour packet refresh an old weekly observation.
    const stamp = versions[evidence ? 'codex_7d_permanent_disable_evidence' : 'codex_7d_used_percent']
    if (typeof stamp !== 'string' || !/^[1-9]\d{15,18}$/.test(stamp)) return null
    const ms = Number(stamp.slice(0, -6))
    if (evidence) {
      if (observed !== ms || typeof evidence.observed_at !== 'string') return null
      const fraction = evidence.observed_at.match(/\.(\d+)/)?.[1] ?? ''
      if (stamp.slice(-6) !== fraction.padEnd(9, '0').slice(3)) return null
    } else {
      if (versions.codex_7d_window_minutes !== stamp ||
          (absolute !== undefined && versions.codex_7d_reset_at !== stamp) ||
          (seconds !== undefined && versions.codex_7d_reset_after_seconds !== stamp)) return null
      observed = ms
    }
  } else if (!evidence && (absolute === undefined || seconds === undefined)) {
    // The legacy shared update time alone is not a weekly observation.
    return null
  }
  if (!Number.isFinite(observed)) return null
  const invalid = extra.codex_7d_permanent_disable_invalid_at
  if (invalid !== undefined && !(timestamp(invalid) < observed)) return null

  let reset = timestamp(absolute)
  if (seconds !== undefined) {
    if (typeof seconds !== 'number' || !Number.isInteger(seconds) || seconds <= 0 || seconds > 604800) return null
    const relative = observed + seconds * 1000
    if (absolute === undefined) reset = relative
    else if (Math.abs(reset - relative) > 2000) return null
  }
  if (!Number.isFinite(reset) || reset <= observed) return null
  return {
    actual: { observed_at: new Date(observed).toISOString(), week_used_pct: used, reset_at: new Date(reset).toISOString() },
    daily_used_pct: null, forecast: null, samples: 1
  }
})

// A single snapshot cannot establish a rate. Wake only to expire its display,
// never to collect a new sample or turn the local clock into an observation.
const now = shallowRef(Date.now())
watch(snapshot, (card, _, onCleanup) => {
  now.value = Date.now()
  if (!card?.actual) return
  const observed = Date.parse(card.actual.observed_at)
  const expiry = Math.min(Date.parse(card.actual.reset_at), observed + 2 * 3_600_000)
  if (expiry <= now.value || observed > now.value) return
  const timer = setTimeout(() => { now.value = Date.now() }, expiry - now.value)
  onCleanup(() => clearTimeout(timer))
}, { immediate: true })
</script>

<template>
  <QuotaForecastCard
    v-if="visible"
    class="rounded-xl border border-gray-200 p-3 dark:border-dark-600"
    :meter="meter"
    :card="snapshot"
    :now="now"
  />
</template>
