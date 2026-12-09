// Push notifications, loaded into the app's service worker (vite.config.ts → workbox.importScripts).
// The server sends JSON: { title, body, url, tag }. Tapping the notification opens that page in the app.

self.addEventListener('push', (event) => {
  let data = {}
  try {
    data = event.data ? event.data.json() : {}
  } catch {
    data = { body: event.data ? event.data.text() : '' }
  }
  event.waitUntil(
    self.registration.showNotification(data.title || 'JobHunter', {
      body: data.body || '',
      icon: '/icon-192.png',
      badge: '/icon-192.png',
      tag: data.tag || undefined,
      data: { url: data.url || '/' },
    }),
  )
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const url = new URL(event.notification.data?.url || '/', self.location.origin).href
  event.waitUntil(
    (async () => {
      const open = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      const app = open.find((c) => new URL(c.url).origin === self.location.origin)
      if (app) {
        await app.focus()
        return app.navigate(url)
      }
      return self.clients.openWindow(url)
    })(),
  )
})
