import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en/misc'

const state = vi.hoisted(() => ({
  admin: true,
  fetchVersion: vi.fn(),
  getVersion: vi.fn(),
  getRollbackVersions: vi.fn(),
  performUpdate: vi.fn(),
  rollback: vi.fn(),
  restartService: vi.fn()
}))

vi.mock('@/api/admin/system', () => state)
vi.mock('@/stores', () => ({
  useAuthStore: () => ({ isAdmin: state.admin }),
  useAppStore: () => ({
    hasUpdate: true, buildType: 'release', latestVersion: '2.0.0', fetchVersion: state.fetchVersion
  })
}))

enableAutoUnmount(afterEach)
beforeEach(() => {
  vi.resetModules()
  vi.clearAllMocks()
  vi.useFakeTimers()
  state.admin = true
  state.getVersion.mockResolvedValue({ in_progress: false, restart_required: false })
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllEnvs()
  sessionStorage.clear()
})

async function render(flag: string | undefined) {
  vi.stubEnv('VITE_GUTSAI_CORE', flag)
  const { default: VersionBadge } = await import('../VersionBadge.vue')
  const { createPinia } = await import('pinia')
  const wrapper = mount(VersionBadge, {
    props: { version: '1.0.0' },
    global: {
      plugins: [createPinia(), createI18n({ legacy: false, locale: 'en', messages: { en } })],
      stubs: { RouterLink: RouterLinkStub }
    }
  })
  await flushPromises()
  return wrapper
}

describe('VersionBadge in a Core build', () => {
  it.each(['unknown', 'restart_required'])('links to Core without resuming legacy state %s', async saved => {
    sessionStorage.setItem('system-update-recovery', saved)
    const wrapper = await render('true')
    const link = wrapper.getComponent(RouterLinkStub)
    expect(link.props('to')).toBe('/admin/gutsai-core')
    expect(link.text()).toContain('1.0.0')
    await link.trigger('click')
    await vi.advanceTimersByTimeAsync(9000)
    expect(wrapper.find('button').exists()).toBe(false)
    expect(sessionStorage.getItem('system-update-recovery')).toBe(saved)
    for (const method of [state.fetchVersion, state.getVersion, state.getRollbackVersions,
      state.performUpdate, state.rollback, state.restartService]) {
      expect(method).not.toHaveBeenCalled()
    }
  })

  it('keeps non-admin version text static', async () => {
    state.admin = false
    const wrapper = await render('true')
    expect(wrapper.text()).toBe('v1.0.0')
    expect(wrapper.findComponent(RouterLinkStub).exists()).toBe(false)
    expect(state.getVersion).not.toHaveBeenCalled()
  })

  it('keeps the original dropdown and version check by default', async () => {
    const wrapper = await render(undefined)
    expect(wrapper.findComponent(RouterLinkStub).exists()).toBe(false)
    expect(state.fetchVersion).toHaveBeenCalledWith(false)
    expect(state.getVersion).toHaveBeenCalledTimes(1)
    await wrapper.get('button').trigger('click')
    expect(wrapper.text()).toContain('2.0.0')
  })
})
