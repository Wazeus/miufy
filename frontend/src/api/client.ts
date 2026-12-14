const API_BASE = `${import.meta.env.BASE_URL.replace(/\/$/, '')}/api`

export class ApiError extends Error {
  status: number
  detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.status = status
    this.detail = detail
  }
}

let onUnauthorized: (() => void) | null = null

export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn
}

export async function apiRequest<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const url = `${API_BASE}${path.startsWith('/') ? path : `/${path}`}`
  const headers = new Headers(options.headers || {})
  if (!(options.body instanceof FormData) && options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const res = await fetch(url, {
    ...options,
    headers,
    credentials: 'include',
  })

  if (res.status === 401 && onUnauthorized && !path.startsWith('/auth/')) {
    onUnauthorized()
  }

  if (!res.ok) {
    let detail = res.statusText || 'Request failed'
    try {
      const errData = await res.json()
      if (errData?.detail) detail = String(errData.detail)
    } catch {
      // ignore json parse failure
    }
    throw new ApiError(res.status, detail)
  }

  if (res.status === 204) {
    return undefined as T
  }
  return (await res.json()) as T
}

export async function apiDownload(
  path: string,
  options: RequestInit = {},
): Promise<{ blob: Blob; filename: string }> {
  const url = `${API_BASE}${path.startsWith('/') ? path : `/${path}`}`
  const headers = new Headers(options.headers || {})
  if (!(options.body instanceof FormData) && options.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const res = await fetch(url, {
    ...options,
    headers,
    credentials: 'include',
  })

  if (res.status === 401 && onUnauthorized && !path.startsWith('/auth/')) {
    onUnauthorized()
  }

  if (!res.ok) {
    let detail = res.statusText || 'Request failed'
    try {
      const errData = await res.json()
      if (errData?.detail) detail = String(errData.detail)
    } catch {
      // ignore json parse failure
    }
    throw new ApiError(res.status, detail)
  }

  const disp = res.headers.get('Content-Disposition') || ''
  const match = disp.match(/filename="?([^";]+)"?/i)
  const filename = match ? match[1] : 'download.txt'
  const blob = await res.blob()
  return { blob, filename }
}

export function coverUrl(trackId: string, bust?: number): string {
  const suffix = bust ? `?v=${bust}` : ''
  return `${API_BASE}/tracks/${trackId}/cover${suffix}`
}

export function createEventStream(): EventSource {
  return new EventSource(`${API_BASE}/events`, { withCredentials: true })
}
