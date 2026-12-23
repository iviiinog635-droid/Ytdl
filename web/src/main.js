import { createClient } from '@supabase/supabase-js'
import { videoId } from './youtube.js'

const supabase = createClient(import.meta.env.VITE_SUPABASE_URL, import.meta.env.VITE_SUPABASE_PUBLISHABLE_KEY)
const $ = (id) => document.getElementById(id)
const ACTIVE = ['queued', 'downloading', 'processing', 'uploading']
const REMOVABLE = ['error', 'canceled', 'expired']
const STATUS = {
  queued: 'En cola',
  downloading: 'Descargando',
  processing: 'Convirtiendo',
  uploading: 'Subiendo',
  done: 'Listo',
  error: 'Falló',
  canceled: 'Cancelado',
  expired: 'Expirado',
}
const FORMAT = { mp4_1080: '1080p', mp4_720: '720p', mp4_480: '480p', m4a: 'M4A', mp3: 'MP3' }

const jobs = new Map()
let userId = null
let channel = null
let timer = null

function notice(text = '') {
  $('notice').textContent = text
  $('notice').hidden = !text
}

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props)
  node.append(...children.filter(Boolean))
  return node
}

function details(job) {
  const parts = [FORMAT[job.format]]
  if (job.duration_seconds) {
    const h = Math.floor(job.duration_seconds / 3600)
    const m = Math.floor(job.duration_seconds / 60) % 60
    const s = String(job.duration_seconds % 60).padStart(2, '0')
    parts.push(h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`)
  }
  if (job.size_bytes) parts.push(`${(job.size_bytes / 1024 ** 2).toFixed(1)} MB`)
  if (job.status === 'done') {
    const when = new Date(job.expires_at).toLocaleString('es', { dateStyle: 'short', timeStyle: 'short' })
    parts.push(`disponible hasta ${when}`)
  }
  return parts.join(' · ')
}

function statusText(job) {
  if (job.cancel_requested && ACTIVE.includes(job.status)) return 'Cancelando'
  if (['downloading', 'uploading'].includes(job.status)) return `${STATUS[job.status]} ${job.progress}%`
  return STATUS[job.status]
}

function row(job) {
  const name = job.title || job.video_id
  const active = ACTIVE.includes(job.status)
  let action = null
  if (job.status === 'done') action = el('a', { className: 'button', href: job.download_url, textContent: 'Guardar' })
  else if (active && !job.cancel_requested) {
    action = el('button', { type: 'button', className: 'quiet', textContent: 'Cancelar', onclick: () => cancel(job.id) })
  } else if (REMOVABLE.includes(job.status)) {
    action = el('button', { type: 'button', className: 'quiet', textContent: 'Quitar', onclick: () => remove(job.id) })
  }
  action?.setAttribute('aria-label', `${action.textContent}: ${name}`)
  const bar = ['downloading', 'uploading'].includes(job.status) && el('progress', { max: 100, value: job.progress })
  bar && bar.setAttribute('aria-label', `Progreso de ${name}`)
  return el(
    'li',
    { className: job.status },
    el('img', { src: `https://i.ytimg.com/vi/${job.video_id}/mqdefault.jpg`, alt: '', width: 128, height: 72, loading: 'lazy' }),
    el(
      'div',
      { className: 'info' },
      el('strong', { textContent: name }),
      el('span', { className: 'meta', textContent: details(job) }),
      el('span', { className: 'status', textContent: statusText(job) }),
      bar,
      job.error && el('span', { className: 'fail', textContent: job.error }),
    ),
    action,
  )
}

const rendered = new Map()

function render() {
  const list = [...jobs.values()].sort((a, b) => b.created_at.localeCompare(a.created_at))
  $('empty').hidden = list.length > 0
  for (const [id, item] of rendered) {
    if (!jobs.has(id)) {
      item.node.remove()
      rendered.delete(id)
    }
  }
  list.forEach((job, index) => {
    const key = JSON.stringify(job, (name, value) => (name === 'heartbeat_at' ? undefined : value))
    let item = rendered.get(job.id)
    if (!item || item.key !== key) {
      const node = row(job)
      const focused = item?.node.contains(document.activeElement)
      item?.node.replaceWith(node)
      item = { key, node }
      rendered.set(job.id, item)
      if (focused) node.querySelector('a, button')?.focus()
    }
    if ($('jobs').children[index] !== item.node) $('jobs').insertBefore(item.node, $('jobs').children[index] ?? null)
  })
}

async function refresh() {
  const [list, workers] = await Promise.all([
    supabase.from('ytdl_jobs').select('*').order('created_at', { ascending: false }).limit(50),
    supabase.from('ytdl_workers').select('last_seen').order('last_seen', { ascending: false }).limit(1),
  ])
  if (list.error) return notice('No se pudo cargar el historial. Revisa tu conexión.')
  jobs.clear()
  for (const job of list.data) jobs.set(job.id, job)
  render()
  const seen = workers.data?.[0]?.last_seen
  const online = seen && Date.now() - new Date(seen).getTime() < 90_000
  $('worker').textContent = online ? 'Worker conectado' : 'Worker desconectado'
  $('worker').classList.toggle('on', Boolean(online))
}

async function cancel(id) {
  const { error } = await supabase.rpc('ytdl_cancel_job', { p_id: id })
  if (error) return notice('No se pudo cancelar. Inténtalo de nuevo.')
  refresh()
}

async function remove(id) {
  const { error } = await supabase.from('ytdl_jobs').delete().eq('id', id)
  if (error) return notice('No se pudo quitar. Inténtalo de nuevo.')
  refresh()
}

function stop() {
  clearInterval(timer)
  if (channel) supabase.removeChannel(channel)
  channel = null
  jobs.clear()
  render()
}

async function start() {
  const { data, error } = await supabase.from('ytdl_members').select('user_id').maybeSingle()
  notice(error ? 'No se pudo comprobar tu acceso.' : data ? '' : 'Tu cuenta no tiene acceso. Agrégala a ytdl_members.')
  channel = supabase
    .channel('ytdl-jobs')
    .on('postgres_changes', { event: '*', schema: 'public', table: 'ytdl_jobs' }, ({ eventType, new: job }) => {
      if (eventType === 'DELETE') return refresh()
      jobs.set(job.id, job)
      render()
    })
    .subscribe()
  timer = setInterval(() => document.hidden || refresh(), 10_000)
  refresh()
}

function session(user) {
  const next = user?.id ?? null
  $('login').hidden = Boolean(next)
  $('app').hidden = !next
  $('account').hidden = !next
  if (next === userId) return
  stop()
  userId = next
  if (next) start()
}

$('login').addEventListener('submit', async (event) => {
  event.preventDefault()
  notice()
  const form = event.target
  const button = form.querySelector('button')
  button.disabled = true
  const { error } = await supabase.auth.signInWithPassword({ email: form.email.value, password: form.password.value })
  button.disabled = false
  if (error) notice(error.code === 'invalid_credentials' ? 'Correo o contraseña incorrectos.' : 'No se pudo entrar. Inténtalo de nuevo.')
  else form.reset()
})

$('logout').addEventListener('click', () => supabase.auth.signOut({ scope: 'local' }))

$('create').addEventListener('submit', async (event) => {
  event.preventDefault()
  notice()
  const form = event.target
  const id = videoId(form.url.value)
  if (!id) return notice('Ese enlace no es de un video de YouTube. Las listas no se admiten.')
  const button = form.querySelector('button')
  button.disabled = true
  const { error } = await supabase
    .from('ytdl_jobs')
    .insert({ video_id: id, format: form.format.value, rights_confirmed: form.rights.checked })
  button.disabled = false
  if (error) {
    if (error.message.includes('ytdl_queue_full')) return notice('Ya tienes 5 descargas en curso. Espera a que termine una.')
    if (error.code === '42501') return notice('Tu cuenta no tiene permiso para crear descargas.')
    return notice('No se pudo crear la descarga. Inténtalo de nuevo.')
  }
  form.url.value = ''
  form.rights.checked = false
  refresh()
})

supabase.auth.onAuthStateChange((_event, current) => setTimeout(() => session(current?.user), 0))
