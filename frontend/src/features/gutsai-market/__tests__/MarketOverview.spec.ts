import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { createI18n } from 'vue-i18n'
import MarketOverview from '../MarketOverview.vue'
import { marketProducts, type MarketPoint, type MarketReport, type MarketScope, type PricePoint } from '../market'

const scope: MarketScope = { product: 'chatgpt-pro-5x', from: '2024-02-29', to: '2024-02-29' }
const start = '2024-02-29T00:00:00+08:00'
const later = '2024-02-29T00:15:00+08:00'

const point: MarketPoint = {
  at: start, interval_minutes: 15, samples: 1, shops: 1, low: 12.5, median: 12.5,
  stock: null, stock_samples: 0, up: 0, down: 0, flat: 0
}
const quote: PricePoint = {
  at: start, interval_minutes: 15, price: 12.5, currency: 'CNY', stock: null, available: true
}

function render(report: MarketReport | null, locale = 'zh') {
  return mount(MarketOverview, {
    props: { scope, report },
    attrs: { 'data-source': 'hidden-source' },
    global: { plugins: [createI18n({ legacy: false, locale })] }
  })
}

describe('MarketOverview', () => {
  it.each([
    ['zh', ['采样时间', '报价', '最低价', '中位价', '有效商家'], '不可用', '所选日期内暂无行情', '产品或日期无效'],
    ['en', ['Sample time', 'Quote', 'Low', 'Median', 'Priced shops'], 'Unavailable', 'No samples for these dates', 'Invalid product or dates']
  ] as const)('localizes all columns and detail states in %s', async (locale, columns, unavailable, empty, invalid) => {
    const wrapper = render({ ...scope, market: [point], history: [{ ...quote, available: false }] }, locale)
    expect(wrapper.findAll('thead th').map(th => th.text())).toEqual(columns)
    expect(wrapper.get('tbody td').text()).toBe(unavailable)
    await wrapper.setProps({ report: null })
    expect(wrapper.get('[role=status]').text()).toBe(empty)
    await wrapper.setProps({ scope: { ...scope, from: 'invalid' } })
    expect(wrapper.get('[role=status]').text()).toBe(invalid)
  })

  it('retains distinct product kinds and renders the selected tier without controls', () => {
    expect(Object.keys(marketProducts)).toHaveLength(10)
    expect(marketProducts['chatgpt-pro-5x'].kind).toBe('recharge')
    expect(marketProducts['chatgpt-pro-5x-account'].kind).toBe('account')
    expect(marketProducts['gemini-ultra-20x-account'].kind).toBe('gemini')
    expect(marketProducts['openai-phone-verification'].kind).toBe('phone')
    const wrapper = render({ ...scope, market: [point], history: [quote] })
    expect(wrapper.get('h3').text()).toBe('Pro 100 代充')
    expect(wrapper.get('header').text()).toContain('UTC+8 · CNY')
    expect(wrapper.findAll('tbody td').map(cell => cell.text())).toEqual(['12.50', '12.50', '12.50', '1'])
    expect(wrapper.find('a,button,form,input,img,iframe').exists()).toBe(false)
  })

  it('joins quotes by instant without carry-forward, in reverse order without changing input', () => {
    const market = Object.freeze([point, { ...point, at: later, low: null, median: null, shops: 0 }])
    const wrapper = render({ ...scope, market, history: [{ ...quote, price: 14.125 }] }, 'en')
    expect(wrapper.get('h3').text()).toBe('Pro 100 top-up')
    const rows = wrapper.findAll('tbody tr')
    expect(rows.map(row => row.get('time').text())).toEqual(['00:15:00', '00:00:00'])
    expect(rows[0].findAll('td').map(cell => cell.text())).toEqual(['—', '—', '—', '0'])
    expect(rows[1].get('td').text()).toBe('14.125')
    expect(market[0].at).toBe(start)
  })

  it('drops stale data on a product or date change and handles empty reports', async () => {
    const report = { ...scope, market: [point], history: [quote] }
    const wrapper = render(report)
    await wrapper.setProps({ scope: { ...scope, product: 'chatgpt-pro-5x-account' } })
    expect(wrapper.get('h3').text()).toBe('Pro 100 成品')
    expect(wrapper.find('table').exists()).toBe(false)
    await wrapper.setProps({ scope: { ...scope, to: '2024-03-01' } })
    expect(wrapper.text()).not.toContain('12.50')
    await wrapper.setProps({ scope, report: null })
    expect(wrapper.get('[role=status]').text()).toContain('暂无行情')
    await wrapper.setProps({ report: { ...scope, market: [point], history: [] } })
    expect(wrapper.findAll('thead th')).toHaveLength(4)
    expect(wrapper.text()).not.toContain('报价')
  })

  it('keeps the local day for a multi-day view and never rounds a small price to zero', async () => {
    const period = { ...scope, to: '2024-03-01' }
    const at = '2024-03-01T00:00:00.123456789+08:00'
    const wrapper = render(null)
    await wrapper.setProps({
      scope: period,
      report: { ...period, market: [{ ...point, at, low: 0.00001 }], history: [] }
    })
    expect(wrapper.get('time').text()).toBe('2024-03-01 00:00:00')
    expect(wrapper.get('tbody td').text()).toBe('<0.0001')
  })

  it('ignores out-of-day and extra fields and never displays unavailable prices', async () => {
    const extra = { merchant: 'hidden-label', url: 'hidden-link', notes: 'hidden-note' }
    const report = {
      ...scope, ...extra,
      market: [
        { ...point, ...extra },
        { ...point, at: '2024-03-01T00:00:00+08:00', low: 999 },
        { ...point, at: '2024-02-29T00:00:00+08:00hidden-time' }
      ],
      history: [{ ...quote, ...extra, available: false, price: 888 }]
    }
    const wrapper = render(report)
    expect(wrapper.findAll('tbody tr')).toHaveLength(1)
    expect(wrapper.html()).not.toMatch(/hidden-|999|888/)
    expect(wrapper.get('tbody td').text()).toBe('不可用')
    // @ts-expect-error Exercise an invalid category received at runtime.
    await wrapper.setProps({ scope: { ...scope, product: 'hidden-product' } })
    expect(wrapper.get('[role=status]').text()).toContain('无效')
    expect(wrapper.html()).not.toContain('hidden-')
    await wrapper.setProps({ scope: { ...scope, to: '2024-02-30' } })
    expect(wrapper.get('[role=status]').text()).toContain('无效')
  })
})
