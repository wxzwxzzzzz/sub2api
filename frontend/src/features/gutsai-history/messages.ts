import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

const zh = {
  title: '历史查询',
  overview: '返回运行概览',
  scope: '只读归档',
  description: '双来源记录只列一次。金额保留原币种和精度，查询不影响余额。',
  source: '记录来源',
  sources: { all: '全部来源', legacy: '旧站', lite: 'Lite' },
  kind: '记录类型',
  kinds: { all: '全部', usage: '用量', payment: '支付' },
  time: '时间',
  model: '模型',
  input: '输入',
  output: '输出',
  read: '缓存读取',
  write: '缓存写入',
  amount: '原币金额',
  status: '状态',
  statuses: {
    PENDING: '待支付', PAID: '已支付', RECHARGING: '充值中', COMPLETED: '已完成',
    EXPIRED: '已过期', CANCELLED: '已取消', FAILED: '失败', REFUND_REQUESTED: '已申请退款',
    REFUNDING: '退款中', REFUND_PENDING: '待退款', PARTIALLY_REFUNDED: '部分退款',
    REFUNDED: '已退款', REFUND_FAILED: '退款失败'
  },
  emptyPage: '当前页已无记录。',
  firstPage: '返回第一页',
  size: '每页条数',
  previous: '上一页',
  next: '下一页',
  records: '条记录',
  pagination: '历史记录分页',
  refresh: '刷新',
  retry: '重新读取',
  loading: '正在读取历史记录…',
  not_configured: '历史归档尚未接入。',
  invalid: '历史归档校验失败，请检查归档数据。',
  failed: '暂时无法读取历史记录，请稍后重试。',
  empty: '归档中暂无记录。',
  filteredEmpty: '没有符合筛选条件的记录。',
  clear: '重置筛选'
}

type Labels = {
  [K in keyof typeof zh]: typeof zh[K] extends string ? string : Record<keyof typeof zh[K], string>
}

const en: Labels = {
  title: 'History',
  overview: 'Back to overview',
  scope: 'Read-only archive',
  description: 'Events from both sources appear once. Amounts keep their original currency and precision. Viewing history does not affect balances.',
  source: 'Source',
  sources: { all: 'All sources', legacy: 'Legacy', lite: 'Lite' },
  kind: 'Record type',
  kinds: { all: 'All', usage: 'Usage', payment: 'Payments' },
  time: 'Time',
  model: 'Model',
  input: 'Input',
  output: 'Output',
  read: 'Cache read',
  write: 'Cache write',
  amount: 'Original amount',
  status: 'Status',
  statuses: {
    PENDING: 'Pending', PAID: 'Paid', RECHARGING: 'Recharging', COMPLETED: 'Completed',
    EXPIRED: 'Expired', CANCELLED: 'Cancelled', FAILED: 'Failed', REFUND_REQUESTED: 'Refund requested',
    REFUNDING: 'Refunding', REFUND_PENDING: 'Refund pending', PARTIALLY_REFUNDED: 'Partially refunded',
    REFUNDED: 'Refunded', REFUND_FAILED: 'Refund failed'
  },
  emptyPage: 'This page has no records.',
  firstPage: 'Back to first page',
  size: 'Rows per page',
  previous: 'Previous',
  next: 'Next',
  records: 'records',
  pagination: 'History pagination',
  refresh: 'Refresh',
  retry: 'Try again',
  loading: 'Loading history…',
  not_configured: 'No history archive is connected.',
  invalid: 'Archive validation failed. Check the archived data.',
  failed: 'History is temporarily unavailable. Please try again.',
  empty: 'No archived records yet.',
  filteredEmpty: 'No records match these filters.',
  clear: 'Reset filters'
}

export const historyMessages = { zh, en }

export function useHistoryLabels() {
  const { locale } = useI18n({ useScope: 'global' })
  return computed(() => historyMessages[locale.value.startsWith('zh') ? 'zh' : 'en'])
}
