import { apiClient } from '@/api/client'
import { inWindow, isDay, marketProducts, type MarketReport } from './market'

export interface MarketSnapshot {
  readonly state: 'ready' | 'not_configured' | 'invalid' | 'empty'
  readonly reports: readonly MarketReport[]
}

// Accept only daily, aggregate-only reports. In particular, a quote series
// must never appear on the admin summary, even on a mismatched backend.
export async function getMarketSnapshot(signal: AbortSignal): Promise<MarketSnapshot> {
  const { data } = await apiClient.get<MarketSnapshot>('/admin/gutsai-core/market', {
    signal,
    headers: { 'Cache-Control': 'no-store' }
  })
  const error = new Error('Invalid market snapshot')
  if (!Array.isArray(data?.reports)) throw error
  if (data.state !== 'ready') {
    if (data.reports.length || !['not_configured', 'invalid', 'empty'].includes(data.state)) throw error
    return data
  }

  const seen = new Set<string>()
  if (!data.reports.length) throw error
  for (const report of data.reports) {
    if (typeof report?.product !== 'string' || !Object.prototype.hasOwnProperty.call(marketProducts, report.product) ||
        !isDay(report.from) || report.from !== report.to ||
        !Array.isArray(report.history) || report.history.length !== 0 ||
        !Array.isArray(report.market) || !report.market.length) throw error
    const key = report.product + ':' + report.from
    if (seen.has(key)) throw error
    seen.add(key)
    for (const point of report.market) {
      if (!inWindow(point?.at, report)) throw error
    }
  }
  return data
}
