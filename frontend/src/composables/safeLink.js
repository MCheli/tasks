/**
 * The href for an item's link, or '' when the link isn't a web address.
 *
 * A link is free text ("a PR, repo or URL"), written by agents as well as by Mark, so only
 * http(s) URLs become clickable; anything else is shown as plain text.
 */
export function safeHref(link) {
  if (typeof link !== 'string') return ''
  let url
  try {
    url = new URL(link.trim())
  } catch {
    return ''
  }
  return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : ''
}
