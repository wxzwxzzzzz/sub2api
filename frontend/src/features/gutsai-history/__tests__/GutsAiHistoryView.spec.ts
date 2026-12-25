import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { enableAutoUnmount, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import { nextTick, reactive } from 'vue'
import { createI18n } from 'vue-i18n'
import GutsAiHistoryView from '@/views/admin/GutsAiHistoryView.vue'
import { getHistory, historyStatuses, type HistoryItem, type HistoryQuery } from '@/api/admin/gutsaiHistory'
import { historyMessages } from '../messages'

const get = vi.hoisted(() => vi.fn())
const flags = vi.hoisted(() => ({ coreEnabled: true, corePath: '/admin/gutsai-core' }))
const auth = reactive({ isAdmin: true, user: { id: 42 } })
vi.mock('@/api/client', () => ({ apiClient: { get } }))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => auth }))
vi.mock('@/features/gutsai/entry', () => flags)
vi.mock('@/components/layout/AppLayout.vue', () => ({ default: { template: '<main><slot /></main>' } }))

const usage: HistoryItem = {
  kind: 'usage', at: '2024-02-29T10:11:12.123456789Z', sources: ['legacy', 'lite'],
  model: 'demo/unit-v1.2:mini', input: '9007199254740993', output: '0', cache_read: '', cache_write: '42',
  amount: '0.000000000123400', currency: 'USD', status: ''
}
const payment: HistoryItem = {
  kind: 'payment', at: '2024-02-29T09:00:00+00:00', sources: ['lite'],
  model: '', input: '', output: '', cache_read: '', cache_write: '',
  amount: '0', currency: 'CNY', status: 'FAILED'
}
const query: HistoryQuery = { page: 1, page_size: 20, source: 'all', kind: 'all' }

function reply(items: unknown[], fields = {}) {
  return { data: {
    scope: 'archive_only', state: 'ready', page: 1, page_size: 20, items, total: items.length, ...fields
  } }
}

function render(locale = 'zh') {
  const i18n = createI18n({ legacy: false, locale })
  const wrapper = mount(GutsAiHistoryView, {
    global: { plugins: [i18n], stubs: { RouterLink: RouterLinkStub } }
  })
  const button = (text: string) => wrapper.findAll('button').find(el => el.text() === text)!
  return { wrapper, button, i18n }
}

enableAutoUnmount(afterEach)
beforeEach(() => {
  flags.coreEnabled = true
  auth.isAdmin = true
  get.mockReset().mockResolvedValue(reply([usage, payment]))
})

describe('Read-only Core archive', () => {
  it('renders the returned events once per row, preserving UTC, decimal precision and explicit zero', async () => {
    const { wrapper, i18n } = render()
    expect(wrapper.get('[role="status"]').text()).toContain('正在读取')
    await flushPromises()
    expect(get).toHaveBeenCalledWith('/admin/gutsai-core/history', {
      params: query, signal: expect.any(AbortSignal), headers: { 'Cache-Control': 'no-store' }
    })
    const rows = wrapper.findAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0].get('time').attributes('datetime')).toBe(usage.at)
    expect(rows[0].text()).toContain('123456789')
    expect(rows[0].text()).toContain('旧站')
    expect(rows[0].text()).toContain('Lite')
    expect(rows[0].text()).toContain(usage.input)
    expect(rows[0].text()).toContain(usage.amount + ' USD')
    expect(rows[0].get('.cache').text()).toContain('—')
    expect(rows[0].get('.cache').text()).toContain('42')
    expect(rows[1].text()).toContain('0 CNY')
    expect(rows[1].text()).toContain('失败')
    expect(wrapper.find('tbody button,tbody a,input,form').exists()).toBe(false)
    i18n.global.locale.value = 'en'
    await nextTick()
    expect(wrapper.text()).toContain('Read-only archive')
    expect(wrapper.text()).toContain('Failed')
    expect(wrapper.text()).toContain('Legacy')
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('leaves distinct events with identical public fields intact', async () => {
    get.mockResolvedValueOnce(reply([usage, usage]))
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.findAll('tbody tr')).toHaveLength(2)
  })

  it('uses only the four filters, resetting the page on source, type and size changes', async () => {
    get.mockImplementation(async (_url, { params }) => reply(
      [params.kind === 'payment' ? payment : usage],
      { page: params.page, page_size: params.page_size, total: 51 }
    ))
    const { wrapper, button } = render()
    await flushPromises()
    const next = wrapper.get('[aria-label="下一页"]')
    expect(wrapper.get('[aria-label="上一页"]').attributes('disabled')).toBeDefined()
    await next.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('2 / 3')
    await wrapper.get('select[aria-label="记录来源"]').setValue('lite')
    await flushPromises()
    expect(wrapper.text()).toContain('旧站')
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    await wrapper.get('[aria-label="下一页"]').trigger('click')
    await flushPromises()
    await button('支付').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('0 CNY')
    await wrapper.get('[aria-label="下一页"]').trigger('click')
    await flushPromises()
    await wrapper.get('select[aria-label="每页条数"]').setValue('50')
    await flushPromises()
    expect(wrapper.text()).toContain('1 / 2')
    expect(get.mock.calls.map(([, options]) => options.params)).toEqual([
      query, { ...query, page: 2 }, { ...query, source: 'lite' },
      { ...query, page: 2, source: 'lite' }, { ...query, source: 'lite', kind: 'payment' },
      { ...query, page: 2, source: 'lite', kind: 'payment' },
      { ...query, source: 'lite', kind: 'payment', page_size: 50 }
    ])
  })

  it('distinguishes an empty page, no matches and an unavailable archive', async () => {
    get.mockResolvedValueOnce(reply([usage], { total: 21 }))
      .mockResolvedValueOnce(reply([], { page: 2, total: 6 }))
      .mockResolvedValueOnce(reply([usage]))
      .mockResolvedValueOnce(reply([]))
      .mockResolvedValueOnce(reply([], { state: 'not_configured' }))
      .mockResolvedValueOnce(reply([], { state: 'invalid' }))
    const { wrapper, button } = render()
    await flushPromises()
    await wrapper.get('[aria-label="下一页"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('当前页已无记录')
    await button('返回第一页').trigger('click')
    await flushPromises()
    await button('支付').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('没有符合筛选条件的记录')
    await button('重置筛选').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('尚未接入')
    await button('刷新').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('校验失败')
    expect(wrapper.find('table').exists()).toBe(false)
    expect(get).toHaveBeenCalledTimes(6)
  })

  it('discards an older response and clears the table on failure before manual retry', async () => {
    let finish!: (response: unknown) => void
    get.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
      .mockResolvedValueOnce(reply([payment]))
      .mockRejectedValueOnce(new Error('synthetic server detail'))
      .mockResolvedValueOnce(reply([payment]))
    const { wrapper, button } = render()
    await button('支付').trigger('click')
    await flushPromises()
    expect(get.mock.calls[0][1].signal.aborted).toBe(true)
    finish(reply([usage]))
    await flushPromises()
    expect(wrapper.text()).not.toContain(usage.model)
    await button('刷新').trigger('click')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('无法读取')
    expect(wrapper.text()).not.toContain('synthetic server detail')
    expect(wrapper.find('table').exists()).toBe(false)
    await button('重新读取').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('0 CNY')
    expect(get).toHaveBeenCalledTimes(4)
  })

  it('gates requests on Core and admin access, and drops rows on revocation', async () => {
    flags.coreEnabled = false
    const off = render().wrapper
    expect(get).not.toHaveBeenCalled()
    expect(off.find('select').exists()).toBe(false)
    flags.coreEnabled = true
    auth.isAdmin = false
    const { wrapper } = render()
    expect(get).not.toHaveBeenCalled()
    auth.isAdmin = true
    await flushPromises()
    expect(wrapper.find('table').exists()).toBe(true)
    auth.isAdmin = false
    await nextTick()
    expect(wrapper.find('table').exists()).toBe(false)
    expect(get.mock.calls[0][1].signal.aborted).toBe(true)
  })

  it.each([
    { model: 'demo@example.invalid' }, { model: 'demo//invalid' }, { model: 'model/user-example' },
    { model: 'a'.repeat(40) }, { model: null }, { status: 'UNRECOGNIZED' }, { status: null },
    { currency: 'EUR' }, { currency: '' },
    { amount: '1e3' }, { input: 0 }, { output: '01' }, { cache_write: '-1' }, { cache_read: null },
    { at: '2023-02-29T00:00:00Z' }, { sources: ['lite', 'legacy'] }, { sources: ['legacy', 'unknown'] },
    { sources: ['legacy', 'lite', 'legacy'] }, { sources: [] }, { extra: 'unexpected' }
  ])('rejects the entire response containing a malformed field %j', async invalid => {
    get.mockResolvedValueOnce(reply([payment, { ...usage, ...invalid }]))
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('校验失败')
    expect(wrapper.find('tbody').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('demo@example.invalid')
    expect(wrapper.text()).not.toContain('UNRECOGNIZED')
  })

  it.each([
    { scope: 'live' }, { private: 'unexpected' }, { state: 'not_configured' }, { state: 'invalid' },
    { state: 'unexpected' }, { page: 0 }, { page: 1.5 }, { page: 2 }, { page_size: 50 },
    { page_size: '20' }, { items: null }, { items: [usage], total: 0 }, { total: -1 },
    { total: 1.5 }, { total: Number.POSITIVE_INFINITY }, { total: Number.MAX_SAFE_INTEGER + 1 }
  ])('rejects mismatched or non-ready data %j', async invalid => {
    get.mockResolvedValueOnce(reply([usage], invalid))
    await expect(getHistory(query, new AbortController().signal)).rejects.toThrow()
  })

  it.each([null, [], 'invalid', 42])('rejects a non-object archive envelope %j', async data => {
    get.mockResolvedValueOnce({ data })
    await expect(getHistory(query, new AbortController().signal)).rejects.toThrow()
  })

  it('rejects a non-object row without exposing a partial table', async () => {
    get.mockResolvedValueOnce(reply([payment, null]))
    const { wrapper } = render()
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toContain('校验失败')
    expect(wrapper.find('tbody').exists()).toBe(false)
  })

  it('does not forward extra query fields or accept unsupported page sizes', async () => {
    const signal = new AbortController().signal
    const request = { ...query, page_size: 10 as const, path: 'ignored' }
    get.mockResolvedValueOnce(reply([usage], { page_size: 10 }))
    await getHistory(request, signal)
    expect(get.mock.calls[0][1].params).toEqual({ ...query, page_size: 10 })
    for (const invalid of [{ page: 0 }, { page_size: 100 }, { source: 'other' }, { kind: 'other' }]) {
      await expect(getHistory({ ...query, ...invalid } as HistoryQuery, signal)).rejects.toThrow()
    }
    expect(get).toHaveBeenCalledTimes(1)
  })

  it('translates every filter and allowlisted status in both languages', () => {
    const { zh, en } = historyMessages
    expect(Object.keys(zh).sort()).toEqual(Object.keys(en).sort())
    for (const locale of [zh, en]) {
      expect(Object.keys(locale.statuses).sort()).toEqual([...historyStatuses].sort())
      for (const value of Object.values(locale)) {
        const messages = typeof value === 'string' ? [value] : Object.values(value)
        expect(messages.every(text => text.trim() !== '')).toBe(true)
      }
    }
  })
})
