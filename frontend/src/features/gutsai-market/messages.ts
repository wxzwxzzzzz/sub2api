import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

const zh = {
  title: '采购行情',
  subtitle: '按产品展示当日最近一次采样。展开产品查看当天的价格变化。',
  date: '采样日期',
  product: '产品',
  time: '采样时间',
  low: '最低价',
  median: '中位价',
  shops: '有效商家',
  loading: '正在读取离线行情…',
  not_configured: '行情数据未接入',
  empty: '已接入的文件中暂无行情记录',
  invalid: '行情文件不可用，请联系运维检查数据。',
  failed: '行情读取失败，请稍后重试。',
  heading: '行情概览',
  quote: '报价',
  unavailable: '不可用',
  noSamples: '所选日期内暂无行情',
  invalidScope: '产品或日期无效'
}

const en = {
  title: 'Market overview',
  subtitle: 'Latest sample for each product on the selected day. Expand a product for its price history.',
  date: 'Sample date',
  product: 'Product',
  time: 'Sample time',
  low: 'Low',
  median: 'Median',
  shops: 'Priced shops',
  loading: 'Loading offline market data…',
  not_configured: 'No market data source configured',
  empty: 'The configured file contains no samples',
  invalid: 'The market file is unavailable. Ask an operator to check the data.',
  failed: 'Unable to load market data. Try again later.',
  heading: 'Market overview',
  quote: 'Quote',
  unavailable: 'Unavailable',
  noSamples: 'No samples for these dates',
  invalidScope: 'Invalid product or dates'
} satisfies Record<keyof typeof zh, string>

export const marketMessages = { zh, en }

// Share only the active locale with the application, not its message namespace.
export function useMarketLabels() {
  const { locale } = useI18n({ useScope: 'global' })
  const language = computed(() => locale.value.startsWith('zh') ? 'zh' : 'en')
  const labels = computed(() => marketMessages[language.value])
  return { language, labels }
}
