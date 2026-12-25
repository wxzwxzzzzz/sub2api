import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import GutsAiMarketView from '@/views/admin/GutsAiMarketView.vue'

const get = vi.hoisted(() => vi.fn())
const flags = vi.hoisted(() => ({ coreEnabled: true }))
const auth = reactive({ isAdmin: true, user: { id: 1 } })

vi.mock('@/api/client', () => ({ apiClient: { get } }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/features/gutsai/entry', () => flags)
vi.mock('@/components/layout/AppLayout.vue', () => ({ default: { template: '<main><slot /></main>' } }))

function report(product: string, day: string, low: number) {
  const point = {
    interval_minutes: 15, stock: null, stock_samples: 0, samples: 1, shops: 1,
    up: 0, down: 0, flat: 0, low, median: low
  }
  return {
    product, from: day, to: day, history: [],
    market: [
      { ...point, at: day + 'T08:00:00+08:00', low: low + 1, median: low + 1 },
      { ...point, at: day + 'T08:15:00+08:00', down: 1 }
    ]
  }
}

const latest = report('chatgpt-plus', '2024-02-29', 12.5)
const data = {
  state: 'ready',
  reports: [latest, report('chatgpt-plus-recharge', '2024-02-29', 20), report('chatgpt-plus', '2024-02-28', 31)]
}

function render(locale = 'zh') {
  return mount(GutsAiMarketView, {
    global: { plugins: [createI18n({ legacy: false, locale })] }
  })
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  get.mockReset().mockResolvedValue({ data })
  flags.coreEnabled = true
  auth.isAdmin = true
  auth.user.id = 1
})

describe('GutsAiMarketView', () => {
  it('reads one admin snapshot and isolates the day and product locally', async () => {
    const wrapper = render()
    expect(wrapper.get('[role=status]').text()).toContain('正在读取')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/admin/gutsai-core/market', {
      signal: expect.any(AbortSignal), headers: { 'Cache-Control': 'no-store' }
    })
    expect(wrapper.findAll('button')).toHaveLength(2)
    expect(wrapper.text()).toContain('12.50')
    expect(wrapper.text()).toContain('20.00')
    expect(wrapper.text()).not.toMatch(/13\.50|31\.00/)
    await wrapper.get('button').trigger('click')
    expect(wrapper.get('section').text()).toContain('13.50')
    expect(wrapper.get('section').text()).not.toContain('20.00')
    await wrapper.get('select').setValue('2024-02-28')
    expect(wrapper.find('section').exists()).toBe(false)
    expect(wrapper.text()).toContain('31.00')
    expect(wrapper.text()).not.toMatch(/12\.50|20\.00/)
    expect(wrapper.find('input,form,a').exists()).toBe(false)
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('switches the page and expanded history together without reloading or registering global keys', async () => {
    const i18n = createI18n({ legacy: false, locale: 'zh', messages: { zh: {}, en: {} } })
    const wrapper = mount(GutsAiMarketView, { global: { plugins: [i18n] } })
    await flushPromises()
    await wrapper.get('button').trigger('click')
    expect(wrapper.get('h1').text()).toBe('采购行情')
    expect(wrapper.get('header p').text()).toContain('展开产品')
    expect(wrapper.get('label').text()).toContain('采样日期')
    expect(wrapper.get('section').attributes('aria-label')).toBe('行情概览')
    expect(wrapper.get('h3').text()).toBe('Plus 未接码成品')
    i18n.global.locale.value = 'en'
    await nextTick()
    expect(wrapper.get('h1').text()).toBe('Market overview')
    expect(wrapper.get('header p').text()).toContain('Expand a product')
    expect(wrapper.get('label').text()).toContain('Sample date')
    expect(wrapper.get('section').attributes('aria-label')).toBe('Market overview')
    expect(wrapper.get('h3').text()).toBe('Plus unverified account')
    expect(wrapper.get('section').text()).toContain('13.50')
    expect(wrapper.text()).not.toMatch(/\p{Script=Han}/u)
    expect(i18n.global.getLocaleMessage('zh')).toEqual({})
    expect(i18n.global.getLocaleMessage('en')).toEqual({})
    expect(get).toHaveBeenCalledTimes(1)
  })

  it.each([
    ['not_configured', '未接入', 'No market data source configured'],
    ['invalid', '文件不可用', 'The market file is unavailable'],
    ['empty', '暂无行情记录', 'The configured file contains no samples'],
    ['failed', '读取失败', 'Unable to load market data']
  ])('localizes loading and %s without inventing samples', async (state, zh, en) => {
    for (const locale of ['zh', 'en']) {
      if (state === 'failed') get.mockRejectedValueOnce(new Error('hidden-value'))
      else get.mockResolvedValueOnce({ data: { state, reports: [], notes: 'hidden-value' } })
      const wrapper = render(locale)
      expect(wrapper.get('[role=status]').text()).toContain(locale === 'zh' ? '正在读取' : 'Loading offline')
      await flushPromises()
      expect(wrapper.text()).toContain(locale === 'zh' ? zh : en)
      expect(wrapper.text()).not.toContain('hidden-value')
      expect(wrapper.find('select,table,button').exists()).toBe(false)
    }
  })

  it('does not request data outside Core or without an admin', async () => {
    flags.coreEnabled = false
    expect(render().find('table').exists()).toBe(false)
    flags.coreEnabled = true
    auth.isAdmin = false
    expect(render().find('table').exists()).toBe(false)
    await flushPromises()
    expect(get).not.toHaveBeenCalled()
  })

  it('aborts on identity changes and ignores a late response', async () => {
    let resolve!: (value: unknown) => void
    get.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    get.mockResolvedValueOnce({ data: { state: 'not_configured', reports: [] } })
    const wrapper = render('en')
    const signal = get.mock.calls[0][1].signal
    auth.user.id = 2
    await nextTick()
    expect(signal.aborted).toBe(true)
    resolve({ data })
    await flushPromises()
    expect(wrapper.text()).toContain('No market data source configured')
    expect(wrapper.find('table').exists()).toBe(false)
    auth.isAdmin = false
    await nextTick()
    expect(wrapper.find('h1').exists()).toBe(false)
  })

  it('fails closed on private, ambiguous or out-of-scope data and errors', async () => {
    for (const reports of [
      [{ ...latest, history: [{ price: 124 }] }],
      [latest, latest],
      [{ ...latest, product: 'hidden-product' }],
      [{ ...latest, market: [{ ...latest.market[0], at: '2024-03-01T00:00:00+08:00' }] }]
    ]) {
      get.mockResolvedValueOnce({ data: { state: 'ready', reports } })
      const wrapper = render()
      await flushPromises()
      expect(wrapper.get('[role=alert]').text()).toContain('读取失败')
      expect(wrapper.find('table').exists()).toBe(false)
    }
    get.mockRejectedValueOnce(new Error('hidden-error'))
    const failed = render()
    await flushPromises()
    expect(failed.text()).not.toContain('hidden-error')
    expect(failed.get('[role=alert]').text()).toContain('读取失败')
  })
})
