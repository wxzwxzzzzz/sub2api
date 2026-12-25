import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { describe, expect, it } from 'vitest'
import QuotaForecastCard from '../QuotaForecastCard.vue'
import { displayCard, type ForecastMeter, type WeeklyCard } from '../card'

const now = Date.parse('2025-02-10T08:00:00Z')
const meter: ForecastMeter = { platform: 'openai', type: 'oauth', is_shadow: false, plan_type: 'pro' }
// Same synthetic contract as the Go card test.
const actual = { observed_at: '2025-02-10T08:00:00Z', week_used_pct: 76, reset_at: '2025-02-12T08:00:00Z' }
const forecast = {
  projected_week_pct: 336, projected_month_pct: 1440,
  exhaust_at: '2025-02-10T20:00:00Z', sufficient: false
}
const card: WeeklyCard = { actual, daily_used_pct: 32, forecast, samples: 4 }

function render(data: WeeklyCard | null = card, locale = 'zh') {
  return mount(QuotaForecastCard, {
    props: { meter, now, card: data },
    global: { plugins: [createI18n({ legacy: false, locale, messages: {} })] }
  })
}

describe('weekly quota card', () => {
  it.each([
    {
      locale: 'zh',
      labels: ['周额度', '套餐', '订阅到期', '上游已用', '上游重置', '今日观测消耗', '预计耗尽',
        '预测消耗（7 天 / 30 天）', '北京时间', '30 天预测不是月上限。'],
      unknown: '未知', exhausted: '已耗尽', sufficient: '重置前预计够用', unsupported: '不支持周额度预测'
    },
    {
      locale: 'en',
      labels: ['Weekly quota', 'Plan', 'Subscription expires', 'Reported usage', 'Reported reset',
        'Observed today', 'Estimated exhaustion', 'Forecast (7 / 30 days)', 'Beijing time',
        'The 30-day forecast is not a monthly cap.'],
      unknown: 'Unknown', exhausted: 'Exhausted', sufficient: 'Expected to last until reset',
      unsupported: 'Weekly forecast not supported'
    }
  ])('renders all local messages in $locale with an empty global catalog', async (copy) => {
    const wrapper = render(card, copy.locale)
    await wrapper.setProps({ meter: { ...meter, subscription_expires_at: '2025-03-01T00:00:00Z' } })
    for (const label of copy.labels) expect(wrapper.text()).toContain(label)
    await wrapper.setProps({ card: null })
    expect(wrapper.text()).toContain(copy.unknown)
    await wrapper.setProps({ card: { ...card, actual: { ...actual, week_used_pct: 100 }, forecast: null } })
    expect(wrapper.text()).toContain(copy.exhausted)
    const low = { projected_week_pct: 7, projected_month_pct: 30, exhaust_at: null, sufficient: true }
    await wrapper.setProps({ card: { ...card, forecast: low } })
    expect(wrapper.text()).toContain(copy.sufficient)
    await wrapper.setProps({ meter: { ...meter, is_shadow: true } })
    expect(wrapper.text()).toContain(copy.unsupported)
  })

  it('separates reported usage, observed consumption and predicted demand in Beijing time', () => {
    const wrapper = render()
    const [readings, prediction] = wrapper.findAll('dl')
    expect(readings.text()).toMatch(/上游已用\s*76%/)
    expect(readings.text()).toContain('今日观测消耗32')
    expect(readings.get('time').attributes('datetime')).toBe(actual.reset_at)
    expect(prediction.text()).toContain('336 / 1,440')
    expect(prediction.get('time').attributes('datetime')).toBe(forecast.exhaust_at)
    expect(prediction.get('time').text()).toContain('04:00')
    expect(wrapper.text()).toContain('北京时间')
    expect(wrapper.text()).toContain('30 天预测不是月上限')
  })

  it('uses the upstream plan labels without inferring a plan from usage', async () => {
    const wrapper = render(null)
    for (const [sku, label] of [['pro_lite', 'Pro 100'], ['chatgptpro', 'Pro 200'], ['promax', 'Pro 500'], ['team', 'Business']]) {
      await wrapper.setProps({ meter: { ...meter, plan_type: sku } })
      expect(wrapper.text()).toContain(label)
    }
    await wrapper.setProps({ card, meter: { ...meter, plan_type: 'unrecognized' } })
    expect(wrapper.text()).toContain('套餐 未知')
    expect(wrapper.text()).not.toContain('unrecognized')
  })

  it('keeps subscription expiry separate from quota reset and forecast expiry', async () => {
    const wrapper = render()
    const expiry = '2025-04-10T08:00:00Z'
    const soon = { ...forecast, exhaust_at: '2025-02-10T08:30:00Z' }
    await wrapper.setProps({ meter: { ...meter, subscription_expires_at: expiry }, card: { ...card, forecast: soon } })
    expect(wrapper.findAll('time').map(el => el.attributes('datetime'))).toEqual([expiry, actual.reset_at, soon.exhaust_at])
    await wrapper.setProps({ now: Date.parse(soon.exhaust_at) })
    expect(wrapper.findAll('time').map(el => el.attributes('datetime'))).toEqual([expiry, actual.reset_at])
    expect(wrapper.text()).toContain('预计耗尽未知')
    expect(wrapper.text()).not.toContain('已耗尽')
  })

  it('shows unknown for insufficient samples, not zero, exhaustion or a guessed time', async () => {
    const wrapper = render(null)
    expect(wrapper.text()).toMatch(/上游已用\s*未知/)
    expect(wrapper.text()).not.toContain('0%')
    await wrapper.setProps({ card: { ...card, samples: 1, daily_used_pct: null, forecast: null } })
    expect(wrapper.text()).toContain('76%')
    expect(wrapper.text()).toContain('今日观测消耗未知')
    expect(wrapper.text()).toContain('预计耗尽未知')
    expect(wrapper.findAll('time')).toHaveLength(1)
    await wrapper.setProps({ card: { ...card, samples: 2, actual: { ...actual, week_used_pct: 0 }, daily_used_pct: 0 } })
    expect(wrapper.text()).toMatch(/上游已用\s*0%/)
    expect(wrapper.text()).toContain('今日观测消耗0')
    expect(wrapper.text()).toContain('预计耗尽未知')
  })

  it('only reports exhaustion for an actual 100%, and only reports sufficiency from the server', async () => {
    const wrapper = render(card, 'en')
    const low = { ...forecast, projected_week_pct: 7, projected_month_pct: 30, exhaust_at: null }
    await wrapper.setProps({ card: { ...card, forecast: low } })
    expect(wrapper.text()).toContain('Estimated exhaustionUnknown')
    await wrapper.setProps({ card: { ...card, forecast: { ...low, sufficient: true } } })
    expect(wrapper.text()).toContain('Expected to last until reset')
    await wrapper.setProps({ card: { ...card, actual: { ...actual, week_used_pct: 99.999 } } })
    expect(wrapper.text()).not.toContain('100%')
    expect(wrapper.text()).not.toContain('Exhausted')
    await wrapper.setProps({ card: { ...card, actual: { ...actual, week_used_pct: 100 }, forecast: null } })
    expect(wrapper.text()).toContain('Exhausted')
    expect(wrapper.text()).not.toContain('Estimated exhaustion')
  })

  it('expires the reading on the parent clock, and clears it for an unsupported meter', async () => {
    const wrapper = render()
    await wrapper.setProps({ now: now + 2 * 3_600_000 })
    expect(wrapper.find('time').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('76%')
    for (const patch of [{ is_shadow: true }, { platform: 'other' }, { type: 'apikey' }, { window_minutes: 300 }]) {
      await wrapper.setProps({ now, meter: { ...meter, ...patch } })
      expect(wrapper.text()).toContain('不支持周额度预测')
      expect(wrapper.find('time').exists()).toBe(false)
      expect(wrapper.text()).not.toContain('76%')
    }
  })

  it('does not convert a bad or elapsed prediction into a fact', () => {
    for (const patch of [
      { exhaust_at: '2025-02-10T07:59:00Z' }, { exhaust_at: actual.reset_at },
      { exhaust_at: '2025-02-10T20:00:00' }, { projected_week_pct: -1 },
      { projected_month_pct: Infinity }, { projected_week_pct: 0 }, { sufficient: true }, { sufficient: true, exhaust_at: null }
    ]) {
      const view = displayCard(meter, { ...card, forecast: { ...forecast, ...patch } }, now)
      expect(view.actual).toEqual(actual)
      expect(view.forecast).toBeNull()
    }
  })

  it('rejects impossible or stale windows, including an expired reset', () => {
    for (const patch of [
      { week_used_pct: -1 }, { week_used_pct: NaN }, { week_used_pct: 101 },
      { observed_at: '2025-02-10T08:01:00Z' }, { reset_at: actual.observed_at },
      { reset_at: '2025-02-10T12:00:00' }, { reset_at: '2025-02-30T08:00:00Z' },
      { reset_at: '2025-02-18T08:00:00Z' }
    ]) {
      const view = displayCard(meter, { ...card, actual: { ...actual, ...patch } }, now)
      expect(view.actual).toBeNull()
      expect(view.daily).toBeNull()
      expect(view.forecast).toBeNull()
    }
  })

  it('drops yesterday’s daily value at Beijing midnight without discarding fresh weekly data', () => {
    const last = { ...actual, observed_at: '2025-02-10T15:59:00.123456789Z' }
    const view = displayCard(meter, { ...card, actual: last }, Date.parse('2025-02-10T16:00:00Z'))
    expect(view.daily).toBeNull()
    expect(view.actual).toEqual(last)
  })
})
