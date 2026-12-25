import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { createMemoryHistory, createRouter } from 'vue-router'
import { createPinia } from 'pinia'
import { reactive, ref } from 'vue'
import { coreSidebarBlocked } from '../sidebar'

const fixture = vi.hoisted(() => ({
  auth: { isAdmin: false, isObserver: false, isSimpleMode: false, user: { id: 7, balance: 12 } },
  app: {
    backendModeEnabled: false, sidebarCollapsed: false, publicSettingsLoaded: true,
    cachedPublicSettings: {} as Record<string, boolean>
  },
  admin: {
    paymentEnabled: true, customMenuItems: [], smartOpsHiddenMenuItems: [] as string[], fetch: vi.fn()
  },
  autoCredit: vi.fn(async () => ({ outstanding: 0 })),
  summary: vi.fn(),
  refresh: vi.fn()
}))

vi.mock('@/stores/auth', () => ({ useAuthStore: () => fixture.auth }))
vi.mock('@/stores/app', () => ({ useAppStore: () => fixture.app }))
vi.mock('@/stores', () => ({
  useAuthStore: () => fixture.auth,
  useAppStore: () => fixture.app,
  useAdminSettingsStore: () => fixture.admin,
  useOnboardingStore: () => ({ isCurrentStep: () => false }),
  useSupportTicketStore: () => ({})
}))
vi.mock('@/api/autoCredit', () => ({ getMyAutoCredit: fixture.autoCredit }))
vi.mock('@/composables/useCustomerSummary', () => ({
  useCustomerSummary: () => {
    fixture.summary()
    return { stats: ref({ today_actual_cost: 3.5 }), refresh: fixture.refresh }
  }
}))
vi.mock('@/composables/useBatchImageAccess', () => ({
  useBatchImageAccess: () => ({ canUseBatchImage: ref(false), refreshBatchImageAccess: vi.fn() })
}))

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
  fixture.auth = reactive({
    ...fixture.auth, isAdmin: false, isObserver: false, isSimpleMode: false, user: { id: 7, balance: 12 }
  })
  fixture.app = reactive({
    ...fixture.app, backendModeEnabled: false, sidebarCollapsed: false,
    cachedPublicSettings: {
      teams_enabled: true, subsites_enabled: true, affiliate_enabled: true, agent_reseller_enabled: true,
      payment_enabled: true, lottery_enabled: true, catfk_enabled: true, subscription_enabled: true,
      available_channels_enabled: false, support_ticket_enabled: false
    }
  })
  fixture.admin.smartOpsHiddenMenuItems = ['/admin/channel-config']
})
afterEach(() => {
  vi.unstubAllEnvs()
  document.body.innerHTML = ''
})

async function render(flag: string | undefined) {
  vi.stubEnv('VITE_GUTSAI_CORE', flag)
  const { default: AppSidebar } = await import('@/components/layout/AppSidebar.vue')
  const router = createRouter({
    history: createMemoryHistory(),
    routes: ['/billing', '/connect', '/video-tasks', '/:pathMatch(.*)*'].map(path => ({
      path, component: { template: '<main />' }
    }))
  })
  await router.push(fixture.auth.isAdmin ? '/admin/priority-scheduling' : '/dashboard')
  await router.isReady()
  const i18n = createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false })
  const wrapper = mount(AppSidebar, {
    attachTo: document.body,
    global: {
      plugins: [createPinia(), router, i18n],
      stubs: { VersionBadge: true, NewFeatureBadge: true, AnnouncementBell: true }
    }
  })
  await flushPromises()
  const links = () => wrapper.findAll('a').map(link => link.attributes('href'))
  async function searchLabels() {
    await wrapper.get('[aria-haspopup="dialog"]').trigger('click')
    await flushPromises()
    return Array.from(document.querySelectorAll('#feature-search-results [role="option"]'),
      result => result.firstElementChild?.firstElementChild?.textContent)
  }
  return { links, searchLabels, wrapper }
}

const disabledForUsers = ['/billing', '/purchase', '/redeem', '/orders', '/lottery', '/affiliate', '/catfk', '/my-sites']

describe('Core sidebar', () => {
  it.each([undefined, 'false', '1'])('preserves the original customer menu for flag %s', async flag => {
    const { links } = await render(flag)
    expect(links()).toEqual(expect.arrayContaining(disabledForUsers.filter(path => path !== '/redeem')))
    expect(fixture.autoCredit).toHaveBeenCalledOnce()
    fixture.app.cachedPublicSettings.payment_enabled = false
    await flushPromises()
    expect(links()).toContain('/redeem')
    expect(links()).not.toContain('/purchase')
  })

  it.each([false, true])('keeps the customer reads without either top-up shortcut (observer=%s)', async observer => {
    fixture.auth.isObserver = observer
    const { links, searchLabels, wrapper } = await render('true')
    expect(links()).toEqual(expect.arrayContaining(['/dashboard', '/teams', '/subscriptions', '/keys', '/usage', '/profile']))
    expect(links().includes('/admin/accounts')).toBe(observer)
    expect(links().includes('/video-tasks')).toBe(!observer)
    expect(wrapper.text()).toContain('$12.00')
    expect(wrapper.text()).toContain('$3.50')
    expect(fixture.autoCredit).not.toHaveBeenCalled()
    for (const path of [...disabledForUsers, '/admin/gutsai-core', '/available-channels', '/support-tickets']) {
      expect(links()).not.toContain(path)
    }
    const labels = await searchLabels()
    expect(labels).toContain('teams.title')
    expect(labels).not.toContain('nav.affiliate')
    expect(labels).not.toContain('nav.myOrders')
    fixture.app.cachedPublicSettings = { payment_enabled: false, subscription_enabled: false }
    await flushPromises()
    for (const path of [...disabledForUsers, '/subscriptions', '/teams']) expect(links()).not.toContain(path)
  })

  it.each([undefined, 'true'])('filters admin, nested, personal and settings search items together for flag %s', async flag => {
    fixture.auth.isAdmin = true
    const { links, searchLabels } = await render(flag)
    expect(fixture.summary).not.toHaveBeenCalled()
    expect(fixture.refresh).not.toHaveBeenCalled()
    const original = flag !== 'true'
    for (const path of ['/admin/redeem', '/admin/promo-codes', '/admin/qqbot/overview', '/admin/lottery',
      '/admin/collaboration', '/my-sites', '/affiliate', '/billing', '/purchase']) {
      expect(links().includes(path), path).toBe(original)
    }
    expect(links()).toEqual(expect.arrayContaining(['/admin/settings', '/admin/users', '/admin/priority-scheduling',
      '/admin/accounts', '/admin/subscriptions', '/teams', '/subscriptions', '/usage', '/admin/usage']))
    expect(links()).not.toContain('/admin/channel-config')
    const labels = await searchLabels()
    for (const label of ['nav.paymentDashboard', 'nav.paymentPlans', 'nav.affiliateRebateRecords',
      'nav.affiliateInviteRecords', 'admin.settings.registration.title', 'admin.settings.payment.title',
      'admin.settings.features.affiliate.title', 'qqbot.title', 'lottery.adminTitle']) {
      expect(labels.includes(label), label).toBe(original)
    }
    expect(labels).toContain('admin.settings.adminApiKey.title')
    expect(labels).toContain('priorityScheduling.title')
    expect(labels).not.toContain('channelConfig.title')
  })

  it('refreshes the Core summary only while visible and stops watching after unmount', async () => {
    fixture.app.sidebarCollapsed = true
    const { wrapper } = await render('true')
    expect(fixture.summary).not.toHaveBeenCalled()
    expect(fixture.refresh).not.toHaveBeenCalled()

    fixture.app.sidebarCollapsed = false
    await flushPromises()
    expect(fixture.summary).toHaveBeenCalledOnce()
    expect(fixture.refresh).toHaveBeenCalledOnce()
    expect(wrapper.text()).toContain('$3.50')

    fixture.auth.isAdmin = true
    fixture.auth.user = { id: 8, balance: 20 }
    await flushPromises()
    expect(fixture.refresh).toHaveBeenCalledOnce()

    fixture.auth.isAdmin = false
    await flushPromises()
    expect(fixture.summary).toHaveBeenCalledOnce()
    expect(fixture.refresh).toHaveBeenCalledTimes(2)
    expect(wrapper.text()).toContain('$20.00')

    wrapper.unmount()
    fixture.auth.user = { id: 9, balance: 30 }
    await flushPromises()
    expect(fixture.refresh).toHaveBeenCalledTimes(2)
  })

  it('preserves simple mode and the observer-only backend boundary', async () => {
    Object.assign(fixture.auth, { isSimpleMode: true, isObserver: true })
    const { links, wrapper } = await render('true')
    expect(links()).toContain('/usage')
    for (const path of [...disabledForUsers, '/subscriptions', '/teams', '/admin/gutsai-core']) {
      expect(links()).not.toContain(path)
    }
    fixture.app.backendModeEnabled = true
    await flushPromises()
    expect(wrapper.find('[aria-haspopup="dialog"]').exists()).toBe(false)
    expect(wrapper.findAll('nav a').map(link => link.attributes('href'))).toEqual(['/admin/accounts', '/usage'])
  })

  it('matches only disabled route families and preserves lookalikes and unrelated reads', () => {
    for (const path of ['/register', '/payment/result', '/billing?tab=redeem', '/admin/orders/plans',
      '/admin/qqbot/groups', '/admin/affiliates/agents', '/admin/subsites', '/admin/user-recharges']) {
      expect(coreSidebarBlocked(path), path).toBe(true)
    }
    for (const path of ['/teams', '/teams/2', '/subscriptions', '/admin/subscriptions', '/admin/usage-discount',
      '/admin/payment-reports', '/admin/qqbot-tools', '/admin/users', '/custom/lottery']) {
      expect(coreSidebarBlocked(path), path).toBe(false)
    }
  })
})
