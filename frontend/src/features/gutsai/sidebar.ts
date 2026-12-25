import type { SearchNavItem } from '@/utils/featureSearch'
import { settingsSearchItems } from '@/utils/settingsSearch'
import type { ModelPlazaMode } from '@/types'

// UI routes for the modules disabled by the Core profile. Team and subscription
// reads are still available. /billing embeds either orders or redemption.
const hiddenRoots = [
  '/register', '/billing', '/purchase', '/payment', '/orders', '/catfk',
  '/redeem', '/affiliate', '/my-sites', '/qqbot', '/lottery',
  '/admin/orders', '/admin/redeem', '/admin/promo-codes', '/admin/affiliates',
  '/admin/collaboration', '/admin/subsites', '/admin/qqbot', '/admin/lottery',
  '/admin/user-recharges'
]

export function coreSidebarBlocked(path: string): boolean {
  const [pathname] = path.split(/[?#]/, 1)
  return hiddenRoots.some(root => pathname === root || pathname.startsWith(root + '/'))
}

// FeatureSearch automatically expands a plain settings link into all tabs.
// Give it a filtered group only when the original menu includes that link.
export function coreSidebarSearch(
  items: SearchNavItem[],
  t: (key: string) => string,
  locale: string,
  plazaMode?: ModelPlazaMode
): SearchNavItem[] {
  return items.map(item => {
    if (item.path !== '/admin/settings' || item.expandOnly) return item
    const children = settingsSearchItems(t, locale, plazaMode)
      .filter(tab => tab.path !== '/admin/settings?tab=payment')
      .map(tab => ({
        ...tab,
        children: tab.children?.filter(section =>
          !section.path.endsWith('#settings-section-registration') &&
          !section.path.endsWith('#settings-section-features-affiliate')
        )
      }))
    return { ...item, expandOnly: true, children }
  })
}
