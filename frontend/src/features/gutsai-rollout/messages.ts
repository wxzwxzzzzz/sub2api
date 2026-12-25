import type { counters, RehearsalReport } from './snapshot'

interface Labels {
  phase: Record<RehearsalReport['state'], string>
  scenario: Record<RehearsalReport['scenario'], string>
  reason: Record<Exclude<RehearsalReport['reason'], ''>, string>
  action: Record<NonNullable<RehearsalReport['pending']>, string>
  activity: Record<typeof counters[number], string>
}

const zh = {
  title: '更新演练',
  scope: '只读合成快照，真实更新已禁用。',
  refresh: '刷新快照',
  loading: '正在读取演练快照…',
  not_configured: '尚未配置演练快照。请联系运维人员提供只读快照。',
  invalid: '演练快照无效或超出限制。请联系运维人员核对报告。',
  denied: '无权读取演练快照。',
  unavailable: '暂时无法读取演练快照，请稍后刷新。',
  unverified: '尚未核实',
  pending: '待核实操作',
  current: '演练起始版本',
  candidate: '候选版本',
  confirmed: '上次确认接单版本',
  remaining: '待退役实例的未完成活动',
  overlap: '各项计数可能重叠。',
  id: '演练编号',
  captured: '快照时间',
  phase: {
    checking: '正在检查前提条件', preparing: '正在准备候选实例',
    switching: '正在模拟切换', verifying: '正在验证切换结果',
    draining: '正在排空', rolling_back: '正在演练回退',
    retiring: '正在模拟退役', blocked: '演练受阻', failed: '演练失败',
    succeeded: '演练通过', rolled_back: '已演练回退', paused: '演练已暂停'
  },
  scenario: { success: '正常切换场景', rollback: '回退场景', 'not-ready': '候选实例未就绪场景' },
  reason: {
    unconfirmed: '结果尚未核实。', interrupted: '演练中断，需核实状态。',
    identity_or_route_changed: '实例或接单路由发生变化。', resource_gate: '可用资源不足。',
    migration_gate: '迁移条件未满足。', writer_gate: '无法确认唯一写入实例及其代次。',
    rollback_gate: '备份或回退条件未满足。', not_ready: '实例尚未就绪。',
    active_work: '仍有活动未结束。', action_rejected: '操作被拒绝。', reconciled: '已核实演练结果。'
  },
  action: {
    prepare: '准备候选实例', promote: '切换接单实例', revert: '恢复原实例接单',
    retire_blue: '退役蓝端', retire_green: '退役绿端'
  },
  activity: { http: 'HTTP', sse: 'SSE', ws: 'WS', queued: '队列', settling: '结算', async: '异步任务' }
} satisfies Labels & Record<string, unknown>

const en: typeof zh = {
  title: 'Update rehearsal',
  scope: 'Read-only synthetic data. Live updates are disabled.',
  refresh: 'Refresh snapshot',
  loading: 'Reading rehearsal snapshot…',
  not_configured: 'No rehearsal snapshot configured. Ask operations to provide a read-only snapshot.',
  invalid: 'The snapshot is invalid or too large. Ask operations to check the report.',
  denied: 'You do not have permission to read this snapshot.',
  unavailable: 'Could not read the rehearsal snapshot. Refresh to try again.',
  unverified: 'Not verified',
  pending: 'Unconfirmed action',
  current: 'Starting version',
  candidate: 'Candidate version',
  confirmed: 'Last confirmed serving version',
  remaining: 'Outstanding work on the retiring instance',
  overlap: 'Counts may overlap.',
  id: 'Rehearsal ID',
  captured: 'Snapshot time',
  phase: {
    checking: 'Checking prerequisites', preparing: 'Preparing candidate',
    switching: 'Simulating switchover', verifying: 'Verifying switchover',
    draining: 'Draining outstanding work', rolling_back: 'Simulating rollback',
    retiring: 'Simulating retirement', blocked: 'Rehearsal blocked', failed: 'Rehearsal failed',
    succeeded: 'Rehearsal passed', rolled_back: 'Rollback simulated', paused: 'Rehearsal paused'
  },
  scenario: { success: 'Standard switchover', rollback: 'Rollback scenario', 'not-ready': 'Candidate not ready' },
  reason: {
    unconfirmed: 'Outcome not yet verified.', interrupted: 'Rehearsal interrupted. Verification required.',
    identity_or_route_changed: 'Instance or routing changed.', resource_gate: 'Insufficient resources.',
    migration_gate: 'Migration requirements unmet.', writer_gate: 'Single writer or epoch not verified.',
    rollback_gate: 'Backup or rollback requirements unmet.', not_ready: 'Instance not ready.',
    active_work: 'Work is still in progress.', action_rejected: 'Action rejected.', reconciled: 'Rehearsal outcome verified.'
  },
  action: {
    prepare: 'Prepare candidate', promote: 'Switch serving instance', revert: 'Restore original routing',
    retire_blue: 'Retire blue', retire_green: 'Retire green'
  },
  activity: { http: 'HTTP', sse: 'SSE', ws: 'WS', queued: 'Queued', settling: 'Settling', async: 'Async tasks' }
}

export const rehearsalMessages = { zh, en }
