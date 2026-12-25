import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import { createPinia } from 'pinia'
import GutsAiCoreView from '@/views/admin/GutsAiCoreView.vue'
import RehearsalStatus from '@/features/gutsai-rollout/RehearsalStatus.vue'
import { coreMessages } from '../messages'

const get = vi.hoisted(() => vi.fn())
vi.hoisted(() => vi.stubEnv('VITE_GUTSAI_CORE', 'true'))
afterAll(() => vi.unstubAllEnvs())
const auth = reactive({ isAdmin: true, user: { id: 42 } })
const settings = reactive({ opsMonitoringEnabled: true, smartOpsHiddenMenuItems: [] as string[] })

vi.mock('@/api/client', () => ({ apiClient: { get } }))
vi.mock('@/features/gutsai-rollout/snapshot', () => ({
  counters: [],
  getSnapshot: async () => ({ state: 'not_configured', report: null })
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/stores/adminSettings', () => ({ useAdminSettingsStore: () => settings }))
vi.mock('@/components/layout/AppLayout.vue', () => ({ default: { template: '<main><slot /></main>' } }))

const status = {
  version: '1.2.3',
  profile: 'core',
  update: { state: 'not_configured', enabled: false, reason: 'controller_not_connected' },
  scheduler: { enabled: true, evaluated: 1200, changed: 30 }
}

function render(locale = 'zh') {
  const common = { newFeature: 'New', dismissNewFeature: 'Dismiss' }
  const i18n = createI18n({ legacy: false, locale, messages: { zh: { common }, en: { common } } })
  const wrapper = mount(GutsAiCoreView, {
    global: {
      plugins: [i18n, createPinia()],
      stubs: { RouterLink: RouterLinkStub }
    }
  })
  return { wrapper, i18n }
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  get.mockReset().mockResolvedValue({ data: status })
  auth.isAdmin = true
  auth.user.id = 42
  settings.opsMonitoringEnabled = true
  settings.smartOpsHiddenMenuItems = []
})

describe('GutsAi Core overview', () => {
  it('resolves every local message in both languages without global or fallback messages', () => {
    const keys = Object.keys(coreMessages.zh).sort()
    expect(keys.length).toBeGreaterThan(0)
    expect(Object.keys(coreMessages.en).sort()).toEqual(keys)
    for (const locale of ['zh', 'en'] as const) {
      const { global } = createI18n({ legacy: false, locale, fallbackLocale: false, messages: coreMessages })
      for (const [key, message] of Object.entries(coreMessages[locale])) {
        expect(message.trim(), `${locale}.${key}`).not.toBe('')
        expect(global.te(key, locale)).toBe(true)
        expect(global.t(key)).toBe(message)
      }
    }
  })

  it.each(['full', 'other', undefined])('closes the overview on a mismatched profile (%s)', async profile => {
    const { wrapper, i18n } = render()
    await flushPromises()
    expect(wrapper.findComponent(RehearsalStatus).exists()).toBe(true)
    get.mockResolvedValueOnce({ data: { ...status, version: 'rejected-version', profile } })
    await wrapper.get('[data-testid="core-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('模式与 Core 面板不匹配')
    expect(wrapper.text()).not.toContain('1.2.3')
    expect(wrapper.text()).not.toContain('rejected-version')
    expect(wrapper.find('time, #core-scheduling, #core-links').exists()).toBe(false)
    expect(wrapper.findComponent(RehearsalStatus).exists()).toBe(false)
    expect(wrapper.findAllComponents(RouterLinkStub)).toHaveLength(0)
    i18n.global.locale.value = 'en'
    await nextTick()
    expect(wrapper.get('[role="alert"]').text()).toContain('Server mode does not match')
    await wrapper.get('[data-testid="core-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.findComponent(RehearsalStatus).exists()).toBe(true)
  })

  it('reads the status once and displays the observed suggestions, with no update action', async () => {
    const { wrapper, i18n } = render()
    expect(wrapper.get('[role="status"]').text()).toContain('正在读取')
    await flushPromises()
    expect(get).toHaveBeenCalledTimes(1)
    expect(get).toHaveBeenCalledWith('/admin/gutsai-core/status', expect.objectContaining({
      headers: { 'Cache-Control': 'no-store' }, signal: expect.any(AbortSignal)
    }))
    expect(wrapper.text()).toContain('1.2.3')
    expect(wrapper.text()).toContain('Core')
    expect(wrapper.text()).toContain('建议变更次数')
    expect(wrapper.text()).toContain('1,200')
    expect(wrapper.text()).toContain('2.5%')
    expect(wrapper.getComponent(RehearsalStatus).text()).toContain('更新演练')
    expect(wrapper.text()).toContain('历史查询')
    expect(wrapper.text()).not.toContain('一键更新')
    i18n.global.locale.value = 'en'
    await nextTick()
    expect(wrapper.text()).toContain('Suggested changes')
    expect(wrapper.getComponent(RehearsalStatus).text()).toContain('Update rehearsal')
    expect(wrapper.text()).toContain('History')
    expect(wrapper.text()).not.toContain('One-click update')
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('shows zero counters, hides only the unavailable rate, and keeps the switch local', async () => {
    get.mockResolvedValueOnce({ data: {
      ...status, version: 'unknown', scheduler: { enabled: false, evaluated: 0, changed: 0 }
    } })
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.text()).toContain('Core')
    expect(wrapper.text()).toContain('未知')
    expect(wrapper.text()).toContain('已停用')
    expect(wrapper.text()).toContain('暂无调度评估')
    expect(wrapper.text()).not.toContain('0%')
    expect(wrapper.text()).toContain('建议变更占比')
    await wrapper.get('input[role="switch"]').setValue(true)
    expect(wrapper.text()).not.toContain('建议变更占比')
    expect(wrapper.findAll('dd').map(e => e.text())).toEqual(['未知', 'Core', '0', '0'])
    expect(get).toHaveBeenCalledTimes(1)
    await wrapper.get('input[role="switch"]').setValue(false)
    expect(wrapper.text()).toContain('建议变更占比')
  })

  it('never converts missing or unsafe counts into zero or enables an unrecognized update state', async () => {
    get.mockResolvedValueOnce({ data: {
      ...status, scheduler: { enabled: true, changed: Number.MAX_SAFE_INTEGER + 1 },
      update: { enabled: true, state: 'other' }
    } })
    const { wrapper } = render('en')
    await flushPromises()
    expect(wrapper.text()).toContain('Some counts are unavailable')
    expect(wrapper.getComponent(RehearsalStatus).text()).toContain('Update rehearsal')
    expect(wrapper.text()).not.toContain('One-click update')
    await wrapper.get('input[role="switch"]').setValue(true)
    expect(wrapper.text()).toContain('No scheduling metrics to display')
    expect(wrapper.text()).not.toContain('0%')
  })

  it('distinguishes a measured zero percentage from no evaluations', async () => {
    get.mockResolvedValueOnce({ data: { ...status, scheduler: { enabled: true, evaluated: 57, changed: 0 } } })
    const { wrapper } = render()
    await flushPromises()
    await wrapper.get('input[role="switch"]').setValue(true)
    expect(wrapper.text()).toContain('0%')
    expect(wrapper.text()).not.toContain('暂无调度评估')
  })

  it('honors existing monitoring and smart operations visibility preferences', async () => {
    const { wrapper } = render()
    await flushPromises()
    const links = () => wrapper.findAllComponents(RouterLinkStub).map(item => item.props('to'))
    expect(links()).toEqual(['/admin/priority-scheduling', '/admin/accounts', '/admin/usage', '/admin/ops', '/admin/gutsai-market', '/admin/gutsai-history'])
    settings.smartOpsHiddenMenuItems = ['/admin/priority-scheduling']
    settings.opsMonitoringEnabled = false
    await nextTick()
    expect(links()).toEqual(['/admin/accounts', '/admin/usage', '/admin/gutsai-market', '/admin/gutsai-history'])
  })

  it('handles a failed refresh without presenting the previous values as current and retries on demand', async () => {
    const { wrapper } = render()
    await flushPromises()
    get.mockRejectedValueOnce(new Error('synthetic error'))
    await wrapper.get('[data-testid="core-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('无法读取')
    expect(wrapper.text()).not.toContain('1.2.3')
    expect(wrapper.text()).not.toContain('synthetic error')
    get.mockResolvedValueOnce({ data: {} })
    await wrapper.get('[data-testid="core-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[role="alert"]').exists()).toBe(true)
    await wrapper.get('[data-testid="core-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('1.2.3')
    expect(get).toHaveBeenCalledTimes(4)
  })

  it('guards requests by admin identity and discards late responses after a role change', async () => {
    auth.isAdmin = false
    let finish!: (reply: unknown) => void
    get.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const { wrapper } = render()
    expect(get).not.toHaveBeenCalled()
    auth.isAdmin = true
    await nextTick()
    const signal = get.mock.calls[0][1].signal
    expect(wrapper.get('[data-testid="core-refresh"]').attributes('disabled')).toBeDefined()
    auth.isAdmin = false
    await nextTick()
    expect(signal.aborted).toBe(true)
    finish({ data: status })
    await flushPromises()
    expect(wrapper.text()).not.toContain('1.2.3')
    expect(get).toHaveBeenCalledTimes(1)
  })
})
