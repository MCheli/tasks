import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  LOOP_WINDOW_MS,
  MIN_GAP_MS,
  claimReload,
  createUpdateChecker,
  entryScript,
  fetchLiveEntry,
  isSafeToReload,
} from '@/composables/updateCheck'

const page = (entry) =>
  `<!DOCTYPE html><html><head><script type="module" crossorigin src="${entry}"></script></head><body></body></html>`

function memoryStorage() {
  const data = new Map()
  return {
    getItem: (k) => (data.has(k) ? data.get(k) : null),
    setItem: (k, v) => data.set(k, String(v)),
  }
}

function setLoaded(entry) {
  document.head.innerHTML = `<script type="module" crossorigin src="${entry}"></script>`
}

beforeEach(() => {
  document.head.innerHTML = ''
  document.body.innerHTML = ''
})

describe('entryScript', () => {
  it('finds the hashed module entry and ignores dev and unrelated scripts', () => {
    const doc = new DOMParser().parseFromString(page('/assets/index-abc.js'), 'text/html')
    expect(entryScript(doc)).toBe('/assets/index-abc.js')
    expect(entryScript(new DOMParser().parseFromString(page('/src/main.js'), 'text/html'))).toBe(
      null
    )
    expect(entryScript(new DOMParser().parseFromString('<p>Sign in</p>', 'text/html'))).toBe(null)
  })
})

describe('isSafeToReload', () => {
  it('is safe on a page with untouched fields and nothing focused', () => {
    document.body.innerHTML = '<input type="text"><textarea></textarea><button>Go</button>'
    expect(isSafeToReload(document)).toBe(true)
  })

  it('is not safe while a text field has focus, even an empty one', () => {
    document.body.innerHTML = '<input type="text">'
    document.querySelector('input').focus()
    expect(isSafeToReload(document)).toBe(false)
  })

  it('is safe with a button focused', () => {
    document.body.innerHTML = '<button>Go</button>'
    document.querySelector('button').focus()
    expect(isSafeToReload(document)).toBe(true)
  })

  it('is not safe with typed text, an open editor, a changed checkbox or select', () => {
    document.body.innerHTML = '<input type="text">'
    document.querySelector('input').value = 'Buy milk'
    expect(isSafeToReload(document)).toBe(false)

    document.body.innerHTML = '<textarea></textarea>'
    document.querySelector('textarea').value = 'note'
    expect(isSafeToReload(document)).toBe(false)

    document.body.innerHTML = '<input type="checkbox">'
    document.querySelector('input').checked = true
    expect(isSafeToReload(document)).toBe(false)

    document.body.innerHTML = '<select><option>a</option><option>b</option></select>'
    document.querySelector('select').selectedIndex = 1
    expect(isSafeToReload(document)).toBe(false)
  })

  it('is not safe with a dialog, sheet or data-unsaved element open', () => {
    for (const html of [
      '<dialog open>x</dialog>',
      '<div role="dialog">x</div>',
      '<div aria-modal="true">x</div>',
      '<div data-unsaved>key shown once</div>',
    ]) {
      document.body.innerHTML = html
      expect(isSafeToReload(document), html).toBe(false)
    }
  })
})

describe('claimReload', () => {
  it('allows one reload per build per minute', () => {
    const storage = memoryStorage()
    expect(claimReload('/assets/b.js', storage, 1_000)).toBe(true)
    expect(claimReload('/assets/b.js', storage, 1_000 + LOOP_WINDOW_MS - 1)).toBe(false)
    expect(claimReload('/assets/c.js', storage, 2_000)).toBe(true)
    expect(claimReload('/assets/c.js', storage, 2_000 + LOOP_WINDOW_MS)).toBe(true)
  })

  it('refuses without working storage, so it can never loop', () => {
    expect(claimReload('/assets/b.js', null)).toBe(false)
    const broken = {
      getItem: () => {
        throw new Error('blocked')
      },
      setItem: () => {},
    }
    expect(claimReload('/assets/b.js', broken)).toBe(false)
  })
})

describe('fetchLiveEntry', () => {
  const res = (status, body, extra = {}) => ({
    status,
    redirected: false,
    text: async () => body,
    ...extra,
  })

  it('reads the entry script from a 200 page', async () => {
    const fetchImpl = vi.fn(async () => res(200, page('/assets/index-new.js')))
    expect(await fetchLiveEntry(fetchImpl)).toBe('/assets/index-new.js')
    expect(fetchImpl).toHaveBeenCalledWith(
      '/',
      expect.objectContaining({ cache: 'no-store', redirect: 'manual' })
    )
  })

  it('ignores errors, redirects and pages without a build marker', async () => {
    expect(await fetchLiveEntry(async () => res(502, 'Bad gateway'))).toBe(null)
    expect(await fetchLiveEntry(async () => res(0, '', { type: 'opaqueredirect' }))).toBe(null)
    expect(
      await fetchLiveEntry(async () => res(200, page('/assets/x.js'), { redirected: true }))
    ).toBe(null)
    expect(await fetchLiveEntry(async () => res(200, '<p>Sign in</p>'))).toBe(null)
  })
})

describe('createUpdateChecker', () => {
  let now
  beforeEach(() => {
    now = 1_000_000
    vi.spyOn(Date, 'now').mockImplementation(() => now)
    setLoaded('/assets/index-old.js')
  })
  afterEach(() => vi.restoreAllMocks())

  function make(live) {
    const reload = vi.fn()
    const onPending = vi.fn()
    const fetchEntry = vi.fn(async () => (typeof live === 'function' ? live() : live))
    const checker = createUpdateChecker({
      win: window,
      doc: document,
      storage: memoryStorage(),
      fetchEntry,
      reload,
      onPending,
    })
    return { checker, reload, onPending, fetchEntry }
  }

  it('does nothing when the live build is the one loaded', async () => {
    const { checker, reload, onPending } = make('/assets/index-old.js')
    await checker.check()
    expect(reload).not.toHaveBeenCalled()
    expect(onPending).not.toHaveBeenCalled()
  })

  it('does nothing when the live page has no build marker or the fetch fails', async () => {
    const a = make(null)
    await a.checker.check()
    const b = make(() => {
      throw new TypeError('offline')
    })
    await b.checker.check()
    expect(a.reload).not.toHaveBeenCalled()
    expect(b.reload).not.toHaveBeenCalled()
    expect(a.onPending).not.toHaveBeenCalled()
    expect(b.onPending).not.toHaveBeenCalled()
  })

  it('reloads at once for a newer build when nothing is in progress', async () => {
    const { checker, reload, onPending } = make('/assets/index-new.js')
    await checker.check()
    expect(reload).toHaveBeenCalledTimes(1)
    expect(onPending).not.toHaveBeenCalled()
  })

  it('shows the banner while a form is dirty, then reloads at the next safe check', async () => {
    document.body.innerHTML = '<input type="text">'
    document.querySelector('input').value = 'half-typed task'
    const { checker, reload, onPending, fetchEntry } = make('/assets/index-new.js')
    await checker.check()
    expect(reload).not.toHaveBeenCalled()
    expect(onPending).toHaveBeenCalledWith('/assets/index-new.js')

    await checker.check() // still dirty: no reload, and no new fetch needed
    expect(reload).not.toHaveBeenCalled()

    document.body.innerHTML = ''
    await checker.check()
    expect(reload).toHaveBeenCalledTimes(1)
    expect(fetchEntry).toHaveBeenCalledTimes(1)
  })

  it('checks at most once per 30 seconds', async () => {
    const { checker, fetchEntry } = make('/assets/index-old.js')
    await checker.check()
    now += MIN_GAP_MS - 1
    await checker.check()
    expect(fetchEntry).toHaveBeenCalledTimes(1)
    now += 1
    await checker.check()
    expect(fetchEntry).toHaveBeenCalledTimes(2)
  })

  it('does not check while hidden or in a dev build without a hashed entry', async () => {
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    const a = make('/assets/index-new.js')
    await a.checker.check()
    expect(a.fetchEntry).not.toHaveBeenCalled()
    hidden.mockRestore()

    setLoaded('/src/main.js')
    const b = make('/assets/index-new.js')
    await b.checker.check()
    expect(b.fetchEntry).not.toHaveBeenCalled()
  })

  it('checks when the page becomes visible, is restored from cache or regains focus', async () => {
    const { checker, fetchEntry } = make('/assets/index-old.js')
    checker.start()
    try {
      document.dispatchEvent(new Event('visibilitychange'))
      now += MIN_GAP_MS
      window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: false })) // fresh load
      window.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }))
      now += MIN_GAP_MS
      window.dispatchEvent(new Event('focus'))
      await Promise.resolve()
      expect(fetchEntry).toHaveBeenCalledTimes(3)
    } finally {
      checker.stop()
    }
  })

  it('does not reload while printing', async () => {
    const { checker, reload, onPending } = make('/assets/index-new.js')
    checker.start()
    try {
      window.dispatchEvent(new Event('beforeprint'))
      await checker.check()
      expect(reload).not.toHaveBeenCalled()
      expect(onPending).toHaveBeenCalled()
      window.dispatchEvent(new Event('afterprint'))
      await checker.check()
      expect(reload).toHaveBeenCalledTimes(1)
    } finally {
      checker.stop()
    }
  })
})
