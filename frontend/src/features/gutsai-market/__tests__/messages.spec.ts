import { describe, expect, it } from 'vitest'
import { marketProducts } from '../market'
import { marketMessages } from '../messages'

describe('market locale completeness', () => {
  it('keeps both local dictionaries complete and translated', () => {
    const { zh, en } = marketMessages
    expect(Object.keys(en).sort()).toEqual(Object.keys(zh).sort())
    for (const key of Object.keys(zh) as (keyof typeof zh)[]) {
      expect(zh[key], key).toMatch(/\p{Script=Han}/u)
      expect(en[key], key).toMatch(/[a-z]/i)
      expect(en[key], key).not.toMatch(/\p{Script=Han}/u)
    }
  })

  it('has distinct localized names for all ten product categories', () => {
    const products = Object.values(marketProducts)
    expect(products).toHaveLength(10)
    for (const locale of ['zh', 'en'] as const) {
      const names = products.map(product => product[locale].trim())
      expect(new Set(names).size).toBe(products.length)
      for (const name of names) {
        expect(name).not.toBe('')
        expect(/\p{Script=Han}/u.test(name)).toBe(locale === 'zh')
      }
    }
  })
})
