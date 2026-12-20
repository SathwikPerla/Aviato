import { useState, useEffect } from 'react'
import { api } from '../api'
import {
  T,
  STATUS,
  ACTION_META,
  classMeta,
  strategyMeta,
  fixMeta,
  deciderMeta,
  methodColor,
  inr,
  fmtDateTime,
  fmtTime,
  pct,
  shortId,
} from '../theme'
import Mark from '../Mark'


/* ── token-derived helpers ───────────────────────────────────────────────
   Every colour below is a token (or a color-mix of one). Never a literal.  */

/** Translucent wash of a token colour — safe for `var(--…)` inputs. */
const wash = (color, amount = 13) => `color-mix(in srgb, ${color} ${amount}%, transparent)`

/** Hairline ring of a token colour, drawn as an inset shadow. */
const hairline = (color, amount = 32) => `inset 0 0 0 1px ${wash(color, amount)}`

/** The server computes every rate as a percent (0–100). Coerce + clamp only. */
const panel = {
  background: T.surface,
  border: `1px solid ${T.border}`,
  borderRadius: 'var(--radius)',
}

const EYEBROW = 'text-[10.5px] font-semibold uppercase tracking-[0.16em]'

/** Outcome of one payment → a reserved STATUS token plus a word. */
function statusOf(r) {
  if (r.cohort === 'holdout')
    return r.confirmed
      ? { color: STATUS.holdout.color, label: 'Paid on their own' }
      : { color: STATUS.holdout.color, label: STATUS.holdout.label }
  if (r.confirmed) return { color: STATUS.confirmed.color, label: STATUS.confirmed.label }
  if (r.recovered) return { color: STATUS.initiated.color, label: STATUS.initiated.label }
  if (r.strategy === 'blocked' || r.block_reason)
    return { color: STATUS.blocked.color, label: STATUS.blocked.label }
  if (r.strategy === 'escalate_to_merchant')
    return { color: STATUS.queued.color, label: 'Escalated' }
  if (r.strategy === 'write_off') return { color: STATUS.blocked.color, label: 'Written off' }
  return { color: STATUS.failed.color, label: STATUS.failed.label }
}

const decisionColor = (v) => {
  if (v === 'proceed' || v === 'execute') return T.amber
  if (v === 'block' || v === 'blocked' || v === 'skip' || v === 'skipped') return STATUS.blocked.color
  return T.muted
}

const outcomeColor = (v) => {
  if (!v) return T.muted
  if (v === 'confirmed' || v === 'captured') return STATUS.confirmed.color
  if (v === 'success' || v === 'initiated' || v === 'scheduled') return STATUS.initiated.color
  if (v === 'blocked' || v === 'skipped' || v === 'written_off') return STATUS.blocked.color
  if (v === 'failed' || v === 'error' || v === 'not_initiated') return STATUS.failed.color
  return T.muted
}

/* ── primitives ───────────────────────────────────────────────────────── */

/** The Aviato mark: a rising recovery curve breaking into the upper right. */
/* A border rather than an inset shadow: if color-mix ever fails to parse, the
   chip keeps its boundary instead of losing it silently. */
function Chip({ label, color, mono = false }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded px-2 py-0.5 text-[11px] ${
        mono ? 'font-mono' : 'font-medium'
      }`}
      style={{ color: T.text2, background: wash(color), border: `1px solid ${wash(color, 32)}` }}
    >
      <span
        aria-hidden="true"
        className="w-1.5 h-1.5 rounded-full shrink-0"
        style={{ background: color }}
      />
      {label}
    </span>
  )
}

function SimChip() {
  return (
    <span
      className="font-mono text-[9.5px] tracking-[0.08em] px-1 py-px rounded"
      style={{ color: T.muted, background: T.surface2, border: `1px solid ${T.border}` }}
      title="Simulated execution — no live Razorpay call was made"
    >
      SIM
    </span>
  )
}

function Tile({ label, value, sub, accent }) {
  return (
    <div className="relative overflow-hidden px-5 py-4" style={panel}>
      {accent && (
        <span
          aria-hidden="true"
          className="absolute left-0 top-0 bottom-0 w-[2px]"
          style={{ background: accent }}
        />
      )}
      <p className={EYEBROW} style={{ color: T.muted }}>
        {label}
      </p>
      <p
        className="av-tnum mt-1.5 text-[1.85rem] leading-none font-semibold"
        style={{ fontFamily: 'var(--font-display)', color: accent || T.text }}
      >
        {value}
      </p>
      <p className="mt-2 text-[11.5px] leading-snug" style={{ color: T.dim }}>
        {sub}
      </p>
    </div>
  )
}

/** Rate ring — amber stroke on a --surface-2 track, always text-labelled. */
function Ring({ value, color, label, sub }) {
  const v = pct(value)
  const r = 32
  const circ = 2 * Math.PI * r
  const dash = (v / 100) * circ

  return (
    <div className="flex items-center gap-4">
      <div className="relative shrink-0" style={{ width: 84, height: 84 }}>
        <svg width="84" height="84" viewBox="0 0 84 84" aria-hidden="true">
          <circle cx="42" cy="42" r={r} fill="none" stroke={T.surface2} strokeWidth="8" />
          <circle
            cx="42"
            cy="42"
            r={r}
            fill="none"
            stroke={color}
            strokeWidth="8"
            strokeLinecap="round"
            strokeDasharray={`${dash} ${Math.max(circ - dash, 0)}`}
            transform="rotate(-90 42 42)"
            style={{ transition: 'stroke-dasharray 0.9s ease' }}
          />
        </svg>
        <span className="absolute inset-0 flex items-center justify-center">
          <span
            className="av-tnum text-[1.15rem] font-semibold"
            style={{ fontFamily: 'var(--font-display)', color }}
          >
            {v.toFixed(v % 1 === 0 ? 0 : 1)}%
          </span>
        </span>
      </div>
      <div className="min-w-0">
        <p className="text-[13px] font-medium" style={{ color: T.text }}>
          {label}
        </p>
        <p className="mt-0.5 text-[11.5px] leading-snug" style={{ color: T.muted }}>
          {sub}
        </p>
      </div>
    </div>
  )
}

/* ── failure-class breakdown row ──────────────────────────────────────── */

function ClassRow({ row }) {
  const meta = classMeta(row.cls)
  const rate = row.total > 0 ? (row.initiated / row.total) * 100 : 0

  return (
    <div
      className="py-3 first:pt-2 last:pb-2"
      style={{ borderBottom: `1px solid ${T.borderSoft}` }}
    >
      <div className="flex items-baseline gap-3">
        <span
          aria-hidden="true"
          className="w-2 h-2 rounded-full shrink-0 translate-y-[-1px]"
          style={{ background: meta.color }}
        />
        <span className="text-[13px] font-medium" style={{ color: T.text }}>
          {meta.label}
        </span>
        <span
          className="av-tnum font-mono text-[11px] ml-auto shrink-0"
          style={{ color: T.muted }}
        >
          {row.initiated}/{row.total}
        </span>
        <span className="av-tnum font-mono text-[11px] shrink-0" style={{ color: T.text2 }}>
          {inr(row.amount)}
        </span>
      </div>

      {meta.posture && (
        <p className="mt-1 ml-5 text-[11.5px] leading-snug" style={{ color: T.dim }}>
          {meta.posture}
        </p>
      )}

      <div className="mt-2 ml-5 flex items-center gap-3">
        <div
          className="flex-1 h-[6px] rounded-full overflow-hidden"
          style={{ background: T.surface2 }}
        >
          <div
            className="h-full rounded-full"
            style={{
              width: `${Math.min(rate, 100)}%`,
              background: T.amber,
              transition: 'width 0.7s ease',
            }}
          />
        </div>
        <span
          className="av-tnum text-[11.5px] w-16 text-right shrink-0"
          style={{ color: T.text2 }}
        >
          {Math.round(rate)}% acted
        </span>
      </div>
    </div>
  )
}

/* ── audit trail ──────────────────────────────────────────────────────── */

function AuditEvent({ event }) {
  const meta = ACTION_META[event.action] || { label: event.action || 'Event', glyph: '·' }
  const isError = event.action === 'error'
  const isDone = event.action === 'execute_done'

  let d = null
  try {
    d = event.details
      ? typeof event.details === 'string'
        ? JSON.parse(event.details)
        : event.details
      : null
  } catch {
    d = null
  }

  const glyphColor = isError ? STATUS.failed.color : isDone ? T.amber : T.muted

  return (
    <li
      className="flex gap-3 px-4 py-2.5"
      style={{
        borderTop: `1px solid ${T.borderSoft}`,
        background: isError ? wash(STATUS.failed.color, 7) : 'transparent',
      }}
    >
      <span
        aria-hidden="true"
        className="shrink-0 mt-0.5 w-5 h-5 rounded-full flex items-center justify-center text-[10px]"
        style={{
          color: glyphColor,
          background: isDone ? T.amberWash : T.surface2,
          boxShadow: isDone ? hairline(T.amber, 40) : hairline(T.borderLit, 100),
        }}
      >
        {meta.glyph}
      </span>

      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-[12px] font-medium" style={{ color: T.text }}>
            {meta.label}
          </span>

          {event.decision && (
            <span
              className="font-mono text-[10.5px] px-1.5 py-px rounded"
              style={{
                color: decisionColor(event.decision),
                background: wash(decisionColor(event.decision)),
              }}
            >
              decision: {event.decision}
            </span>
          )}

          {event.outcome && (
            <span
              className="font-mono text-[10.5px] px-1.5 py-px rounded"
              style={{
                color: outcomeColor(event.outcome),
                background: wash(outcomeColor(event.outcome)),
              }}
            >
              outcome: {event.outcome}
            </span>
          )}

          <span
            className="av-tnum font-mono text-[10.5px] ml-auto shrink-0"
            style={{ color: T.dim }}
          >
            {fmtTime(event.timestamp)}
          </span>
        </div>

        {d && (
          <div className="mt-1.5 space-y-1.5">
            {d.reason && (
              <p className="text-[11.5px] leading-snug" style={{ color: T.text2 }}>
                {d.reason}
              </p>
            )}

            {d.reasoning && (
              <p className="text-[11.5px] italic leading-snug" style={{ color: T.muted }}>
                “{d.reasoning}”
              </p>
            )}

            {d.confidence !== undefined && d.confidence !== null && (
              <div className="flex items-center gap-2">
                <span className={EYEBROW} style={{ color: T.dim }}>
                  Confidence
                </span>
                <span
                  className="h-1 w-24 rounded-full overflow-hidden"
                  style={{ background: T.surface2 }}
                >
                  <span
                    className="block h-full rounded-full"
                    style={{
                      width: `${Math.min(Math.max(Number(d.confidence) * 100, 0), 100)}%`,
                      background: T.amber,
                    }}
                  />
                </span>
                <span className="av-tnum text-[11px]" style={{ color: T.text2 }}>
                  {Math.round(Number(d.confidence) * 100)}%
                </span>
              </div>
            )}

            {d.details && (
              <p className="text-[11.5px] leading-snug" style={{ color: T.text }}>
                {d.details}
              </p>
            )}

            <div className="flex items-center gap-3 flex-wrap">
              {d.amount ? (
                <span className="av-tnum font-mono text-[11px]" style={{ color: T.amber }}>
                  {inr(d.amount)}
                </span>
              ) : null}
              {d.razorpay_entity_id && (
                <span className="font-mono text-[11px]" style={{ color: T.muted }}>
                  {d.razorpay_entity_id}
                </span>
              )}
              {d.batch_id && (
                <span className="font-mono text-[11px]" style={{ color: T.dim }}>
                  {d.batch_id}
                </span>
              )}
            </div>

            {d.error && (
              <p
                className="font-mono text-[11px] leading-snug"
                style={{ color: STATUS.failed.color }}
              >
                {String(d.error).slice(0, 220)}
              </p>
            )}
          </div>
        )}
      </div>
    </li>
  )
}

function AuditPanel({ result, events, loading, error }) {
  const meta = [
    ['Payment', result.payment_id],
    ['Razorpay entity', result.razorpay_entity_id || 'none'],
    ['Logged', fmtDateTime(result.timestamp)],
  ]

  return (
    <div
      className="av-rise overflow-hidden"
      style={{
        background: T.bg,
        border: `1px solid ${T.border}`,
        borderRadius: 'var(--radius)',
      }}
    >
      <div
        className="px-4 py-2.5 flex items-center gap-3 flex-wrap"
        style={{ background: T.amberWash, borderBottom: `1px solid ${T.border}` }}
      >
        <span className={EYEBROW} style={{ color: T.amber }}>
          Audit trail
        </span>
        <span className="text-[11px]" style={{ color: T.muted }}>
          Every decision Claude made, in the order the agent made it.
        </span>
        {result.simulated ? <SimChip /> : null}
      </div>

      <dl
        className="px-4 py-3 grid gap-3 sm:grid-cols-3"
        style={{ borderBottom: `1px solid ${T.borderSoft}` }}
      >
        {meta.map(([k, v]) => (
          <div key={k} className="min-w-0">
            <dt className={EYEBROW} style={{ color: T.dim }}>
              {k}
            </dt>
            <dd className="font-mono text-[11.5px] mt-0.5 truncate" style={{ color: T.text2 }}>
              {v}
            </dd>
          </div>
        ))}
      </dl>

      {result.block_reason && (
        <p
          className="px-4 py-2.5 text-[11.5px]"
          style={{
            color: T.text2,
            background: wash(STATUS.blocked.color, 12),
            borderBottom: `1px solid ${T.borderSoft}`,
          }}
        >
          <span className="font-medium" style={{ color: STATUS.blocked.color }}>
            Stopping rule fired ·{' '}
          </span>
          {result.block_reason}
        </p>
      )}

      {loading ? (
        <div className="py-7 flex items-center justify-center gap-2.5">
          <span
            aria-hidden="true"
            className="av-spin w-4 h-4 rounded-full"
            style={{ border: `2px solid ${T.border}`, borderTopColor: T.amber }}
          />
          <span className="text-[12px]" style={{ color: T.muted }}>
            Loading audit events…
          </span>
        </div>
      ) : error ? (
        <p className="py-7 text-center text-[12px]" style={{ color: STATUS.failed.color }}>
          Could not load the audit trail. {error}
        </p>
      ) : events && events.length > 0 ? (
        <ol>
          {events.map((e, i) => (
            <AuditEvent key={e.id ?? `${e.action}-${i}`} event={e} />
          ))}
        </ol>
      ) : (
        <p className="py-7 text-center text-[12px]" style={{ color: T.dim }}>
          No audit events recorded for this payment.
        </p>
      )}
    </div>
  )
}

/* ── results table row ────────────────────────────────────────────────── */

function PaymentRow({ result, isExpanded, onToggle }) {
  const [audit, setAudit] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [hovered, setHovered] = useState(false)

  const toggle = () => {
    const opening = !isExpanded
    onToggle()
    if (opening && !audit && !loading) {
      setLoading(true)
      setError(null)
      api
        .getAudit(result.payment_id)
        .then((rows) => setAudit(Array.isArray(rows) ? rows : []))
        .catch((e) => setError(String(e.message || e)))
        .finally(() => setLoading(false))
    }
  }

  const cls = classMeta(result.failure_class)
  const strat = strategyMeta(result.strategy)
  const status = statusOf(result)
  const rowBorder = `1px solid ${T.borderSoft}`

  return (
    <>
      <tr
        onClick={toggle}
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
        className="cursor-pointer"
        style={{
          borderBottom: rowBorder,
          background: hovered || isExpanded ? T.amberGlow : 'transparent',
        }}
      >
        {/* the active rail lives on the first cell — box-shadow on a <tr> is
            unreliable under border-collapse */}
        <td
          className="px-4 py-3 whitespace-nowrap"
          style={{
            boxShadow: hovered || isExpanded ? `inset 2px 0 0 ${T.amber}` : 'none',
          }}
        >
          <span className="inline-flex items-center gap-2">
            <span
              className="font-mono text-[11.5px]"
              style={{ color: hovered || isExpanded ? T.amberLit : T.text2 }}
              title={result.payment_id}
            >
              {shortId(result.payment_id)}
            </span>
            {result.simulated ? <SimChip /> : null}
          </span>
        </td>
        <td className="px-4 py-3 whitespace-nowrap">
          <Chip label={result.method || 'unknown'} color={methodColor(result.method)} mono />
        </td>
        <td className="px-4 py-3 whitespace-nowrap">
          <Chip label={cls.label} color={cls.color} />
          {result.fix_category && (
            <div className="text-[11px] mt-1" style={{ color: T.dim }}>
              {fixMeta(result.fix_category).label}
              {result.diagnosed_by ? ` · by ${deciderMeta(result.diagnosed_by).label}` : ''}
            </div>
          )}
        </td>
        <td className="px-4 py-3 whitespace-nowrap">
          <Chip label={strat.label} color={strat.color} />
          {result.decided_by && result.cohort !== 'holdout' && (
            <div className="text-[11px] mt-1" style={{ color: T.dim }}>
              by {deciderMeta(result.decided_by).label}
            </div>
          )}
        </td>
        <td
          className="av-tnum font-mono px-4 py-3 text-right text-[12px] whitespace-nowrap"
          style={{ color: result.amount ? T.text : T.dim }}
          title={result.amount ? 'Amount put into recovery' : 'Original amount (nothing sent)'}
        >
          {inr(result.amount || result.original_amount)}
        </td>
        <td className="px-4 py-3 text-right whitespace-nowrap">
          <span
            className="inline-flex items-center gap-1.5 text-[11.5px] font-medium"
            style={{ color: status.color }}
          >
            <span
              aria-hidden="true"
              className="w-1.5 h-1.5 rounded-full"
              style={{ background: status.color }}
            />
            {status.label}
          </span>
        </td>
        <td className="px-4 py-3 text-right">
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation()
              toggle()
            }}
            aria-expanded={isExpanded}
            aria-label={`${isExpanded ? 'Hide' : 'Show'} audit trail for payment ${
              result.payment_id
            }`}
            className="inline-flex items-center justify-center w-6 h-6 rounded"
            style={{ color: hovered || isExpanded ? T.amber : T.dim }}
          >
            <svg
              width="13"
              height="13"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
              style={{
                transform: isExpanded ? 'rotate(90deg)' : 'none',
                transition: 'transform 0.18s ease',
              }}
            >
              <path d="M9 5l7 7-7 7" />
            </svg>
          </button>
        </td>
      </tr>

      {isExpanded && (
        <tr style={{ borderBottom: rowBorder }}>
          <td colSpan={7} className="p-0" style={{ background: T.surface2 }}>
            <div className="px-4 py-3">
              <AuditPanel result={result} events={audit} loading={loading} error={error} />
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

/* ── derivations ──────────────────────────────────────────────────────── */

function buildClassRows(batch, results) {
  const amountBy = {}
  const derived = {}
  results.forEach((r) => {
    const k = r.failure_class || 'unknown'
    amountBy[k] = (amountBy[k] || 0) + (Number(r.amount) || 0)
    const e = derived[k] || (derived[k] = { total: 0, initiated: 0, confirmed: 0 })
    e.total += 1
    if (r.recovered) e.initiated += 1
    if (r.confirmed) e.confirmed += 1
  })

  const src = batch.by_failure_class
  const keys =
    src && typeof src === 'object' && Object.keys(src).length > 0
      ? Object.keys(src)
      : Object.keys(derived)

  return keys
    .map((cls) => {
      const raw = src ? src[cls] : null
      const obj = raw && typeof raw === 'object' ? raw : { total: Number(raw) || 0 }
      const d = derived[cls] || { total: 0, initiated: 0, confirmed: 0 }
      return {
        cls,
        total: obj.total ?? d.total,
        initiated: obj.initiated ?? d.initiated,
        confirmed: obj.confirmed ?? d.confirmed,
        amount: amountBy[cls] || 0,
      }
    })
    .sort((a, b) => b.total - a.total)
}

function buildStrategyRows(batch, results) {
  const derived = {}
  results.forEach((r) => {
    const k = r.strategy || 'unknown'
    const e = derived[k] || (derived[k] = { total: 0, initiated: 0, confirmed: 0 })
    e.total += 1
    if (r.recovered) e.initiated += 1
    if (r.confirmed) e.confirmed += 1
  })

  const src = batch.by_strategy
  const keys =
    src && typeof src === 'object' && Object.keys(src).length > 0
      ? Object.keys(src)
      : Object.keys(derived)

  return keys
    .map((strategy) => {
      const raw = src ? src[strategy] : null
      const obj = raw && typeof raw === 'object' ? raw : { total: Number(raw) || 0 }
      const d = derived[strategy] || { total: 0, initiated: 0, confirmed: 0 }
      return {
        strategy,
        total: obj.total ?? d.total,
        initiated: obj.initiated ?? d.initiated,
        confirmed: obj.confirmed ?? d.confirmed,
      }
    })
    .sort((a, b) => b.total - a.total)
}

/* ── page ─────────────────────────────────────────────────────────────── */

export default function BatchDetail({ batchId, onBack }) {
  const [batch, setBatch] = useState(null)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(null)
  const [expandedRow, setExpandedRow] = useState(null)
  const [reloadKey, setReloadKey] = useState(0)

  useEffect(() => {
    let alive = true
    // Synchronous reset is intentional: `batchId` changing (or the retry
    // button bumping `reloadKey`) must show the spinner for the *new* fetch
    // immediately, not keep rendering the previous batch's numbers. The
    // `alive` flag drops results from a superseded request.
    // oxlint-disable-next-line react/set-state-in-effect
    setLoading(true)
    setLoadError(null)
    api
      .getBatch(batchId)
      .then((data) => {
        if (alive) setBatch(data)
      })
      .catch((e) => {
        if (alive) setLoadError(String(e.message || e))
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [batchId, reloadKey])

  const toggleRow = (id) => setExpandedRow((prev) => (prev === id ? null : id))

  const backButton = (
    <button
      type="button"
      onClick={onBack}
      className="inline-flex items-center gap-1.5 text-[12.5px] rounded px-2 py-1 -ml-2"
      style={{ color: T.muted }}
      onMouseEnter={(e) => {
        e.currentTarget.style.color = T.amberLit
      }}
      onMouseLeave={(e) => {
        e.currentTarget.style.color = T.muted
      }}
    >
      <svg
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <path d="M19 12H5M12 5l-7 7 7 7" />
      </svg>
      Console
    </button>
  )

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <div className="text-center">
          <span
            aria-hidden="true"
            className="av-spin block w-9 h-9 rounded-full mx-auto mb-3"
            style={{ border: `2px solid ${T.border}`, borderTopColor: T.amber }}
          />
          <p className="text-[13px]" style={{ color: T.muted }}>
            Loading batch report…
          </p>
        </div>
      </div>
    )
  }

  if (loadError || !batch) {
    return (
      <div className="min-h-screen flex items-center justify-center px-6">
        <div className="max-w-md w-full px-6 py-7 text-center" style={panel}>
          <Mark size={28} />
          <h1
            className="mt-3 text-[1.3rem]"
            style={{ fontFamily: 'var(--font-display)', color: T.text }}
          >
            Batch not available
          </h1>
          <p className="mt-2 text-[12.5px]" style={{ color: T.muted }}>
            <span className="font-mono">{batchId}</span> could not be loaded.
            {loadError ? ` ${loadError}` : ''}
          </p>
          <div className="mt-5 flex items-center justify-center gap-3">
            <button
              type="button"
              onClick={() => setReloadKey((k) => k + 1)}
              className="text-[12.5px] font-medium px-3 py-1.5 rounded"
              style={{ background: T.amber, color: T.onAmber }}
            >
              Retry
            </button>
            <button
              type="button"
              onClick={onBack}
              className="text-[12.5px] px-3 py-1.5 rounded"
              style={{ color: T.text2, boxShadow: hairline(T.borderLit, 100) }}
            >
              Back to console
            </button>
          </div>
        </div>
      </div>
    )
  }

  const results = Array.isArray(batch.results) ? batch.results : []
  const total = batch.total ?? results.length
  const initiated = batch.initiated ?? 0
  const confirmed = batch.confirmed ?? 0
  const failed = batch.failed ?? 0
  const skipped = batch.skipped ?? 0
  const eligible = batch.eligible ?? 0
  const heldOut = batch.held_out ?? 0
  const amountInitiated = batch.total_amount_initiated ?? 0
  const amountConfirmed = batch.confirmed_amount ?? 0
  const stamp = batch.started_at || batch.finished_at || results[0]?.timestamp
  const classRows = buildClassRows(batch, results)
  const strategyRows = buildStrategyRows(batch, results)

  return (
    <div className="min-h-screen" style={{ color: T.text }}>
      {/* ── nav ───────────────────────────────────────────────────────── */}
      <nav
        className="sticky top-0 z-40 backdrop-blur-md"
        style={{
          borderBottom: `1px solid ${T.border}`,
          background: `color-mix(in srgb, ${T.bg} 88%, transparent)`,
        }}
      >
        <div className="max-w-6xl mx-auto px-6 h-14 flex items-center gap-3">
          {backButton}
          <span aria-hidden="true" style={{ color: T.border }}>
            /
          </span>
          <Mark size={22} />
          <span
            className="text-[13px] font-semibold tracking-[-0.01em] hidden sm:inline"
            style={{ fontFamily: 'var(--font-display)', color: T.text }}
          >
            Aviato
          </span>
          <span
            className="font-mono text-[11.5px] truncate"
            style={{ color: T.muted }}
            title={batch.batch_id || batchId}
          >
            {batch.batch_id || batchId}
          </span>
          <span
            className="av-tnum text-[11.5px] ml-auto shrink-0 hidden sm:inline"
            style={{ color: T.dim }}
          >
            {fmtDateTime(stamp)}
          </span>
          <a
            href={api.auditExportUrl(batchId)}
            download={`aviato-audit-${batchId}.csv`}
            className="inline-flex items-center gap-1.5 shrink-0 text-[12px] font-medium px-2.5 py-1.5 rounded ml-1"
            style={{ color: T.amber, background: T.amberWash, boxShadow: hairline(T.amber, 34) }}
          >
            <svg
              width="13"
              height="13"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M12 3v12M7 11l5 5 5-5M4 21h16" />
            </svg>
            Export audit CSV
          </a>
        </div>
      </nav>

      <main className="max-w-6xl mx-auto px-6 py-9 space-y-7">
        {/* ── header ──────────────────────────────────────────────────── */}
        <header>
          <p className={EYEBROW} style={{ color: T.amber }}>
            Batch report
          </p>
          <h1
            className="mt-1.5 text-[2.1rem] leading-none"
            style={{ fontFamily: 'var(--font-display)', color: T.text, fontWeight: 700 }}
          >
            Recovery run
          </h1>
          <p className="mt-2 text-[13px] max-w-2xl" style={{ color: T.muted }}>
            Detect, diagnose, intervene, audit — {total.toLocaleString('en-IN')} failed payments
            passed through the compliance gate, the classifier and the strategy engine. Open any
            row for the decision trail behind it.
          </p>
        </header>

        {/* ── metric tiles ────────────────────────────────────────────── */}
        <section aria-label="Batch totals" className="grid grid-cols-2 lg:grid-cols-4 gap-3">
          <Tile
            label="Total"
            value={total.toLocaleString('en-IN')}
            sub={`${skipped} blocked by rules · ${heldOut ? `${heldOut} held out · ` : ''}${eligible} acted on`}
          />
          <Tile
            label="Actions Initiated"
            value={initiated.toLocaleString('en-IN')}
            sub={`payment links created · ${failed} handed to the merchant or not sent`}
            accent={STATUS.initiated.color}
          />
          <Tile
            label="Webhook Confirmed"
            value={confirmed.toLocaleString('en-IN')}
            sub={
              confirmed > 0
                ? `${inr(amountConfirmed)} captured`
                : 'awaiting customer action on the open links'
            }
            accent={STATUS.confirmed.color}
          />
          <Tile
            label="Amount In Recovery"
            value={inr(amountInitiated)}
            sub={`in flight across ${initiated} initiated actions`}
            accent={T.amber}
          />
        </section>

        {/* ── analysis ────────────────────────────────────────────────── */}
        <section className="grid lg:grid-cols-3 gap-4">
          {/* failure classes */}
          <div className="lg:col-span-2 overflow-hidden" style={panel}>
            <div
              className="px-5 py-3.5 flex items-center justify-between gap-3"
              style={{ borderBottom: `1px solid ${T.border}` }}
            >
              <h2 className="text-[13px] font-semibold" style={{ color: T.text }}>
                Failure-class breakdown
              </h2>
              <span className="av-tnum text-[11px]" style={{ color: T.dim }}>
                {classRows.length} classes · bar = share acted on
              </span>
            </div>
            <div className="px-5 py-1">
              {classRows.length === 0 ? (
                <p className="py-8 text-center text-[12px]" style={{ color: T.dim }}>
                  No class data for this batch.
                </p>
              ) : (
                classRows.map((row) => <ClassRow key={row.cls} row={row} />)
              )}
            </div>
          </div>

          {/* rings + strategies */}
          <div className="flex flex-col gap-4">
            <div className="overflow-hidden" style={panel}>
              <div className="px-5 py-4" style={{ borderBottom: `1px solid ${T.borderSoft}` }}>
                <Ring
                  value={batch.recovery_rate}
                  color={T.amber}
                  label="Link rate"
                  sub={`${initiated} links sent · of ${eligible} payments acted on`}
                />
              </div>
              <div className="px-5 py-4">
                <Ring
                  value={batch.confirmation_rate}
                  color={STATUS.confirmed.color}
                  label="Confirmation rate"
                  sub={`${confirmed} webhook-confirmed · ${inr(amountConfirmed)} captured`}
                />
              </div>
            </div>

            <div className="overflow-hidden flex-1" style={panel}>
              <div className="px-5 py-3.5" style={{ borderBottom: `1px solid ${T.border}` }}>
                <h2 className="text-[13px] font-semibold" style={{ color: T.text }}>
                  Strategies used
                </h2>
              </div>
              <ul className="px-5 py-2">
                {strategyRows.length === 0 ? (
                  <li className="py-6 text-center text-[12px]" style={{ color: T.dim }}>
                    No strategies recorded.
                  </li>
                ) : (
                  strategyRows.map((row) => {
                    const m = strategyMeta(row.strategy)
                    return (
                      <li
                        key={row.strategy}
                        className="flex items-center gap-2.5 py-2"
                        style={{ borderBottom: `1px solid ${T.borderSoft}` }}
                      >
                        <span
                          aria-hidden="true"
                          className="w-1.5 h-1.5 rounded-full shrink-0"
                          style={{ background: m.color }}
                        />
                        <span className="text-[12.5px] truncate" style={{ color: T.text2 }}>
                          {m.label}
                        </span>
                        <span
                          className="av-tnum font-mono text-[11px] ml-auto shrink-0"
                          style={{ color: T.muted }}
                        >
                          {row.total}
                        </span>
                        <span
                          className="av-tnum font-mono text-[11px] w-14 text-right shrink-0"
                          style={{ color: row.confirmed > 0 ? STATUS.confirmed.color : T.dim }}
                        >
                          {row.confirmed} conf
                        </span>
                      </li>
                    )
                  })
                )}
              </ul>
            </div>
          </div>
        </section>

        {/* ── results table ───────────────────────────────────────────── */}
        <section className="overflow-hidden" style={panel}>
          <div
            className="px-5 py-3.5 flex items-center justify-between gap-3 flex-wrap"
            style={{ borderBottom: `1px solid ${T.border}` }}
          >
            <h2 className="text-[13px] font-semibold" style={{ color: T.text }}>
              Payment results
            </h2>
            <span className="av-tnum text-[11px]" style={{ color: T.dim }}>
              {results.length} rows · click a row for the reasoning and audit trail
            </span>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full border-collapse">
              <caption className="sr-only">
                Per-payment recovery results for batch {batch.batch_id || batchId}: payment id,
                method, failure class, chosen strategy, amount and outcome status. Each row expands
                into its audit trail.
              </caption>
              <thead>
                <tr style={{ background: T.surface2, borderBottom: `1px solid ${T.border}` }}>
                  {[
                    ['Payment ID', 'left'],
                    ['Method', 'left'],
                    ['Failure Class', 'left'],
                    ['Strategy', 'left'],
                    ['Amount', 'right'],
                    ['Status', 'right'],
                  ].map(([h, align]) => (
                    <th
                      key={h}
                      scope="col"
                      className={`px-4 py-2.5 ${EYEBROW} ${
                        align === 'right' ? 'text-right' : 'text-left'
                      }`}
                      style={{ color: T.muted }}
                    >
                      {h}
                    </th>
                  ))}
                  <th scope="col" className="px-4 py-2.5">
                    <span className="sr-only">Expand audit trail</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {results.map((r) => (
                  <PaymentRow
                    key={r.payment_id}
                    result={r}
                    isExpanded={expandedRow === r.payment_id}
                    onToggle={() => toggleRow(r.payment_id)}
                  />
                ))}
                {results.length === 0 && (
                  <tr>
                    <td colSpan={7} className="px-5 py-12 text-center text-[13px]" style={{ color: T.dim }}>
                      No results found for this batch.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
      </main>
    </div>
  )
}
