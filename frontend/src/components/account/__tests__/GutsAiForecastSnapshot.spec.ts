import { enableAutoUnmount, mount } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Account } from '@/types'

const auth = reactive({ isAuthenticated: true, isAdmin: true, user: { id: 1 } })
// Leave the original statistics panel loading: its cost history is not quota evidence.
const getStats = vi.fn(() => new Promise(() => {}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/api/admin', () => ({ adminAPI: { accounts: { getStats } } }))
vi.mock('@/components/common/BaseDialog.vue', () => ({ default: { template: '<div><slot /></div>' } }))
vi.mock('@/components/common/LoadingSpinner.vue', () => ({ default: { template: '<div />' } }))
vi.mock('@/components/icons/Icon.vue', () => ({ default: { template: '<span />' } }))
vi.mock('@/components/charts/ModelDistributionChart.vue', () => ({ default: {} }))
vi.mock('@/components/charts/EndpointDistributionChart.vue', () => ({ default: {} }))
vi.mock('vue-chartjs', () => ({ Line: {} }))

const observed = '2025-02-10T08:00:00.123456789Z'
const version = String(Date.parse(observed)) + '456789'
const extra = {
  codex_7d_used_percent: 43, codex_7d_window_minutes: 10080,
  codex_usage_updated_at: observed, codex_7d_reset_at: '2025-02-10T09:00:00Z',
  codex_7d_reset_after_seconds: 3600
}
const account: Account = {
  id: 10, name: 'Synthetic', platform: 'openai', type: 'oauth', status: 'active',
  credentials: { plan_type: 'pro_lite' }, extra, created_at: observed, updated_at: observed,
  stream_only: false, proxy_id: null, concurrency: 1, priority: 1, schedulable: true,
  error_message: null, last_used_at: null, expires_at: null, auto_pause_on_expired: false,
  rate_limited_at: null, rate_limit_reset_at: null, overload_until: null,
  temp_unschedulable_until: null, temp_unschedulable_reason: null,
  session_window_start: null, session_window_end: null, session_window_status: null
}
const selector = 'section[aria-label="周额度"]'

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.resetModules()
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2025-02-10T08:30:00Z'))
  vi.stubGlobal('fetch', vi.fn())
  Object.assign(auth, { isAuthenticated: true, isAdmin: true, user: { id: 1 } })
  getStats.mockClear()
})
afterEach(() => {
  vi.unstubAllEnvs()
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

async function open(flag?: string, current: Account = account) {
  vi.stubEnv('VITE_GUTSAI_CORE', flag)
  const { default: Modal } = await import('@/components/admin/account/AccountStatsModal.vue')
  const { createI18n } = await import('vue-i18n')
  return mount(Modal, {
    props: { show: true, account: current },
    global: { plugins: [createI18n({ legacy: false, locale: 'zh', missingWarn: false, fallbackWarn: false })] }
  })
}

describe('account statistics weekly snapshot', () => {
  it.each([undefined, 'false', '1', 'TRUE'])('requires the exact opt-in, not %s', async flag => {
    expect((await open(flag)).find(selector).exists()).toBe(false)
  })

  it('excludes non-admins, unauthenticated sessions, other platforms, keys and shadows', async () => {
    auth.isAdmin = false
    const wrapper = await open('true')
    expect(wrapper.find(selector).exists()).toBe(false)
    Object.assign(auth, { isAdmin: true, isAuthenticated: false })
    await wrapper.setProps({ account: { ...account, id: 11 } })
    expect(wrapper.find(selector).exists()).toBe(false)
    auth.isAuthenticated = true
    for (const patch of [{ platform: 'gemini' }, { type: 'apikey' }, { parent_account_id: 1 }, { id: 0 }] as Partial<Account>[]) {
      await wrapper.setProps({ account: { ...account, ...patch } })
      expect(wrapper.find(selector).exists()).toBe(false)
    }
  })

  it('reports the existing snapshot, no history or additional reads, and expires at reset', async () => {
    const wrapper = await open('true')
    expect(wrapper.get(selector).text()).toContain('Pro 100')
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*43%/)
    expect(wrapper.get(selector).text()).toContain('今日观测消耗未知')
    expect(wrapper.get(selector).text()).toContain('预计耗尽未知')
    expect(wrapper.get(selector).text()).toContain('预测消耗（7 天 / 30 天）未知')
    await vi.advanceTimersByTimeAsync(30 * 60_000)
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    expect(wrapper.find('time').exists()).toBe(false)
    expect(getStats).toHaveBeenCalledTimes(1)
    expect(fetch).not.toHaveBeenCalled()
  })

  it('uses the atomic observation, even with a newer 5h update, and rejects an invalidation', async () => {
    const evidence = {
      window_minutes: 10080, used_percent: 0, observed_at: '2025-02-10T16:00:00.123456789+08:00',
      reset_after_seconds: 86400
    }
    const fields = {
      ...extra, codex_usage_updated_at: '2025-02-10T08:29:00Z',
      codex_7d_permanent_disable_evidence: evidence,
      codex_usage_field_versions: { codex_7d_permanent_disable_evidence: version }
    }
    const wrapper = await open('true', { ...account, extra: fields })
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*0%/)
    expect(wrapper.get('time').attributes('datetime')).toBe('2025-02-11T08:00:00.123Z')
    const otherVersion = { codex_7d_permanent_disable_evidence: version.slice(0, -1) + '0' }
    await wrapper.setProps({ account: { ...account, extra: { ...fields, codex_usage_field_versions: otherVersion } } })
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    await wrapper.setProps({ account: { ...account, extra: { ...fields, codex_7d_permanent_disable_invalid_at: observed } } })
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    await wrapper.setProps({ account: { ...account, extra: fields } })
    await vi.advanceTimersByTimeAsync(90 * 60_000 + 123)
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
  })

  it('can show verified exhaustion without a local expiry prediction or a stored sample', async () => {
    const evidence = { window_minutes: 10080, used_percent: 100, observed_at: observed, reset_at: extra.codex_7d_reset_at }
    const wrapper = await open('true', { ...account, extra: { codex_7d_permanent_disable_evidence: evidence } })
    expect(wrapper.get(selector).text()).toContain('已耗尽')
    expect(wrapper.get(selector).text()).toContain('预测消耗（7 天 / 30 天）未知')
    await wrapper.setProps({ show: false })
    expect(wrapper.find(selector).exists()).toBe(false)
    await wrapper.setProps({ show: true, account: { ...account, extra: undefined } })
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    expect(wrapper.text()).not.toContain('已耗尽')
  })

  it('requires matching field versions and never refreshes a weekly value with a shared clock', async () => {
    const versions = { codex_7d_used_percent: version, codex_7d_reset_at: version, codex_7d_window_minutes: version }
    const current = {
      ...extra, codex_7d_reset_after_seconds: undefined, codex_usage_updated_at: '2025-02-10T08:29:00Z',
      codex_usage_field_versions: versions
    }
    const wrapper = await open('true', { ...account, extra: current })
    expect(wrapper.get(selector).text()).toContain('43%')
    for (const patch of [
      { codex_usage_field_versions: { ...versions, codex_7d_reset_at: version.slice(0, -1) + '0' } },
      { codex_usage_field_versions: undefined },
      { codex_usage_field_versions: null },
      { codex_7d_permanent_disable_evidence: {} },
      { codex_7d_permanent_disable_evidence: null }
    ]) {
      await wrapper.setProps({ account: { ...account, extra: { ...current, ...patch } } })
      expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    }
  })

  it('does not synthesize readings for missing times, malformed or incompatible windows', async () => {
    const wrapper = await open('true')
    for (const patch of [
      { codex_usage_updated_at: undefined }, { codex_usage_updated_at: '2025-02-10T08:00:00' },
      { codex_usage_updated_at: '2025-02-10T08:28:00Z' }, { codex_7d_used_percent: NaN },
      { codex_7d_used_percent: 101 }, { codex_7d_window_minutes: 300 },
      { codex_7d_reset_after_seconds: -1 }, { codex_7d_reset_at: 'not-a-date' }
    ]) {
      await wrapper.setProps({ account: { ...account, extra: { ...extra, ...patch } } })
      expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    }
  })

  it('retains no values across accounts, dialog openings or viewer changes', async () => {
    const wrapper = await open('true')
    expect(wrapper.get(selector).text()).toContain('43%')
    await wrapper.setProps({ account: { ...account, id: 42, extra: undefined } })
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    await wrapper.setProps({ account })
    auth.user.id = 2
    await nextTick()
    expect(wrapper.find(selector).exists()).toBe(false)
    await wrapper.setProps({ show: false, account: null })
    await wrapper.setProps({ show: true, account: { ...account, extra: undefined } })
    expect(wrapper.get(selector).text()).toMatch(/上游已用\s*未知/)
    auth.isAdmin = false
    await nextTick()
    expect(wrapper.find(selector).exists()).toBe(false)
  })
})
