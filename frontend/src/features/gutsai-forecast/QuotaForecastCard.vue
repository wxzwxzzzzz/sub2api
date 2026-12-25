<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { displayCard, type ForecastMeter, type WeeklyCard } from './card'

const { meter, card, now } = defineProps<{
  meter: ForecastMeter
  card?: WeeklyCard | null
  /** Epoch milliseconds from the parent view's shared clock. */
  now: number
}>()

const { t: forecastText, locale } = useI18n({
  useScope: 'local',
  messages: {
    zh: {
      title: '周额度', plan: '套餐', expires: '订阅到期', actual: '上游已用', exhausted: '已耗尽',
      reset: '上游重置', today: '今日观测消耗', eta: '预计耗尽', sufficient: '重置前预计够用',
      horizon: '预测消耗（7 天 / 30 天）', unknown: '未知', unsupported: '不支持周额度预测',
      units: '消耗按周额度百分点计，100 点为一周额度。30 天预测不是月上限。',
      zone: '北京时间'
    },
    en: {
      title: 'Weekly quota', plan: 'Plan', expires: 'Subscription expires', actual: 'Reported usage', exhausted: 'Exhausted',
      reset: 'Reported reset', today: 'Observed today', eta: 'Estimated exhaustion', sufficient: 'Expected to last until reset',
      horizon: 'Forecast (7 / 30 days)', unknown: 'Unknown', unsupported: 'Weekly forecast not supported',
      units: 'Demand in weekly quota points. 100 points is one week’s quota. The 30-day forecast is not a monthly cap.',
      zone: 'Beijing time'
    }
  }
})

const view = computed(() => displayCard(meter, card, now))
const dates = computed(() => new Intl.DateTimeFormat(locale.value, {
  timeZone: 'Asia/Shanghai', month: 'short', day: 'numeric', year: 'numeric',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
}))
const numbers = computed(() => new Intl.NumberFormat(locale.value, { maximumFractionDigits: 2 }))
const time = (at: string) => dates.value.format(Date.parse(at))
const points = (n: number) => n > 0 && n < 0.01 ? '<0.01' : numbers.value.format(n)
const usage = computed(() => {
  if (!view.value.actual) return forecastText('unknown')
  const used = view.value.actual.week_used_pct
  if (used > 99.99 && used < 100) return '>99.99%'
  return points(used) + '%'
})
</script>

<template>
  <section class="min-w-0 space-y-2 text-xs text-gray-600 dark:text-gray-300" :aria-label="forecastText('title')">
    <header class="row font-medium text-gray-900 dark:text-white">
      <span>{{ forecastText('title') }}</span>
      <span v-if="view.plan || view.supported">{{ forecastText('plan') }} {{ view.plan || forecastText('unknown') }}</span>
    </header>
    <p v-if="!view.supported">{{ forecastText('unsupported') }}</p>
    <template v-else>
      <dl class="space-y-1 tabular-nums">
        <div v-if="view.expiry" class="row">
          <dt>{{ forecastText('expires') }}</dt>
          <dd><time :datetime="view.expiry">{{ time(view.expiry) }}</time></dd>
        </div>
        <div class="row">
          <dt>{{ forecastText('actual') }}</dt>
          <dd class="font-semibold text-gray-900 dark:text-white">
            <span v-if="view.actual?.week_used_pct === 100" class="text-rose-700 dark:text-rose-300">{{ forecastText('exhausted') }}</span>
            {{ usage }}
          </dd>
        </div>
        <div v-if="view.actual" class="row">
          <dt>{{ forecastText('reset') }}</dt>
          <dd><time :datetime="view.actual.reset_at">{{ time(view.actual.reset_at) }}</time></dd>
        </div>
        <div class="row">
          <dt>{{ forecastText('today') }}</dt>
          <dd>{{ view.daily === null ? forecastText('unknown') : points(view.daily) }}</dd>
        </div>
      </dl>
      <dl class="space-y-1 border-t border-dashed border-gray-200 pt-2 tabular-nums dark:border-dark-600">
        <div v-if="view.actual?.week_used_pct !== 100" class="row">
          <dt>{{ forecastText('eta') }}</dt>
          <dd>
            <time v-if="view.forecast?.exhaust_at" :datetime="view.forecast.exhaust_at"
              class="font-medium text-amber-700 dark:text-amber-300">{{ time(view.forecast.exhaust_at) }}</time>
            <span v-else>{{ view.forecast?.sufficient ? forecastText('sufficient') : forecastText('unknown') }}</span>
          </dd>
        </div>
        <div class="row">
          <dt>{{ forecastText('horizon') }}</dt>
          <dd v-if="view.forecast">
            {{ points(view.forecast.projected_week_pct) }} / {{ points(view.forecast.projected_month_pct) }}
          </dd>
          <dd v-else>{{ forecastText('unknown') }}</dd>
        </div>
      </dl>
      <p v-if="view.actual || view.expiry" class="text-[11px] leading-4 text-gray-500 dark:text-gray-400">
        {{ forecastText('zone') }}<template v-if="view.forecast || view.daily !== null"> · {{ forecastText('units') }}</template>
      </p>
    </template>
  </section>
</template>

<style scoped>
.row {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  align-items: baseline;
  column-gap: 0.75rem;
  overflow-wrap: anywhere;
}
</style>
