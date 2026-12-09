import { onBeforeUnmount, onMounted, ref } from 'vue'

/**
 * A Home Screen web app resumes where it left off instead of reloading, so a deploy can go
 * unseen for days. Whenever the app comes back to the foreground (and every few minutes while it
 * stays there), fetch index.html and compare its hashed entry script with the one this page
 * loaded. When a newer build is live, reload straight away if nothing is in progress; otherwise
 * show a banner and reload at the next moment nothing is.
 */
export const MIN_GAP_MS = 30_000
export const POLL_MS = 5 * 60_000
export const LOOP_WINDOW_MS = 60_000
const RELOAD_KEY = 'tasks:update-reload'

// Elements a reload must not throw away: an open dialog or sheet, or anything a view marks
// with data-unsaved (a key shown only once, a cycle transition half chosen).
const BUSY_SELECTOR = 'dialog[open], [role="dialog"], [aria-modal="true"], [data-unsaved]'
const NOT_TEXT = new Set([
  'button',
  'submit',
  'reset',
  'checkbox',
  'radio',
  'range',
  'color',
  'file',
  'hidden',
])

export function entryScript(doc) {
  const el = doc.querySelector('script[type="module"][src*="/assets/"]')
  return el ? el.getAttribute('src') : null
}

function isTextField(el) {
  if (el.isContentEditable) return true
  if (el.tagName === 'TEXTAREA') return true
  return el.tagName === 'INPUT' && !NOT_TEXT.has(el.type)
}

function isDirty(el) {
  if (el.tagName === 'SELECT') return [...el.options].some((o) => o.selected !== o.defaultSelected)
  if (el.type === 'checkbox' || el.type === 'radio') return el.checked !== el.defaultChecked
  if (NOT_TEXT.has(el.type)) return false
  return el.value !== el.defaultValue
}

/** True when reloading now would lose nothing: no typed text, open editor, dialog or focus. */
export function isSafeToReload(doc) {
  if (doc.querySelector(BUSY_SELECTOR)) return false
  const active = doc.activeElement
  if (active && active !== doc.body && isTextField(active)) return false
  return ![...doc.querySelectorAll('input, textarea, select')].some(isDirty)
}

/**
 * Record a reload for this build, unless one already happened for it within the last minute
 * (then the fresh page didn't get the new build, and reloading again would loop).
 */
export function claimReload(build, storage, now = Date.now()) {
  try {
    const prev = JSON.parse(storage.getItem(RELOAD_KEY) || 'null')
    if (prev && prev.build === build && now - prev.at < LOOP_WINDOW_MS) return false
    storage.setItem(RELOAD_KEY, JSON.stringify({ build, at: now }))
    return true
  } catch {
    // No sessionStorage, so no loop guard: leave it to the banner.
    return false
  }
}

/** The entry script of the live index.html, or null for anything that isn't a plain 200 page. */
export async function fetchLiveEntry(fetchImpl = fetch) {
  // redirect: 'manual' turns a bounce to a sign-in page into an opaque response we ignore.
  const res = await fetchImpl('/', {
    cache: 'no-store',
    credentials: 'same-origin',
    redirect: 'manual',
  })
  if (res.status !== 200 || res.redirected) return null
  const html = await res.text()
  return entryScript(new DOMParser().parseFromString(html, 'text/html'))
}

export function createUpdateChecker({ win, doc, storage, fetchEntry, reload, onPending }) {
  const loaded = entryScript(doc)
  let last = -Infinity
  let pending = null
  let printing = false

  function tryApply() {
    if (!pending || printing || doc.visibilityState !== 'visible' || !isSafeToReload(doc))
      return false
    if (!claimReload(pending, storage)) return false
    reload()
    return true
  }

  async function check() {
    if (!loaded || doc.visibilityState !== 'visible') return
    if (pending) {
      tryApply()
      return
    }
    const now = Date.now()
    if (now - last < MIN_GAP_MS) return
    last = now
    let live
    try {
      live = await fetchEntry()
    } catch {
      return // offline or mid-deploy: try again next time
    }
    if (!live || live === loaded) return
    pending = live
    if (!tryApply()) onPending(live)
  }

  // A fresh load already has the newest page; only a restore from the back/forward cache is stale.
  const onPageShow = (event) => event.persisted && check()
  const onPrint = () => (printing = true)
  const afterPrint = () => (printing = false)
  let timer = null

  return {
    check,
    start() {
      doc.addEventListener('visibilitychange', check)
      win.addEventListener('pageshow', onPageShow)
      win.addEventListener('focus', check)
      win.addEventListener('beforeprint', onPrint)
      win.addEventListener('afterprint', afterPrint)
      timer = win.setInterval(check, POLL_MS)
    },
    stop() {
      doc.removeEventListener('visibilitychange', check)
      win.removeEventListener('pageshow', onPageShow)
      win.removeEventListener('focus', check)
      win.removeEventListener('beforeprint', onPrint)
      win.removeEventListener('afterprint', afterPrint)
      win.clearInterval(timer)
    },
  }
}

export function useUpdateCheck() {
  const updateReady = ref(false)
  let storage = null
  try {
    storage = window.sessionStorage
  } catch {
    // blocked storage: claimReload then falls back to the banner
  }
  const checker = createUpdateChecker({
    win: window,
    doc: document,
    storage,
    fetchEntry: () => fetchLiveEntry(),
    reload: () => window.location.reload(),
    onPending: () => (updateReady.value = true),
  })
  onMounted(() => checker.start())
  onBeforeUnmount(() => checker.stop())
  return { updateReady, reload: () => window.location.reload() }
}
