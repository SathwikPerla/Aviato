/**
 * Thin typed-ish wrapper over the Aviato API.
 *
 * Every call carries an abort timeout — a hung fetch used to leave the
 * dashboard spinning forever with no way to tell whether the backend was
 * down or merely slow.
 */

export const BASE = import.meta.env.VITE_API_BASE || 'http://localhost:8000'

const DEFAULT_TIMEOUT_MS = 15000

export class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function req(path, { timeout = DEFAULT_TIMEOUT_MS, ...options } = {}) {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), timeout)

  try {
    const res = await fetch(`${BASE}${path}`, {
      ...options,
      signal: controller.signal,
    })

    if (!res.ok) {
      let detail = `${res.status} ${res.statusText}`
      try {
        const body = await res.json()
        if (body?.detail) {
          detail =
            typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
        }
      } catch {
        // non-JSON error body; keep the status line
      }
      throw new ApiError(detail, res.status)
    }

    return await res.json()
  } catch (err) {
    if (err.name === 'AbortError') {
      throw new ApiError(`Request to ${path} timed out after ${timeout}ms`, 0)
    }
    if (err instanceof ApiError) throw err
    throw new ApiError(`Cannot reach the Aviato API at ${BASE} — is it running?`, 0)
  } finally {
    clearTimeout(timer)
  }
}

const json = (body) => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
})

export const api = {
  // Meta
  getHealth: () => req('/health', { timeout: 5000 }),
  getConfig: () => req('/config', { timeout: 5000 }),

  // Batches
  previewBatch: (size) => req(`/batch/preview?size=${size}`),
  ingestRazorpay: (limit) => req(`/ingest/razorpay?limit=${limit}`, { timeout: 30000 }),
  runBatch: (size) => req(`/batch/run?size=${size}`, { method: 'POST', timeout: 600000 }),
  getHistory: () => req('/batch/history'),
  getBatch: (id) => req(`/batch/${encodeURIComponent(id)}`, { timeout: 30000 }),

  // Analytics
  getOverview: () => req('/analytics/overview'),
  getClassAnalytics: () => req('/analytics/by-class'),
  getStrategyAnalytics: () => req('/analytics/by-strategy'),
  // Did contacting customers help? Treated vs held-out control group.
  getLift: () => req('/analytics/lift'),
  // How payments were diagnosed (rules / AI / fallback) and the fix mix.
  getDiagnosis: () => req('/analytics/diagnosis'),
  // Every customer email Aviato sent or drafted (dry run).
  getOutbox: (limit = 20, batchId) =>
    req(`/outbox?limit=${limit}${batchId ? `&batch_id=${encodeURIComponent(batchId)}` : ''}`),
  // The merchant's weekly failure note: GET is free, POST asks Claude.
  getInsights: (days = 7) => req(`/insights/report?days=${days}`),
  writeInsightsNote: (days = 7) =>
    req(`/insights/note?days=${days}`, { method: 'POST', timeout: 60000 }),

  // Escalation queue
  getEscalated: () => req('/escalated'),
  resolveEscalation: (paymentId, note) =>
    req(`/escalated/${encodeURIComponent(paymentId)}/resolve`, json({ note })),

  // Deferred retries
  getSchedulerQueue: () => req('/scheduler/queue'),
  triggerScheduler: () => req('/dev/scheduler/run-now', { method: 'POST', timeout: 120000 }),

  // Audit
  getAudit: (paymentId, limit = 50) =>
    req(`/audit?payment_id=${encodeURIComponent(paymentId)}&limit=${limit}`),
  auditExportUrl: (batchId) =>
    `${BASE}/audit/export?batch_id=${encodeURIComponent(batchId)}`,

  // Dev
  simulateCapture: (paymentId) =>
    req(`/dev/simulate-capture/${encodeURIComponent(paymentId)}`, { method: 'POST' }),
}
