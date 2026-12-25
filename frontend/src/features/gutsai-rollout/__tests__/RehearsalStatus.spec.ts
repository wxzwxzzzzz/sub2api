import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import RehearsalStatus from '../RehearsalStatus.vue'
import { rehearsalMessages } from '../messages'
import type { RehearsalReport } from '../snapshot'

const get = vi.hoisted(() => vi.fn())
const auth = reactive({ isAdmin: true, user: { id: 1 } })
vi.mock('@/features/gutsai/entry', () => ({ coreEnabled: true }))
vi.mock('@/api/client', () => ({ apiClient: { get } }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))

const idle = { known: true, http: 0, sse: 0, ws: 0, queued: 0, settling: 0, async: 0 }
const passed: RehearsalReport = {
  mode: 'rehearsal', enabled: false, scenario: 'success', request_id: 'demo-success',
  current_version: 'demo-v1', candidate_version: 'demo-v2-success', last_confirmed_version: 'demo-v2-success',
  state: 'succeeded', reason: '', terminal: true, remaining: idle, updated_at: '2030-01-01T00:00:00.123456789Z'
}
const paused: RehearsalReport = {
  ...passed, state: 'paused', reason: 'interrupted', terminal: false, pending: 'promote',
  last_confirmed_version: 'demo-v1', remaining: { ...idle, known: false }
}
const ready = (report: unknown) => ({ data: { state: 'ready', report } })

function render(locale = 'zh') {
  const i18n = createI18n({ legacy: false, locale, fallbackLocale: false, messages: { zh: {}, en: {} } })
  const wrapper = mount(RehearsalStatus, { global: { plugins: [i18n] } })
  return { wrapper, i18n }
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  auth.isAdmin = true
  auth.user.id = 1
  get.mockReset().mockResolvedValue(ready(passed))
})

describe('Read-only update rehearsal', () => {
  it('uses only the admin GET and never offers a live update, including after a locale change', async () => {
    const { wrapper, i18n } = render()
    const refresh = wrapper.get('button')
    expect(refresh.attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('正在读取演练快照')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/admin/gutsai-core/rehearsal', {
      headers: { 'Cache-Control': 'no-store' }, signal: expect.any(AbortSignal)
    })
    expect(wrapper.text()).toContain('更新演练')
    expect(wrapper.text()).toContain('只读合成快照')
    expect(wrapper.text()).toContain('真实更新已禁用')
    expect(wrapper.text()).toContain('演练通过')
    expect(wrapper.text()).not.toContain('已发布')
    expect(wrapper.text()).toContain('demo-v2-success')
    expect(wrapper.get('time').attributes('datetime')).toBe(passed.updated_at)
    expect(wrapper.findAll('button, a, input')).toHaveLength(1)
    expect(refresh.text()).toBe('刷新快照')
    i18n.global.locale.value = 'en'
    await nextTick()
    expect(wrapper.text()).toContain('Rehearsal passed')
    expect(wrapper.text()).toContain('Live updates are disabled')
    expect(refresh.text()).toBe('Refresh snapshot')
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('shows all six overlapping counts separately and refreshes to a confirmed rollback', async () => {
    const rollback = {
      ...passed, scenario: 'rollback', request_id: 'demo-rollback',
      candidate_version: 'demo-v2-rollback', last_confirmed_version: 'demo-v1'
    }
    get.mockResolvedValueOnce(ready({
      ...rollback, state: 'draining', reason: 'active_work', terminal: false,
      remaining: { ...idle, http: 1000, sse: 1, ws: 2, queued: 3, settling: 4, async: 0 }
    })).mockResolvedValueOnce(ready({ ...rollback, state: 'rolled_back', reason: 'reconciled' }))
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.text()).toContain('正在排空')
    expect(wrapper.findAll('dl').at(-1)?.findAll('dd').map(item => item.text())).toEqual(['1,000', '1', '2', '3', '4', '0'])
    expect(wrapper.text()).toContain('各项计数可能重叠')
    await wrapper.get('button').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('已演练回退')
    expect(wrapper.text()).toContain('已核实演练结果')
    expect(wrapper.text()).not.toContain('演练通过')
    expect(get.mock.calls.map(([url]) => url)).toEqual(Array(2).fill('/admin/gutsai-core/rehearsal'))
  })

  it('keeps unverified activity out of the counts and never replays a pending action', async () => {
    get.mockResolvedValue(ready(paused))
    const { wrapper, i18n } = render()
    await flushPromises()
    expect(wrapper.text()).toContain('演练已暂停')
    expect(wrapper.text()).toContain('演练中断')
    expect(wrapper.text()).toContain('待核实操作')
    expect(wrapper.text()).toContain('切换接单实例')
    expect(wrapper.text()).toContain('尚未核实')
    expect(wrapper.findAll('dd').some(item => item.text() === '0')).toBe(false)
    expect(wrapper.text()).not.toContain('HTTP')
    expect(wrapper.findAll('button')).toHaveLength(1)
    i18n.global.locale.value = 'en'
    await nextTick()
    expect(wrapper.text()).toContain('Rehearsal paused')
    expect(wrapper.text()).toContain('Not verified')
    expect(get).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['checking', '', '', undefined, '正在检查前提条件'],
    ['preparing', '', 'demo-v1', 'prepare', '正在准备候选实例'],
    ['switching', '', 'demo-v1', 'promote', '正在模拟切换'],
    ['verifying', '', 'demo-v1', undefined, '正在验证切换结果'],
    ['rolling_back', '', 'demo-v2-rollback', 'revert', '正在演练回退'],
    ['retiring', '', 'demo-v1', 'retire_green', '正在模拟退役'],
    ['blocked', 'resource_gate', 'demo-v1', undefined, '演练受阻'],
    ['failed', 'not_ready', 'demo-v1', undefined, '演练失败']
  ])('renders phase %s without exposing a command', async (state, reason, confirmed, pending, expected) => {
    get.mockResolvedValueOnce(ready({
      ...passed, state, scenario: 'rollback', candidate_version: 'demo-v2-rollback',
      last_confirmed_version: confirmed, reason, ...(pending ? { pending } : {}),
      terminal: state === 'blocked' || state === 'failed'
    }))
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.text()).toContain(expected)
    expect(wrapper.findAll('button, a')).toHaveLength(1)
  })

  it.each([
    { state: 'invalid', report: null }, { state: 'ready', report: null },
    { state: 'not_configured', report: passed }, { state: 'other', report: passed },
    { state: 'ready', report: passed, extra: 'hidden' },
    ...[
      { enabled: true }, { mode: 'live' }, { steps: [] }, { reason: 'hidden' },
      { state: 'other' }, { pending: 'hidden' }, { terminal: false }, { scenario: 'rollback' },
      { request_id: 'x'.repeat(65) }, { current_version: 'hidden' }, { updated_at: 'invalid' },
      { remaining: { ...idle, ws: -1 } }, { remaining: { ...idle, sse: 1 } },
      { remaining: { ...idle, http: Number.MAX_SAFE_INTEGER + 1 } }, { remaining: { known: true } },
      { remaining: { ...idle, extra: 'hidden' } }
    ].map(change => ({ state: 'ready', report: { ...passed, ...change } }))
  ])('rejects invalid snapshot %# without exposing any report fields', async data => {
    get.mockResolvedValueOnce({ data })
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.text()).toContain('演练快照无效')
    expect(wrapper.text()).not.toMatch(/hidden|demo-|演练通过/)
    expect(wrapper.find('dl').exists()).toBe(false)
  })

  it('clears stale data on failure and distinguishes missing setup, limits and access denial', async () => {
    const { wrapper } = render()
    await flushPromises()
    get.mockRejectedValueOnce(new Error('hidden'))
      .mockResolvedValueOnce({ data: { state: 'not_configured', report: null } })
      .mockRejectedValueOnce({ status: 413, message: 'hidden' })
      .mockRejectedValueOnce({ status: 403, message: 'hidden' })
    for (const expected of ['暂时无法读取', '尚未配置演练快照', '超出限制', '无权读取']) {
      await wrapper.get('button').trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain(expected)
      expect(wrapper.text()).not.toMatch(/demo-|演练通过|hidden/)
    }
    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
    expect(get).toHaveBeenCalledTimes(5)
  })

  it('does not request without an admin, cancels on identity changes and ignores late responses', async () => {
    auth.isAdmin = false
    let finish!: (value: unknown) => void
    get.mockReturnValueOnce(new Promise(resolve => { finish = resolve })).mockResolvedValueOnce(ready(paused))
    const { wrapper } = render()
    expect(get).not.toHaveBeenCalled()
    auth.isAdmin = true
    await nextTick()
    const signal = get.mock.calls[0][1].signal
    await wrapper.get('button').trigger('click')
    expect(get).toHaveBeenCalledTimes(1)
    auth.user.id = 2
    await flushPromises()
    expect(signal.aborted).toBe(true)
    finish(ready(passed))
    await flushPromises()
    expect(wrapper.text()).toContain('演练已暂停')
    expect(wrapper.text()).not.toContain('演练通过')
    auth.isAdmin = false
    await nextTick()
    expect(wrapper.find('section').exists()).toBe(false)
    expect(get).toHaveBeenCalledTimes(2)
  })

  it('keeps every local translation populated in both languages', () => {
    const { global } = createI18n({ legacy: false, fallbackLocale: false, messages: rehearsalMessages })
    for (const locale of ['zh', 'en'] as const) {
      global.locale.value = locale
      for (const [group, entry] of Object.entries(rehearsalMessages.zh)) {
        const keys = typeof entry === 'string' ? [group] : Object.keys(entry).map(key => `${group}.${key}`)
        for (const key of keys) {
          expect(global.te(key)).toBe(true)
          expect(global.t(key).trim()).not.toBe('')
        }
      }
    }
  })
})
