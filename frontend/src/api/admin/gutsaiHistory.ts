import { apiClient } from '../client'

export const pageSizes = [10, 20, 50] as const
export const sources = ['all', 'legacy', 'lite'] as const
export const kinds = ['all', 'usage', 'payment'] as const
export const historyStatuses = [
  'PENDING', 'PAID', 'RECHARGING', 'COMPLETED', 'EXPIRED', 'CANCELLED', 'FAILED',
  'REFUND_REQUESTED', 'REFUNDING', 'REFUND_PENDING', 'PARTIALLY_REFUNDED', 'REFUNDED', 'REFUND_FAILED'
] as const

type HistorySource = Exclude<typeof sources[number], 'all'>
type HistoryKind = Exclude<typeof kinds[number], 'all'>
type HistoryStatus = typeof historyStatuses[number]
type PageSize = typeof pageSizes[number]

export interface HistoryQuery {
  page: number
  page_size: PageSize
  source: typeof sources[number]
  kind: typeof kinds[number]
}

export interface HistoryItem {
  kind: HistoryKind
  at: string
  sources: HistorySource[]
  model: string
  input: string
  output: string
  cache_read: string
  cache_write: string
  amount: string
  currency: '' | 'CNY' | 'USD'
  status: '' | HistoryStatus
}

export interface HistoryPage {
  state: 'ready' | 'not_configured' | 'invalid'
  scope: 'archive_only'
  page: number
  page_size: HistoryQuery['page_size']
  total: number
  items: HistoryItem[]
}

export class InvalidArchive extends Error {}

const pageFields = new Set(['scope', 'state', 'page', 'page_size', 'total', 'items'])
const itemFields = new Set([
  'kind', 'at', 'sources', 'model', 'input', 'output', 'cache_read', 'cache_write',
  'amount', 'currency', 'status'
])

// Keep this projection aligned with the archive decoder. Never format IDs as model names.
const modelLabel = /^[A-Za-z][A-Za-z0-9_-]*([./:][A-Za-z0-9_-]+)*$/
const opaqueValue = /(^|[./:])(sk[-_]|bearer[-_]|resp_|sess[-_]|user[-_]|acct[-_]|key[-_])|[0-9a-f]{32,}|[a-z0-9]{40,}/i
const utcTime = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|\+00:00)$/
const decimal = /^[+-]?(0|[1-9]\d*)(\.\d+)?$/

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function hasOnlyFields(value: Record<string, unknown>, fields: Set<string>) {
  return Object.keys(value).every(field => fields.has(field))
}

function isHistorySource(value: unknown): value is HistorySource {
  return value === 'legacy' || value === 'lite'
}

function isHistoryKind(value: unknown): value is HistoryKind {
  return value === 'usage' || value === 'payment'
}

function isHistoryStatus(value: unknown): value is HistoryStatus {
  return typeof value === 'string' && historyStatuses.includes(value as HistoryStatus)
}

function isPageSize(value: unknown): value is PageSize {
  return typeof value === 'number' && pageSizes.includes(value as PageSize)
}

function isSafeInteger(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value)
}

function isHistoryQuery(value: unknown): value is HistoryQuery {
  if (!isRecord(value)) return false
  return isSafeInteger(value.page) && value.page >= 1 &&
    isPageSize(value.page_size) && sources.includes(value.source as HistoryQuery['source']) &&
    kinds.includes(value.kind as HistoryQuery['kind'])
}

function validTime(at: unknown) {
  if (typeof at !== 'string' || !utcTime.test(at)) return false
  const instant = new Date(at)
  return Number.isFinite(instant.getTime()) && instant.toISOString().slice(0, 19) === at.slice(0, 19)
}

function validSources(value: unknown): value is HistorySource[] {
  return Array.isArray(value) && (
    (value.length === 1 && isHistorySource(value[0])) ||
    (value.length === 2 && value[0] === 'legacy' && value[1] === 'lite')
  )
}

function validItem(value: unknown, query: HistoryQuery): value is HistoryItem {
  if (!isRecord(value) || !hasOnlyFields(value, itemFields)) return false
  if (!isHistoryKind(value.kind) || (query.kind !== 'all' && value.kind !== query.kind)) return false
  if (!validSources(value.sources) || (query.source !== 'all' && !value.sources.includes(query.source))) return false
  if (!validTime(value.at)) return false
  if (typeof value.model !== 'string' || value.model.length > 100 ||
      (value.model !== '' && (!modelLabel.test(value.model) || opaqueValue.test(value.model)))) return false
  if (typeof value.status !== 'string' || (value.status !== '' && !isHistoryStatus(value.status))) return false
  if (typeof value.currency !== 'string' ||
      (value.currency !== '' && value.currency !== 'USD' && value.currency !== 'CNY')) return false
  if (typeof value.amount !== 'string' ||
      (value.amount !== '' && (!value.currency || !decimal.test(value.amount)))) return false
  const counts = [value.input, value.output, value.cache_read, value.cache_write]
  return counts.every(count => count === '' ||
    (value.kind === 'usage' && typeof count === 'string' && /^(0|[1-9]\d*)$/.test(count)))
}

function validPage(value: unknown, query: HistoryQuery): value is HistoryPage {
  if (!isRecord(value) || !hasOnlyFields(value, pageFields) || value.scope !== 'archive_only' ||
      !['ready', 'not_configured', 'invalid'].includes(value.state as string) ||
      !isSafeInteger(value.page) || value.page !== query.page ||
      !isPageSize(value.page_size) || value.page_size !== query.page_size ||
      !isSafeInteger(value.total) || value.total < 0 || !Array.isArray(value.items)) {
    return false
  }
  if (value.state !== 'ready') return value.items.length === 0 && value.total === 0
  return value.items.length <= value.page_size && value.items.length <= value.total &&
    value.items.every(item => validItem(item, query))
}

export async function getHistory(query: HistoryQuery, signal: AbortSignal): Promise<HistoryPage> {
  if (!isHistoryQuery(query)) {
    throw new Error('Invalid history filters')
  }
  const { page, page_size, source, kind } = query

  const { data } = await apiClient.get<unknown>('/admin/gutsai-core/history', {
    params: { page, page_size, source, kind },
    headers: { 'Cache-Control': 'no-store' },
    signal
  })
  if (!validPage(data, query)) throw new InvalidArchive()
  return data
}
