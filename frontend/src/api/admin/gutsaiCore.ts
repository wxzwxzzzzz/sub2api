import { apiClient } from '../client'

export interface GutsAiCoreStatus {
  profile: 'core'
  version: string
  update: {
    state: 'not_configured'
    enabled: false
    reason: 'controller_not_connected'
  }
  scheduler: {
    enabled: boolean
    evaluated: number
    changed: number
  }
}

export class CoreProfileMismatch extends Error {}

export async function getCoreStatus(signal: AbortSignal): Promise<GutsAiCoreStatus> {
  const { data } = await apiClient.get<GutsAiCoreStatus>('/admin/gutsai-core/status', {
    signal,
    headers: { 'Cache-Control': 'no-store' }
  })
  if (data?.profile !== 'core') {
    throw new CoreProfileMismatch('Expected a Core server')
  }
  return data
}
