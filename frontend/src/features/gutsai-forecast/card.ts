import { openAIPlanTypeLabel } from '@/utils/planType'

/** Display metadata only. Normalize expiry to UTC; never pass the account or its credentials. */
export interface ForecastMeter {
  platform: string
  type: string
  is_shadow: boolean
  window_minutes?: number | null
  plan_type?: string | null
  subscription_expires_at?: string | null
}

/** JSON from forecast.Predict. Times are UTC RFC3339; null means unknown. */
export interface WeeklyCard {
  actual: {
    observed_at: string
    week_used_pct: number
    reset_at: string
  } | null
  daily_used_pct: number | null
  forecast: {
    projected_week_pct: number
    projected_month_pct: number
    exhaust_at: string | null
    sufficient: boolean
  } | null
  samples: number
}

const hour = 3_600_000
const week = 7 * 24 * hour
const beijingDay = (ms: number) => Math.floor((ms + 8 * hour) / (24 * hour))
const nonnegative = (n: unknown): n is number => typeof n === 'number' && Number.isFinite(n) && n >= 0

// Accept Go's UTC output including fractional seconds, not a browser-local
// timestamp or a calendar date silently normalized by Date.parse.
function utcMillis(value: unknown): number {
  if (typeof value !== 'string' || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z$/.test(value)) return NaN
  const ms = Date.parse(value)
  return Number.isFinite(ms) && new Date(ms).toISOString().slice(0, 19) === value.slice(0, 19) ? ms : NaN
}

function validForecast(card: WeeklyCard, now: number, reset: number) {
  const p = card.forecast
  const actual = card.actual
  if (!p || !actual || card.samples < 4 || !nonnegative(p.projected_week_pct) ||
      !nonnegative(p.projected_month_pct) || typeof p.sufficient !== 'boolean') return null
  if (p.exhaust_at !== null) {
    const crossing = utcMillis(p.exhaust_at)
    if (!(now < crossing && crossing < reset) || p.sufficient || actual.week_used_pct === 100 ||
        p.projected_week_pct === 0 || p.projected_month_pct === 0) return null
  }
  if (p.sufficient && (reset - now > week || p.projected_week_pct >= 100 - actual.week_used_pct)) return null
  return p
}

// Presentation guards only: no browser-side rate, ETA or balance calculation.
// A bad forecast must not suppress an independently valid provider reading.
export function displayCard(meter: ForecastMeter, card: WeeklyCard | null | undefined, now: number) {
  const primary = meter.platform === 'openai' && meter.type === 'oauth' && meter.is_shadow === false
  const supported = primary && (meter.window_minutes == null || meter.window_minutes === 10080)
  const plan = primary && typeof meter.plan_type === 'string' ? openAIPlanTypeLabel(meter.plan_type) : ''
  const expiry = primary && Number.isFinite(utcMillis(meter.subscription_expires_at)) ? meter.subscription_expires_at : null
  const base = { supported, plan, expiry, actual: null, daily: null, forecast: null }
  if (!supported || !card?.actual || !Number.isFinite(now) || !Number.isInteger(card.samples) || card.samples < 1) return base

  const actual = card.actual
  const observed = utcMillis(actual.observed_at)
  const reset = utcMillis(actual.reset_at)
  if (!nonnegative(actual.week_used_pct) || actual.week_used_pct > 100 ||
      !(observed <= now && now < reset) || now - observed >= 2 * hour || reset - observed > week + 5 * 60_000) return base

  const daily = card.samples >= 2 && nonnegative(card.daily_used_pct) && beijingDay(observed) === beijingDay(now)
    ? card.daily_used_pct : null
  return { supported, plan, expiry, actual, daily, forecast: validForecast(card, now, reset) }
}
