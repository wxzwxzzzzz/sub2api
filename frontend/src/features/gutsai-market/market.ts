// Public category IDs are exact matches, not search terms or vendor slugs.
export const marketProducts = {
  'chatgpt-plus': { kind: 'account', zh: 'Plus 未接码成品', en: 'Plus unverified account' },
  'chatgpt-plus-recharge': { kind: 'recharge', zh: 'Plus 代充', en: 'Plus top-up' },
  'chatgpt-pro-5x': { kind: 'recharge', zh: 'Pro 100 代充', en: 'Pro 100 top-up' },
  'chatgpt-pro-20x': { kind: 'recharge', zh: 'Pro 200 代充', en: 'Pro 200 top-up' },
  'chatgpt-pro-5x-account': { kind: 'account', zh: 'Pro 100 成品', en: 'Pro 100 account' },
  'chatgpt-pro-20x-account': { kind: 'account', zh: 'Pro 200 成品', en: 'Pro 200 account' },
  'gemini-pro-account': { kind: 'gemini', zh: 'Gemini Pro 成品', en: 'Gemini Pro account' },
  'gemini-ultra-5x-account': { kind: 'gemini', zh: 'Gemini 5× 成品', en: 'Gemini 5× account' },
  'gemini-ultra-20x-account': { kind: 'gemini', zh: 'Gemini 20× 成品', en: 'Gemini 20× account' },
  'openai-phone-verification': { kind: 'phone', zh: 'OpenAI 接码', en: 'OpenAI SMS' }
} as const

export type MarketProduct = keyof typeof marketProducts

export interface MarketScope {
  readonly product: MarketProduct
  readonly from: string
  readonly to: string
}

interface Sample {
  readonly at: string
  readonly interval_minutes: number
  readonly stock: number | null
}

export interface PricePoint extends Sample {
  readonly price: number | null
  readonly currency: 'CNY'
  readonly available: boolean
}

export interface MarketPoint extends Sample {
  readonly samples: number
  readonly shops: number
  readonly low: number | null
  readonly median: number | null
  readonly stock_samples: number
  readonly up: number
  readonly down: number
  readonly flat: number
}

export interface MarketReport extends MarketScope {
  readonly history: readonly PricePoint[]
  readonly market: readonly MarketPoint[]
}

export function isDay(value: string): boolean {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return false
  const date = new Date(value + 'T00:00:00Z')
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value
}

// Build emits canonical timestamps in UTC+08:00. Never shift a sample to
// another business day using the viewer's browser timezone.
const sampleTime = /^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,9})?\+08:00$/

export function inWindow(at: string, scope: MarketScope): boolean {
  if (typeof at !== 'string' || !sampleTime.test(at)) return false
  const day = at.slice(0, 10)
  return isDay(day) && day >= scope.from && day <= scope.to
}

const amount = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 })

function price(value: number | null): string {
  if (value === null || !Number.isFinite(value) || value <= 0) return '—'
  return value < 0.0001 ? '<0.0001' : amount.format(value)
}

export function displayPoint(point: MarketPoint, singleDay: boolean, quote?: PricePoint) {
  return {
    at: point.at,
    time: point.at.slice(singleDay ? 11 : 0, 19).replace('T', ' '),
    quote: quote?.available === true ? price(quote.price) : '—',
    unavailable: quote?.available === false,
    low: price(point.low),
    median: price(point.median),
    shops: Number.isSafeInteger(point.shops) && point.shops >= 0 ? point.shops : '—'
  }
}

// The parent owns the active scope. Never show a previous report while it
// changes. Join only exact timestamps; no carry-forward or nearest quote.
export function displayMarket(scope: MarketScope, report: MarketReport | null) {
  if (!Object.prototype.hasOwnProperty.call(marketProducts, scope.product) ||
      !isDay(scope.from) || !isDay(scope.to) || scope.from > scope.to) return null
  const product = marketProducts[scope.product]
  if (!report || report.product !== scope.product || report.from !== scope.from || report.to !== scope.to) {
    return { product, rows: [], hasHistory: false }
  }

  const quotes = new Map<string, PricePoint>()
  for (const quote of report.history) {
    if (quote.currency === 'CNY' && inWindow(quote.at, scope)) quotes.set(quote.at, quote)
  }

  const rows = report.market
    .filter(point => inWindow(point.at, scope))
    .map(point => displayPoint(point, scope.from === scope.to, quotes.get(point.at)))
  return { product, rows: rows.reverse(), hasHistory: quotes.size > 0 }
}
