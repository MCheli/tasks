import { describe, expect, it } from 'vitest'
import { safeHref } from '@/composables/safeLink'

describe('safeHref', () => {
  it('keeps http and https links', () => {
    expect(safeHref('https://github.com/MCheli/tasks/pull/1')).toBe(
      'https://github.com/MCheli/tasks/pull/1'
    )
    expect(safeHref(' http://example.com/a ')).toBe('http://example.com/a')
  })

  it('returns nothing for other schemes', () => {
    for (const link of [
      'javascript:alert(1)',
      ' JavaScript:alert(1)',
      'java\tscript:alert(1)',
      'data:text/html,hi',
      'vbscript:x',
      'file:///etc/hosts',
      'mailto:someone@example.com',
    ]) {
      expect(safeHref(link)).toBe('')
    }
  })

  it('returns nothing for text that is not a URL, or no link at all', () => {
    expect(safeHref('MCheli/tasks#12')).toBe('')
    expect(safeHref('//example.com/x')).toBe('')
    expect(safeHref('')).toBe('')
    expect(safeHref(null)).toBe('')
    expect(safeHref(undefined)).toBe('')
  })
})
