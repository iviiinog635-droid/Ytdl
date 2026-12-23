const ID = /^[A-Za-z0-9_-]{11}$/
const HOSTS = new Set(['youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'])

export function videoId(input) {
  const text = input.trim()
  if (ID.test(text)) return text
  let url
  try {
    url = new URL(/^https?:\/\//i.test(text) ? text : `https://${text}`)
  } catch {
    return null
  }
  const parts = url.pathname.split('/').filter(Boolean)
  let id = null
  if (url.hostname === 'youtu.be') id = parts[0]
  else if (HOSTS.has(url.hostname)) {
    if (parts[0] === 'watch') id = url.searchParams.get('v')
    else if (['shorts', 'live', 'embed'].includes(parts[0])) id = parts[1]
  }
  return id && ID.test(id) ? id : null
}
