import { Component, type ErrorInfo, type ReactNode } from 'react'

/** Send a crash to the server log (docker compose logs api | grep "client error"), so phone-only crashes can be seen. */
export function reportError(message: string, stack = '') {
  try {
    const body = JSON.stringify({ message: message.slice(0, 1000), stack: stack.slice(0, 4000), url: location.pathname })
    if (!navigator.sendBeacon?.('/api/client-errors', new Blob([body], { type: 'application/json' }))) {
      fetch('/api/client-errors', { method: 'POST', body, headers: { 'Content-Type': 'application/json' }, keepalive: true }).catch(() => {})
    }
  } catch {
    /* reporting must never throw */
  }
}

let listening = false
/** Errors outside React rendering (event handlers, promises) are reported too. */
export function reportGlobalErrors() {
  if (listening) return
  listening = true
  window.addEventListener('error', (e) => reportError(e.message || 'error', e.error?.stack))
  window.addEventListener('unhandledrejection', (e) => {
    const r = e.reason
    reportError(`Unhandled: ${r?.message ?? String(r)}`, r?.stack)
  })
}

/** Shows what went wrong instead of an empty (black in dark mode) page, with a way back. */
export default class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    reportError(error.message, `${error.stack ?? ''}\nComponent stack:${info.componentStack ?? ''}`)
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children
    return (
      <div className="card mx-auto mt-6 grid max-w-lg gap-3 p-4">
        <h2 className="font-medium">Something went wrong on this page</h2>
        <p className="text-sm text-muted">It was reported to the server. Reloading usually fixes it; if it keeps happening, the message below says what broke.</p>
        <pre className="overflow-x-auto whitespace-pre-wrap rounded-xl bg-surface-2 p-3 text-xs">{error.message}</pre>
        <div className="flex gap-2">
          <button type="button" className="btn-primary" onClick={() => location.reload()}>Reload</button>
          <a href="/" className="btn-ghost">Go to Jobs</a>
        </div>
      </div>
    )
  }
}
