import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia } from 'pinia'
import { createI18n } from 'vue-i18n'

const fixture = vi.hoisted(() => ({
  loadLegacy: vi.fn(),
  auth: { isAdmin: true, isAuthenticated: true, isObserver: false, isSimpleMode: false, checkAuth: vi.fn() },
  app: { siteName: 'Console', cachedPublicSettings: {}, publicSettingsLoaded: true, backendModeEnabled: false },
  settings: { customMenuItems: [], smartOpsHiddenMenuItems: [], fetch: vi.fn() }
}))

vi.mock('@/stores/auth', () => ({ useAuthStore: () => fixture.auth }))
vi.mock('@/stores/app', () => ({ useAppStore: () => fixture.app }))
vi.mock('@/stores/adminSettings', () => ({ useAdminSettingsStore: () => fixture.settings }))
vi.mock('@/stores/adminCompliance', () => ({ useAdminComplianceStore: () => ({ initialized: true }) }))
vi.mock('@/stores', () => ({
  useAuthStore: () => fixture.auth,
  useAppStore: () => fixture.app,
  useAdminSettingsStore: () => fixture.settings,
  useOnboardingStore: () => ({}),
  useSupportTicketStore: () => ({})
}))
vi.mock('@/composables/useBatchImageAccess', () => ({
  useBatchImageAccess: () => ({ canUseBatchImage: { value: false }, refreshBatchImageAccess: vi.fn() })
}))
vi.mock('@/composables/useNavigationLoading', () => ({
  useNavigationLoadingState: () => ({ startNavigation: vi.fn(), endNavigation: vi.fn() })
}))
vi.mock('@/composables/useRoutePrefetch', () => ({ useRoutePrefetch: () => ({ triggerPrefetch: vi.fn() }) }))
vi.mock('@/i18n', () => ({ loadLocaleScopes: vi.fn() }))
vi.mock('@/router/title', () => ({ resolveRouteDocumentTitle: () => 'Console' }))
vi.mock('@/api/setup', () => ({ getSetupStatus: vi.fn() }))
vi.mock('@/views/admin/GutsAiCoreView.vue', () => ({ default: { template: '<main />' } }))
vi.mock('@/views/admin/GutsAiMarketView.vue', () => ({ default: { template: '<main />' } }))
vi.mock('@/views/admin/GutsAiHistoryView.vue', () => ({ default: { template: '<main />' } }))
vi.mock('@/views/admin/LoadBalancerView.vue', () => {
  fixture.loadLegacy()
  return { default: { template: '<main />' } }
})
vi.mock('@/views/auth/LoginView.vue', () => ({ default: { template: '<main />' } }))
vi.mock('@/views/user/DashboardView.vue', () => ({ default: { template: '<main />' } }))
vi.mock('@/components/common/VersionBadge.vue', () => ({ default: { template: '<span />' } }))

const path = '/admin/gutsai-core'
const market = '/admin/gutsai-market'
const historyPath = '/admin/gutsai-history'
const legacy = '/admin/load-balancer'
enableAutoUnmount(afterEach)

beforeEach(() => {
  vi.resetModules()
  fixture.loadLegacy.mockClear()
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {})
  Object.assign(fixture.auth, { isAdmin: true, isAuthenticated: true, isObserver: false, isSimpleMode: false })
})

afterEach(() => {
  vi.unstubAllEnvs()
  vi.restoreAllMocks()
})

async function setup(flag: string | undefined) {
  vi.stubEnv('VITE_GUTSAI_CORE', flag)
  const { default: router } = await import('@/router')
  const { default: AppSidebar } = await import('@/components/layout/AppSidebar.vue')
  const i18n = createI18n({ legacy: false, locale: 'en', missingWarn: false, fallbackWarn: false })
  const wrapper = mount(AppSidebar, {
    global: {
      plugins: [createPinia(), router, i18n],
      stubs: { RouterLink: RouterLinkStub, FeatureSearch: true, AnnouncementBell: true, CustomerSidebarSummary: true }
    }
  })
  const links = wrapper.findAllComponents(RouterLinkStub).filter(item => item.props('to') === path)
  return { router, links, wrapper }
}

describe('Core entry', () => {
  it.each([undefined, 'true'])('guards the legacy cluster page and search entry with flag %s', async flag => {
    const { router, wrapper } = await setup(flag)
    const core = flag === 'true'
    const items = wrapper.getComponent({ name: 'FeatureSearch' }).props('items')
    const group = items.find((item: { path: string }) => item.path === '/admin/smart-ops')
    const children = group.children.map((item: { path: string }) => item.path)
    expect(children.includes(legacy)).toBe(!core)
    expect(children).toContain('/admin/priority-scheduling')
    await router.push(legacy + '?tab=upgrade#worker')
    expect(router.currentRoute.value.fullPath).toBe(core ? path : legacy + '?tab=upgrade#worker')
    expect(fixture.loadLegacy).toHaveBeenCalledTimes(core ? 0 : 1)
    if (core) {
      await router.push({ name: 'AdminLoadBalancer' })
      expect(router.currentRoute.value.path).toBe(path)
      expect(fixture.loadLegacy).not.toHaveBeenCalled()
    }
  })

  it.each([undefined, 'false', '1'])('omits the route and menu with flag %s', async flag => {
    const { router, links } = await setup(flag)
    expect(router.hasRoute('AdminGutsAiCore')).toBe(false)
    expect(router.hasRoute('AdminGutsAiMarket')).toBe(false)
    expect(router.hasRoute('AdminGutsAiHistory')).toBe(false)
    expect(links).toHaveLength(0)
  })

  it.each([false, true])('is available once for administrators in simple mode %s', async simple => {
    fixture.auth.isSimpleMode = simple
    const { router, links } = await setup('true')
    expect(links).toHaveLength(1)
    expect(router.resolve(path).meta).toMatchObject({ requiresAdmin: true, requiresAuth: true })
    expect(router.resolve(market).meta).toMatchObject({ requiresAdmin: true, requiresAuth: true })
    expect(router.resolve(historyPath).meta).toMatchObject({ requiresAdmin: true, requiresAuth: true })
    await router.push(path)
    expect(router.currentRoute.value.path).toBe(path)
    await router.push(market)
    expect(router.currentRoute.value.path).toBe(market)
    await router.push(historyPath)
    expect(router.currentRoute.value.path).toBe(historyPath)
  })

  it.each(['user', 'observer', 'anonymous'])('excludes %s from the menu and direct navigation', async role => {
    fixture.auth.isAdmin = false
    fixture.auth.isObserver = role === 'observer'
    fixture.auth.isAuthenticated = role !== 'anonymous'
    const { router, links } = await setup('true')
    expect(links).toHaveLength(0)
    await router.push(path)
    expect(router.currentRoute.value.path).toBe(role === 'anonymous' ? '/login' : '/dashboard')
    if (role === 'anonymous') expect(router.currentRoute.value.query.redirect).toBe(path)
    await router.push(market)
    expect(router.currentRoute.value.path).toBe(role === 'anonymous' ? '/login' : '/dashboard')
    if (role === 'anonymous') expect(router.currentRoute.value.query.redirect).toBe(market)
    await router.push(historyPath)
    expect(router.currentRoute.value.path).toBe(role === 'anonymous' ? '/login' : '/dashboard')
    if (role === 'anonymous') expect(router.currentRoute.value.query.redirect).toBe(historyPath)
    await router.push(legacy)
    expect(router.currentRoute.value.path).toBe(role === 'anonymous' ? '/login' : '/dashboard')
    expect(fixture.loadLegacy).not.toHaveBeenCalled()
  })
})
