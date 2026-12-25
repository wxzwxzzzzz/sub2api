import { apiClient } from '@/api/client'

const phases = [
  'checking', 'preparing', 'switching', 'verifying', 'draining', 'rolling_back',
  'retiring', 'blocked', 'failed', 'succeeded', 'rolled_back', 'paused'
] as const
const reasons = [
  'unconfirmed', 'interrupted', 'identity_or_route_changed', 'resource_gate',
  'migration_gate', 'writer_gate', 'rollback_gate', 'not_ready', 'active_work',
  'action_rejected', 'reconciled'
] as const
const actions = ['prepare', 'promote', 'revert', 'retire_blue', 'retire_green'] as const
const scenarios = ['success', 'rollback', 'not-ready'] as const
export const counters = ['http', 'sse', 'ws', 'queued', 'settling', 'async'] as const

export interface RehearsalReport {
  mode: 'rehearsal'
  enabled: false
  scenario: typeof scenarios[number]
  request_id: string
  current_version: string
  candidate_version: string
  last_confirmed_version: string
  state: typeof phases[number]
  reason: '' | typeof reasons[number]
  pending?: typeof actions[number]
  terminal: boolean
  remaining: { known: boolean } & Record<typeof counters[number], number>
  updated_at: string
}

export type Snapshot =
  | { state: 'ready'; report: RehearsalReport }
  | { state: 'not_configured' | 'invalid' | 'denied' | 'unavailable'; report: null }

const reportFields = [
  'mode', 'enabled', 'scenario', 'request_id', 'current_version', 'candidate_version',
  'last_confirmed_version', 'state', 'reason', 'pending', 'terminal', 'remaining', 'updated_at'
]

function onlyFields(value: unknown, fields: string[]): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).every(key => fields.includes(key))
}

function validTime(value: unknown): boolean {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|\+00:00)$/.test(value)) return false
  const date = new Date(value)
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 19) === value.slice(0, 19)
}

// Accept only a CLI status projection. In particular, never render a run's steps or raw errors.
function isReport(value: unknown): value is RehearsalReport {
  if (!onlyFields(value, reportFields) || value.mode !== 'rehearsal' || value.enabled !== false) return false
  const { state, reason, pending, remaining, last_confirmed_version: confirmed } = value
  if (typeof state !== 'string' || !phases.some(key => key === state) ||
      value.terminal !== ['blocked', 'failed', 'succeeded', 'rolled_back'].includes(state) ||
      !scenarios.some(key => key === value.scenario) ||
      (reason !== '' && !reasons.some(key => key === reason)) ||
      (pending !== undefined && (value.terminal || !actions.some(key => key === pending)))) return false

  if (typeof value.request_id !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(value.request_id) ||
      value.current_version !== 'demo-v1' || value.candidate_version !== `demo-v2-${value.scenario}` ||
      (confirmed !== '' && confirmed !== value.current_version && confirmed !== value.candidate_version) ||
      !validTime(value.updated_at)) return false

  if (!onlyFields(remaining, ['known', ...counters]) || typeof remaining.known !== 'boolean' ||
      !counters.every(key => {
        const count = remaining[key]
        return typeof count === 'number' && Number.isSafeInteger(count) && count >= 0 && (remaining.known || count === 0)
      })) return false

  if (state === 'succeeded' || state === 'rolled_back') {
    const success = state === 'succeeded'
    return value.scenario === (success ? 'success' : 'rollback') &&
      confirmed === (success ? value.candidate_version : value.current_version) &&
      (reason === '' || reason === 'reconciled') && remaining.known && counters.every(key => remaining[key] === 0)
  }
  return true
}

export async function getSnapshot(signal: AbortSignal): Promise<Snapshot> {
  try {
    const { data } = await apiClient.get<unknown>('/admin/gutsai-core/rehearsal', {
      signal,
      headers: { 'Cache-Control': 'no-store' }
    })
    if (onlyFields(data, ['state', 'report'])) {
      if (data.state === 'ready' && isReport(data.report)) return { state: 'ready', report: data.report }
      if (data.state === 'not_configured' && data.report === null) return { state: 'not_configured', report: null }
    }
    return { state: 'invalid', report: null }
  } catch (error) {
    const status = (error as { status?: number } | null)?.status
    if (status === 401 || status === 403) return { state: 'denied', report: null }
    return { state: status === 413 ? 'invalid' : 'unavailable', report: null }
  }
}
