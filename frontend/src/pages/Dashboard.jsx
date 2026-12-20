/**
 * Aviato — Recovery Console.
 *
 * The operator's main surface: fire a batch (synthetic or custom), watch the
 * agent work it payment-by-payment over SSE, then read the lifetime ledger and
 * the four working queues underneath.
 *
 * Every colour in this file comes from `../theme` or a `var(--token)`.
 */

import { useState, useEffect, useRef, useCallback } from 'react'
import {
  T,
  STATUS,
  classMeta,
  strategyMeta,
  methodColor,
  inr,
  inrCompact,
  timeAgo,
  untilTime,
  fmtDateTime,
  pct,
  pctText,
  shortId,
  tailId,
} from '../theme'
import { BASE } from '../api'
import Mark from '../Mark'
import CustomBatchModal from './CustomBatchModal'
import { LiftPanel, DiagnosisPanel, MerchantNotePanel, OutboxPanel } from './Insights'

const SIZES = [10, 20, 30, 40, 50, 60]

/* ── tiny fetch layer ─────────────────────────────────────────────────── */

async function get(path) {
  const res = await fetch(`${BASE}${path}`)
  if (!res.ok) throw new Error(`${res.status} ${(await res.text()).slice(0, 160)}`)
  return res.json()
}

async function post(path, body) {
  const res = await fetch(`${BASE}${path}`, {
    method: 'POST',
    ...(body === undefined
      ? {}
      : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  if (!res.ok) throw new Error(`${res.status} ${(await res.text()).slice(0, 160)}`)
  return res.json()
}

const errText = (e) => String(e?.message || e || 'Request failed')

/* ── formatting ───────────────────────────────────────────────────────── */

/**
 * The API sends every rate as a percentage in [0, 100] (the server does
 * `round(x / y * 100, 1)`), so we never recompute — only clamp and print.
 */
const tail = tailId
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`

/** Swap an element's background on pointer enter/leave without a state hop. */
const hoverBg = (on, off = 'transparent') => ({
  onMouseEnter: (e) => {
    e.currentTarget.style.background = on
  },
  onMouseLeave: (e) => {
    e.currentTarget.style.background = off
  },
})

/* ── primitives ───────────────────────────────────────────────────────── */

/**
 * The Aviato mark: a sunrise arc over the horizon rail with a recovery tick —
 * revenue coming back up. Keep this identical to the Landing nav mark.
 */
function Chip({ children, color = T.muted, bg = T.surface2, border = T.border, mono = true }) {
  return (
    <span
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: '0.3rem',
        padding: '0.12rem 0.45rem',
        borderRadius: '999px',
        fontSize: '0.64rem',
        fontWeight: 600,
        letterSpacing: '0.04em',
        lineHeight: 1.5,
        whiteSpace: 'nowrap',
        fontFamily: mono ? 'var(--font-mono)' : 'var(--font-sans)',
        background: bg,
        border: `1px solid ${border}`,
        color,
      }}
    >
      {children}
    </span>
  )
}

/** A status dot. Callers ALWAYS print the label next to it — never colour alone. */
function Dot({ color, pulse = false }) {
  return (
    <span
      className={pulse ? 'av-pulse' : undefined}
      aria-hidden="true"
      style={{
        width: '6px',
        height: '6px',
        borderRadius: '50%',
        background: color,
        flexShrink: 0,
      }}
    />
  )
}

function Spinner({ size = 13 }) {
  return (
    <svg
      className="av-spin"
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      style={{ color: T.amber, flexShrink: 0 }}
    >
      <circle cx="12" cy="12" r="10" stroke="currentColor" strokeWidth="3" opacity="0.22" />
      <path d="M4 12a8 8 0 0 1 8-8" stroke="currentColor" strokeWidth="3" strokeLinecap="round" />
    </svg>
  )
}

/**
 * Panel eyebrow. `sentence` drops the all-caps tracking for labels that are
 * actually prose — a tracked-out 10px sentence is unreadable.
 */
function SectionLabel({ children, right, sentence = false }) {
  return (
    <div
      style={{
        padding: '0.6rem 1.15rem',
        borderBottom: `1px solid ${T.border}`,
        background: T.surface2,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        gap: '1rem',
        flexWrap: 'wrap',
      }}
    >
      <span
        style={
          sentence
            ? { fontSize: '0.73rem', fontWeight: 500, color: T.text2 }
            : {
                fontSize: '0.63rem',
                fontWeight: 700,
                textTransform: 'uppercase',
                letterSpacing: '0.14em',
                color: T.text2,
              }
        }
      >
        {children}
      </span>
      {right}
    </div>
  )
}

function Empty({ title, body, tone = T.borderLit, glyph = '◇' }) {
  return (
    <div style={{ padding: '4.5rem 2rem', textAlign: 'center' }}>
      <div
        aria-hidden="true"
        style={{
          width: '2.75rem',
          height: '2.75rem',
          borderRadius: '50%',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          margin: '0 auto 0.9rem',
          background: T.surface2,
          border: `1px solid ${T.border}`,
          color: tone,
          fontSize: '1rem',
        }}
      >
        {glyph}
      </div>
      <p style={{ fontSize: '0.9rem', fontWeight: 600, color: T.text, margin: 0 }}>{title}</p>
      <p style={{ fontSize: '0.78rem', color: T.muted, marginTop: '0.35rem' }}>{body}</p>
    </div>
  )
}

/**
 * A single-hue meter. The LENGTH carries the magnitude, so the fill never
 * changes colour on a threshold — the printed % beside it is the label.
 */
function Meter({ value }) {
  const w = pct(value)
  return (
    <div
      role="img"
      aria-label={`${pctText(value)} initiated`}
      style={{ height: '6px', borderRadius: '2px', background: T.surface3, width: '100%' }}
    >
      <div
        style={{
          height: '100%',
          width: `${w}%`,
          background: T.amber,
          borderRadius: '0 3px 3px 0',
          transition: 'width 0.6s ease',
        }}
      />
    </div>
  )
}

/* ── stat tiles ───────────────────────────────────────────────────────── */

/**
 * `tone`: 'amber' for action + positive outcome, 'plain' for volume,
 * 'watch' for a lower-is-better metric (never amber — amber means good here).
 */
function StatTile({ label, value, sub, tone = 'plain' }) {
  const accent = tone === 'amber' ? T.amber : tone === 'watch' ? T.terraLit : T.borderLit
  const valueColor = tone === 'amber' ? T.amber : T.text
  return (
    <div
      className="av-rise"
      style={{
        position: 'relative',
        overflow: 'hidden',
        borderRadius: 'var(--radius)',
        border: `1px solid ${T.border}`,
        background: T.surface,
        padding: '1.05rem 1.15rem 1.1rem',
        display: 'flex',
        flexDirection: 'column',
        gap: '0.25rem',
      }}
    >
      <span
        aria-hidden="true"
        style={{ position: 'absolute', inset: '0 auto 0 0', width: '2px', background: accent }}
      />
      <span
        style={{
          fontSize: '0.64rem',
          fontWeight: 700,
          textTransform: 'uppercase',
          letterSpacing: '0.12em',
          color: T.muted,
        }}
      >
        {label}
      </span>
      <span
        className="av-tnum"
        style={{
          fontFamily: 'var(--font-display)',
          fontSize: '2.05rem',
          fontWeight: 700,
          lineHeight: 1.05,
          letterSpacing: '-0.02em',
          color: valueColor,
        }}
      >
        {value}
      </span>
      {sub && (
        <span style={{ fontSize: '0.7rem', color: T.dim, lineHeight: 1.45 }}>{sub}</span>
      )}
    </div>
  )
}

/* ── batch-size dropdown ──────────────────────────────────────────────── */

/**
 * The menu is absolutely positioned inside the relative wrapper, so there is
 * no geometry to measure — it tracks scroll and resize for free.
 */
function SizeDropdown({ value, onChange, options, disabled, highlight }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)

  useEffect(() => {
    if (!open) return undefined
    const onDown = (e) => {
      if (ref.current && !ref.current.contains(e.target)) setOpen(false)
    }
    const onKey = (e) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDown)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const unset = value === null || value === undefined
  const borderColor = highlight ? T.terra : open || !unset ? T.amber : T.border

  return (
    <div ref={ref} style={{ position: 'relative' }}>
      <button
        type="button"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label="Batch size"
        disabled={disabled}
        onClick={() => setOpen((o) => !o)}
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: '0.5rem',
          padding: '0.55rem 0.75rem',
          borderRadius: 'var(--radius-sm)',
          background: highlight ? T.terraWash : T.surface2,
          border: `1px solid ${borderColor}`,
          color: unset ? T.muted : T.amber,
          fontFamily: 'var(--font-mono)',
          fontSize: '0.74rem',
          cursor: disabled ? 'not-allowed' : 'pointer',
          opacity: disabled ? 0.5 : 1,
          minWidth: '9.5rem',
          transition: 'border-color 0.15s, background 0.15s',
        }}
      >
        <span className="av-tnum" style={{ flex: 1, textAlign: 'left' }}>
          {unset ? 'Select batch size' : `${value} payments`}
        </span>
        <svg
          width="10"
          height="10"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2.5"
          strokeLinecap="round"
          aria-hidden="true"
          style={{ transform: open ? 'rotate(180deg)' : 'none', transition: 'transform 0.15s', opacity: 0.7 }}
        >
          <path d="M6 9l6 6 6-6" />
        </svg>
      </button>

      {open && (
        <div
          role="listbox"
          aria-label="Batch size options"
          style={{
            position: 'absolute',
            top: 'calc(100% + 5px)',
            left: 0,
            minWidth: '100%',
            zIndex: 60,
            background: T.surface2,
            border: `1px solid ${T.borderLit}`,
            borderRadius: 'var(--radius-sm)',
            boxShadow: 'var(--shadow-md)',
            overflow: 'hidden',
          }}
        >
          {options.map((opt, i) => {
            const selected = opt === value
            return (
              <button
                key={opt}
                type="button"
                role="option"
                aria-selected={selected}
                onClick={() => {
                  onChange(opt)
                  setOpen(false)
                }}
                {...hoverBg(T.surface3, selected ? T.amberWash : 'transparent')}
                style={{
                  display: 'block',
                  width: '100%',
                  textAlign: 'left',
                  padding: '0.5rem 0.75rem',
                  fontSize: '0.74rem',
                  fontFamily: 'var(--font-mono)',
                  color: selected ? T.amber : T.text2,
                  background: selected ? T.amberWash : 'transparent',
                  border: 'none',
                  borderBottom: i < options.length - 1 ? `1px solid ${T.borderSoft}` : 'none',
                  cursor: 'pointer',
                }}
              >
                {selected ? '● ' : '○ '}
                {opt} payments
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

/* ── shared table chrome ──────────────────────────────────────────────── */

const TH_STYLE = {
  padding: '0.6rem 1.15rem',
  fontSize: '0.62rem',
  fontWeight: 700,
  textTransform: 'uppercase',
  letterSpacing: '0.1em',
  color: T.muted,
  background: T.surface2,
  whiteSpace: 'nowrap',
  borderBottom: `1px solid ${T.border}`,
}

const TD = { padding: '0.8rem 1.15rem', fontSize: '0.8rem', verticalAlign: 'middle' }
const MONO = { fontFamily: 'var(--font-mono)', fontSize: '0.7rem' }

function HeadRow({ cols }) {
  return (
    <thead>
      <tr>
        {cols.map(([label, align]) => (
          <th key={label} scope="col" style={{ ...TH_STYLE, textAlign: align || 'left' }}>
            {label}
          </th>
        ))}
      </tr>
    </thead>
  )
}

/** A monospace link-button used for drilling into another batch. */
function IdLink({ label, onClick, ariaLabel, color = T.text2 }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={ariaLabel}
      style={{
        ...MONO,
        color,
        background: 'none',
        border: 'none',
        padding: 0,
        cursor: 'pointer',
        textDecoration: 'underline',
        textDecorationColor: T.borderLit,
        textUnderlineOffset: '3px',
      }}
      onMouseEnter={(e) => {
        e.currentTarget.style.color = T.amber
      }}
      onMouseLeave={(e) => {
        e.currentTarget.style.color = color
      }}
    >
      {label}
    </button>
  )
}

/* ── tab: batch history ───────────────────────────────────────────────── */

function BatchHistoryTable({ history, onViewBatch }) {
  const [hovered, setHovered] = useState(null)

  if (history.length === 0) {
    return (
      <Empty
        glyph="◷"
        title="No batches yet"
        body="Run a synthetic or custom batch above and the agent will start working it."
      />
    )
  }

  return (
    <div style={{ overflowX: 'auto' }}>
      <table style={{ width: '100%', borderCollapse: 'collapse' }}>
        <caption className="sr-only">
          Batch history — every recovery run, newest first. Select a batch id to open its full report.
        </caption>
        <HeadRow
          cols={[
            ['Batch', 'left'],
            ['Started', 'left'],
            ['Total', 'right'],
            ['Eligible', 'right'],
            ['Initiated', 'right'],
            ['Confirmed', 'right'],
            ['Attempted ₹', 'right'],
            ['Confirmed ₹', 'right'],
            ['Recovery rate', 'right'],
          ]}
        />
        <tbody>
          {history.map((b, i) => {
            const hot = hovered === b.batch_id
            return (
              <tr
                key={b.batch_id}
                onClick={() => onViewBatch(b.batch_id)}
                onMouseEnter={() => setHovered(b.batch_id)}
                onMouseLeave={() => setHovered(null)}
                style={{
                  cursor: 'pointer',
                  borderBottom: i === history.length - 1 ? 'none' : `1px solid ${T.borderSoft}`,
                  background: hot ? T.amberGlow : 'transparent',
                  boxShadow: hot ? `inset 2px 0 0 ${T.amber}` : 'none',
                }}
              >
                <td style={TD}>
                  <IdLink
                    label={b.batch_id}
                    color={hot ? T.amber : T.text2}
                    ariaLabel={`Open batch ${b.batch_id}`}
                    onClick={(e) => {
                      e.stopPropagation()
                      onViewBatch(b.batch_id)
                    }}
                  />
                </td>
                <td style={{ ...TD, color: T.muted }} title={fmtDateTime(b.started_at)}>
                  {timeAgo(b.started_at)}
                </td>
                <td className="av-tnum" style={{ ...TD, textAlign: 'right', color: T.text }}>
                  {b.total ?? 0}
                </td>
                <td className="av-tnum" style={{ ...TD, textAlign: 'right', color: T.muted }}>
                  {b.eligible ?? 0}
                </td>
                <td
                  className="av-tnum"
                  style={{ ...TD, textAlign: 'right', fontWeight: 700, color: T.amber }}
                >
                  {b.initiated ?? 0}
                </td>
                <td
                  className="av-tnum"
                  style={{
                    ...TD,
                    textAlign: 'right',
                    color: (b.confirmed ?? 0) > 0 ? STATUS.confirmed.color : T.dim,
                  }}
                >
                  {(b.confirmed ?? 0) > 0 ? b.confirmed : '—'}
                </td>
                <td
                  className="av-tnum"
                  style={{ ...TD, ...MONO, textAlign: 'right', color: T.text2, padding: TD.padding }}
                >
                  {inrCompact(b.total_amount_initiated)}
                </td>
                <td
                  className="av-tnum"
                  style={{ ...TD, ...MONO, textAlign: 'right', color: T.text2, padding: TD.padding }}
                >
                  {inrCompact(b.confirmed_amount)}
                </td>
                <td style={{ ...TD, textAlign: 'right' }}>
                  <span
                    className="av-tnum"
                    style={{
                      ...MONO,
                      fontWeight: 700,
                      color: T.amber,
                      background: T.amberWash,
                      border: `1px solid ${T.amberRing}`,
                      borderRadius: '999px',
                      padding: '0.15rem 0.55rem',
                    }}
                  >
                    {pctText(b.recovery_rate)}
                  </span>
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

/* ── tab: by failure class / by strategy ──────────────────────────────── */

/** One breakdown row: swatch + label, single-hue meter, printed rate, ledger. */
function BreakdownRow({ meta, row, last, note }) {
  return (
    <div
      style={{
        display: 'grid',
        gridTemplateColumns: 'minmax(11rem, 15rem) minmax(6rem, 1fr) 3.6rem 5.5rem 6.5rem',
        alignItems: 'center',
        gap: '1rem',
        padding: '0.7rem 1.15rem',
        borderBottom: last ? 'none' : `1px solid ${T.borderSoft}`,
      }}
    >
      <div style={{ minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.45rem' }}>
          <Dot color={meta.color} />
          <span style={{ fontSize: '0.8rem', fontWeight: 600, color: T.text }}>{meta.label}</span>
        </div>
        {note && (
          <span
            style={{
              display: 'block',
              fontSize: '0.68rem',
              color: T.dim,
              marginTop: '0.15rem',
              paddingLeft: '1.05rem',
              lineHeight: 1.4,
            }}
          >
            {note}
          </span>
        )}
      </div>

      <Meter value={row.initiation_rate} />

      <span
        className="av-tnum"
        style={{ ...MONO, fontWeight: 700, color: T.text, textAlign: 'right' }}
      >
        {pctText(row.initiation_rate)}
      </span>

      <span
        className="av-tnum"
        style={{ ...MONO, color: T.muted, textAlign: 'right', whiteSpace: 'nowrap' }}
      >
        {row.initiated ?? 0}/{row.total ?? 0}
        {(row.confirmed ?? 0) > 0 && (
          <span style={{ color: STATUS.confirmed.color, marginLeft: '0.3rem' }}>
            ✓{row.confirmed}
          </span>
        )}
      </span>

      <span
        className="av-tnum"
        style={{ ...MONO, color: T.text2, textAlign: 'right', whiteSpace: 'nowrap' }}
        title={`${inr(row.total_amount)} at risk · ${inr(row.confirmed_amount)} captured`}
      >
        {inrCompact(row.total_amount)}
      </span>
    </div>
  )
}

function ByClassPanel({ rows }) {
  if (rows.length === 0) {
    return <Empty glyph="◈" title="No classifications yet" body="Run a batch to see per-class performance." />
  }
  const blocked = rows.find((r) => r.failure_class === 'blocked_by_rule')
  const actionable = rows.filter((r) => r.failure_class !== 'blocked_by_rule')
  const processed = rows.reduce((s, r) => s + (r.total ?? 0), 0)

  return (
    <div>
      <SectionLabel
        right={
          <span className="av-tnum" style={{ ...MONO, color: T.dim }}>
            {processed.toLocaleString('en-IN')} payments
          </span>
        }
      >
        Initiation rate per failure class · all batches
      </SectionLabel>

      {actionable.map((row, i) => {
        const meta = classMeta(row.failure_class)
        return (
          <BreakdownRow
            key={row.failure_class}
            meta={meta}
            row={row}
            note={meta.posture}
            last={i === actionable.length - 1}
          />
        )
      })}

      {blocked && (
        <div
          style={{
            borderTop: `1px solid ${T.border}`,
            padding: '0.7rem 1.15rem',
            display: 'flex',
            alignItems: 'center',
            gap: '0.5rem',
            background: T.surface2,
          }}
        >
          <Dot color={STATUS.blocked.color} />
          <span style={{ fontSize: '0.72rem', color: T.muted }}>
            <strong style={{ color: T.text2 }}>Blocked by rule:</strong>{' '}
            {plural(blocked.total ?? 0, 'payment', 'payments')} stopped before the model — max
            retries, cooldown window, age limit or the amount floor.
          </span>
        </div>
      )}
    </div>
  )
}

function ByStrategyPanel({ rows }) {
  if (rows.length === 0) {
    return <Empty glyph="◉" title="No strategies yet" body="Run a batch to see which recovery play performs." />
  }
  const attempts = rows.reduce((s, r) => s + (r.total ?? 0), 0)
  return (
    <div>
      <SectionLabel
        right={
          <span className="av-tnum" style={{ ...MONO, color: T.dim }}>
            {attempts.toLocaleString('en-IN')} decisions
          </span>
        }
      >
        Initiation rate per recovery strategy · all batches
      </SectionLabel>
      {rows.map((row, i) => (
        <BreakdownRow
          key={row.strategy}
          meta={strategyMeta(row.strategy)}
          row={row}
          last={i === rows.length - 1}
        />
      ))}
    </div>
  )
}

/* ── tab: needs attention ─────────────────────────────────────────────── */

function EscalatedPanel({ rows, onViewBatch, onResolve, onError }) {
  const [editing, setEditing] = useState(null)
  const [note, setNote] = useState('')
  const [saving, setSaving] = useState(false)

  const open = rows.filter((r) => !r.resolved)

  const submit = async (paymentId) => {
    setSaving(true)
    try {
      await onResolve(paymentId, note.trim() || 'Resolved by merchant')
      setEditing(null)
      setNote('')
    } catch (e) {
      onError(errText(e))
    } finally {
      setSaving(false)
    }
  }

  if (rows.length === 0) {
    return (
      <Empty
        glyph="✓"
        tone={STATUS.confirmed.color}
        title="All clear"
        body="No payment has been escalated to merchant review."
      />
    )
  }

  return (
    <div>
      <SectionLabel
        sentence
        right={
          <span className="av-tnum" style={{ ...MONO, color: T.dim }}>
            {rows.length - open.length} resolved
          </span>
        }
      >
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem' }}>
          <Dot color={STATUS.blocked.color} pulse={open.length > 0} />
          {open.length === 0
            ? 'Every escalation has been resolved'
            : `${plural(open.length, 'payment', 'payments')} escalated — automated recovery exhausted, merchant action required`}
        </span>
      </SectionLabel>

      <div style={{ overflowX: 'auto' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <caption className="sr-only">
            Escalated payments awaiting merchant action, with the resolution note once closed.
          </caption>
          <HeadRow
            cols={[
              ['Payment', 'left'],
              ['Batch', 'left'],
              ['Failure class', 'left'],
              ['Strategy', 'left'],
              ['Method', 'left'],
              ['Amount', 'right'],
              ['When', 'right'],
              ['Action', 'right'],
            ]}
          />
          <tbody>
            {rows.map((row, i) => {
              const cm = classMeta(row.failure_class)
              const sm = strategyMeta(row.strategy)
              const done = Boolean(row.resolved)
              const isEditing = editing === row.payment_id
              return (
                <tr
                  key={`${row.payment_id}-${i}`}
                  style={{
                    borderBottom: i === rows.length - 1 && !isEditing ? 'none' : `1px solid ${T.borderSoft}`,
                    opacity: done ? 0.55 : 1,
                  }}
                >
                  <td style={{ ...TD }}>
                    <span
                      style={{
                        ...MONO,
                        color: done ? T.muted : T.text,
                        textDecoration: done ? 'line-through' : 'none',
                      }}
                    >
                      {shortId(row.payment_id)}
                    </span>
                    {done && row.resolution_note && (
                      <span
                        style={{
                          display: 'block',
                          fontSize: '0.68rem',
                          color: T.dim,
                          marginTop: '0.2rem',
                          maxWidth: '22rem',
                        }}
                      >
                        Note: {row.resolution_note}
                      </span>
                    )}
                    {isEditing && (
                      <span style={{ display: 'flex', gap: '0.4rem', marginTop: '0.4rem' }}>
                        <input
                          value={note}
                          // Focus follows the operator's click on "Resolve",
                          // which is exactly where focus should land.
                          // oxlint-disable-next-line jsx-a11y/no-autofocus
                          autoFocus
                          disabled={saving}
                          onChange={(e) => setNote(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') submit(row.payment_id)
                            if (e.key === 'Escape') {
                              setEditing(null)
                              setNote('')
                            }
                          }}
                          placeholder="How was this resolved?"
                          aria-label={`Resolution note for ${row.payment_id}`}
                          style={{
                            flex: 1,
                            minWidth: '11rem',
                            padding: '0.3rem 0.5rem',
                            borderRadius: 'var(--radius-sm)',
                            background: T.surface2,
                            border: `1px solid ${T.borderLit}`,
                            color: T.text,
                            fontFamily: 'var(--font-sans)',
                            fontSize: '0.74rem',
                          }}
                        />
                      </span>
                    )}
                  </td>
                  <td style={TD}>
                    <IdLink
                      label={tail(row.batch_id)}
                      color={T.muted}
                      ariaLabel={`Open batch ${row.batch_id || 'unknown'}`}
                      onClick={() => row.batch_id && onViewBatch(row.batch_id)}
                    />
                  </td>
                  <td style={TD}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                      <Dot color={cm.color} />
                      <span style={{ fontSize: '0.78rem', color: T.text2 }}>{cm.label}</span>
                    </span>
                  </td>
                  <td style={TD}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                      <Dot color={sm.color} />
                      <span style={{ fontSize: '0.78rem', color: T.text2 }}>{sm.label}</span>
                    </span>
                  </td>
                  <td style={{ ...TD, ...MONO, padding: TD.padding, color: T.muted }}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                      <Dot color={methodColor(row.method)} />
                      {row.method || '—'}
                    </span>
                  </td>
                  <td
                    className="av-tnum"
                    style={{ ...TD, ...MONO, padding: TD.padding, textAlign: 'right', color: T.text }}
                  >
                    {row.amount ? inr(row.amount) : '—'}
                  </td>
                  <td
                    style={{ ...TD, textAlign: 'right', color: T.muted, fontSize: '0.74rem' }}
                    title={fmtDateTime(row.timestamp)}
                  >
                    {timeAgo(row.timestamp)}
                  </td>
                  <td style={{ ...TD, textAlign: 'right' }}>
                    {done ? (
                      <Chip color={STATUS.confirmed.color} bg={T.amberWash} border={T.amberRing}>
                        ✓ Resolved
                      </Chip>
                    ) : isEditing ? (
                      <span style={{ display: 'inline-flex', gap: '0.35rem', justifyContent: 'flex-end' }}>
                        <button
                          type="button"
                          disabled={saving}
                          onClick={() => submit(row.payment_id)}
                          style={{
                            padding: '0.28rem 0.7rem',
                            borderRadius: 'var(--radius-sm)',
                            fontSize: '0.72rem',
                            fontWeight: 600,
                            border: 'none',
                            background: T.amber,
                            color: T.onAmber,
                            cursor: saving ? 'progress' : 'pointer',
                            opacity: saving ? 0.6 : 1,
                          }}
                        >
                          {saving ? 'Saving…' : 'Save'}
                        </button>
                        <button
                          type="button"
                          disabled={saving}
                          onClick={() => {
                            setEditing(null)
                            setNote('')
                          }}
                          style={{
                            padding: '0.28rem 0.6rem',
                            borderRadius: 'var(--radius-sm)',
                            fontSize: '0.72rem',
                            background: 'transparent',
                            border: `1px solid ${T.border}`,
                            color: T.muted,
                            cursor: 'pointer',
                          }}
                        >
                          Cancel
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        onClick={() => {
                          setEditing(row.payment_id)
                          setNote('')
                        }}
                        {...hoverBg(T.amberWash2, T.amberWash)}
                        style={{
                          padding: '0.28rem 0.7rem',
                          borderRadius: 'var(--radius-sm)',
                          fontSize: '0.72rem',
                          fontWeight: 600,
                          background: T.amberWash,
                          border: `1px solid ${T.amberRing}`,
                          color: T.amber,
                          cursor: 'pointer',
                        }}
                      >
                        Resolve
                      </button>
                    )}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}

/* ── tab: retry queue ─────────────────────────────────────────────────── */

/** Queue lifecycle. Colours are borrowed from STATUS; labels stay literal. */
const QUEUE_STATUS = {
  pending: { color: STATUS.queued.color, label: 'Pending' },
  processing: { color: STATUS.initiated.color, label: 'Processing' },
  completed: { color: STATUS.confirmed.color, label: 'Completed' },
  failed: { color: STATUS.failed.color, label: 'Failed' },
}
const queueStatus = (s) => QUEUE_STATUS[s] || { color: T.muted, label: s || 'Unknown' }

function QueuePanel({ queue, onViewBatch, onRunNow, running }) {
  const count = (s) => queue.filter((r) => r.status === s).length
  const pending = count('pending')

  return (
    <div>
      <SectionLabel
        sentence
        right={
          <button
            type="button"
            onClick={onRunNow}
            disabled={running}
            {...hoverBg(T.amberWash2, T.amberWash)}
            style={{
              fontSize: '0.7rem',
              fontWeight: 600,
              padding: '0.28rem 0.7rem',
              borderRadius: 'var(--radius-sm)',
              background: T.amberWash,
              border: `1px solid ${T.amberRing}`,
              color: T.amber,
              cursor: running ? 'not-allowed' : 'pointer',
              opacity: running ? 0.5 : 1,
            }}
          >
            ▶ Force run now (dev)
          </button>
        }
      >
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.9rem' }}>
          <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
            <Dot color={STATUS.queued.color} pulse={pending > 0} />
            <span className="av-tnum">{pending} pending</span>
          </span>
          <span className="av-tnum" style={{ color: T.dim }}>
            {count('completed')} completed · {count('failed')} failed
          </span>
        </span>
      </SectionLabel>

      {queue.length === 0 ? (
        <Empty
          glyph="◷"
          title="No retries queued"
          body="Payments held by the cooldown rule are scheduled here automatically."
        />
      ) : (
        <div style={{ overflowX: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <caption className="sr-only">
              Scheduled retry queue — payments waiting out a compliance cooldown.
            </caption>
            <HeadRow
              cols={[
                ['Payment', 'left'],
                ['Attempt', 'right'],
                ['Original batch', 'left'],
                ['Retry', 'left'],
                ['Status', 'left'],
                ['Result batch', 'left'],
              ]}
            />
            <tbody>
              {queue.map((row, i) => {
                const st = queueStatus(row.status)
                const waiting = row.status === 'pending' || row.status === 'processing'
                return (
                  <tr
                    key={row.id ?? `${row.payment_id}-${i}`}
                    style={{ borderBottom: i === queue.length - 1 ? 'none' : `1px solid ${T.borderSoft}` }}
                  >
                    <td style={{ ...TD, ...MONO, padding: TD.padding, color: T.text }}>
                      {shortId(row.payment_id)}
                    </td>
                    <td
                      className="av-tnum"
                      style={{ ...TD, ...MONO, padding: TD.padding, textAlign: 'right', color: T.muted }}
                    >
                      #{row.attempt ?? 1}
                    </td>
                    <td style={TD}>
                      <IdLink
                        label={tail(row.original_batch_id)}
                        color={T.muted}
                        ariaLabel={`Open original batch ${row.original_batch_id || 'unknown'}`}
                        onClick={() => row.original_batch_id && onViewBatch(row.original_batch_id)}
                      />
                    </td>
                    <td
                      className="av-tnum"
                      style={{ ...TD, ...MONO, padding: TD.padding, color: T.text2 }}
                      title={fmtDateTime(waiting ? row.scheduled_for : row.processed_at)}
                    >
                      {waiting ? untilTime(row.scheduled_for) : timeAgo(row.processed_at)}
                    </td>
                    <td style={TD}>
                      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                        <Dot color={st.color} pulse={row.status === 'processing'} />
                        <span style={{ ...MONO, color: T.text2 }}>{st.label}</span>
                      </span>
                    </td>
                    <td style={TD}>
                      {row.result_batch_id ? (
                        <IdLink
                          label={`${tail(row.result_batch_id)} →`}
                          color={T.amber}
                          ariaLabel={`Open result batch ${row.result_batch_id}`}
                          onClick={() => onViewBatch(row.result_batch_id)}
                        />
                      ) : (
                        <span style={{ ...MONO, color: T.dim }}>—</span>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

/* ── the tabbed work panel ────────────────────────────────────────────── */

function WorkPanel({
  history,
  classRows,
  strategyRows,
  escalated,
  queue,
  onViewBatch,
  onRunNow,
  onResolve,
  onError,
  queueRunning,
}) {
  const [tab, setTab] = useState('history')

  const openEscalations = escalated.filter((r) => !r.resolved).length
  const pendingRetries = queue.filter((r) => r.status === 'pending').length

  const TABS = [
    ['history', 'Batch History', 0],
    ['classes', 'By Failure Class', 0],
    ['strategies', 'By Strategy', 0],
    ['escalated', 'Needs Attention', openEscalations],
    ['queue', 'Retry Queue', pendingRetries],
  ]

  return (
    <section
      style={{
        border: `1px solid ${T.border}`,
        borderRadius: 'var(--radius-lg)',
        background: T.surface,
        overflow: 'hidden',
      }}
    >
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '1rem',
          borderBottom: `1px solid ${T.border}`,
          padding: '0 0.6rem',
          overflowX: 'auto',
        }}
      >
        <div role="tablist" aria-label="Recovery views" style={{ display: 'flex' }}>
          {TABS.map(([id, label, badge]) => {
            const active = tab === id
            return (
              <button
                key={id}
                type="button"
                role="tab"
                id={`av-tab-${id}`}
                aria-selected={active}
                aria-controls="av-tabpanel"
                onClick={() => setTab(id)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '0.4rem',
                  padding: '0.7rem 0.9rem',
                  fontSize: '0.78rem',
                  fontWeight: active ? 700 : 500,
                  whiteSpace: 'nowrap',
                  background: 'none',
                  border: 'none',
                  cursor: 'pointer',
                  color: active ? T.amber : T.muted,
                  boxShadow: active ? `inset 0 -2px 0 ${T.amber}` : 'none',
                  transition: 'color 0.15s',
                }}
              >
                {label}
                {badge > 0 && (
                  <span
                    className="av-tnum"
                    style={{
                      fontSize: '0.6rem',
                      fontWeight: 700,
                      padding: '0.05rem 0.35rem',
                      borderRadius: '999px',
                      lineHeight: 1.5,
                      background: T.surface3,
                      color: T.text,
                      border: `1px solid ${T.borderLit}`,
                    }}
                  >
                    {badge}
                  </span>
                )}
              </button>
            )
          })}
        </div>
        {tab === 'history' && history.length > 0 && (
          <span style={{ fontSize: '0.68rem', color: T.dim, paddingRight: '0.6rem', whiteSpace: 'nowrap' }}>
            Select a row for the full breakdown
          </span>
        )}
      </div>

      <div id="av-tabpanel" role="tabpanel" aria-labelledby={`av-tab-${tab}`}>
        {tab === 'history' && <BatchHistoryTable history={history} onViewBatch={onViewBatch} />}
        {tab === 'classes' && <ByClassPanel rows={classRows} />}
        {tab === 'strategies' && <ByStrategyPanel rows={strategyRows} />}
        {tab === 'escalated' && (
          <EscalatedPanel
            rows={escalated}
            onViewBatch={onViewBatch}
            onResolve={onResolve}
            onError={onError}
          />
        )}
        {tab === 'queue' && (
          <QueuePanel
            queue={queue}
            onViewBatch={onViewBatch}
            onRunNow={onRunNow}
            running={queueRunning}
          />
        )}
      </div>
    </section>
  )
}

/* ── live progress: the SSE hook ──────────────────────────────────────── */

const blankProgress = (total, mode) => ({
  batchId: null,
  total,
  index: 0,
  completed: 0,
  initiated: 0,
  confirmed: 0,
  failed: 0,
  blocked: 0,
  heldOut: 0,
  eligible: null,
  amountInitiated: null,
  recoveryRate: null,
  mode: mode || null,
  done: false,
  error: null,
  payments: [],
})

/**
 * Drives both stream flavours: EventSource for the synthetic GET stream and
 * fetch + ReadableStream for the custom POST stream. The state updater is
 * pure — closing the stream and firing `onDone` happen in the event handler,
 * so StrictMode's double-invoked updater can never navigate twice.
 */
function useProgress() {
  const [progress, setProgress] = useState(null)
  const sourceRef = useRef(null)
  const abortRef = useRef(null)
  const timerRef = useRef(null)
  const doneRef = useRef(false)
  const onDoneRef = useRef(null)

  const closeStream = useCallback(() => {
    if (sourceRef.current) {
      sourceRef.current.close()
      sourceRef.current = null
    }
    if (abortRef.current) {
      abortRef.current.abort()
      abortRef.current = null
    }
  }, [])

  const applyEvent = useCallback((ev) => {
    setProgress((prev) => {
      if (!prev) return prev
      const payments = prev.payments.slice()
      const upsert = (id, patch) => {
        const clean = {}
        for (const k of Object.keys(patch)) if (patch[k] !== undefined) clean[k] = patch[k]
        const at = payments.findIndex((p) => p.payment_id === id)
        if (at >= 0) payments[at] = { ...payments[at], ...clean }
        else payments.push({ payment_id: id, ...clean })
      }
      // `index` is which payment an event belongs to — with a concurrent
      // agent pool several are in flight at once, so the highest index seen
      // is the highest payment *started*, not the number finished. Progress
      // must therefore come from the server's `completed` counter, which is
      // stamped on every event and only ever grows.
      const index = Number.isFinite(ev.index) ? Math.max(prev.index, ev.index) : prev.index
      const completed = Number.isFinite(ev.completed)
        ? Math.max(prev.completed, ev.completed)
        : prev.completed

      switch (ev.type) {
        case 'start':
          return {
            ...prev,
            batchId: ev.batch_id ?? prev.batchId,
            total: ev.total ?? prev.total,
            mode: ev.execution_mode ?? prev.mode,
            completed,
          }
        case 'processing':
          upsert(ev.payment_id, {
            index: ev.index,
            method: ev.method,
            amount: ev.amount,
            status: 'processing',
          })
          return { ...prev, index, completed, payments }
        case 'blocked':
          upsert(ev.payment_id, {
            index: ev.index,
            status: 'blocked',
            rule: ev.rule,
            reason: ev.reason,
            scheduled: ev.scheduled,
            retry_in_minutes: ev.retry_in_minutes,
          })
          return { ...prev, index, completed, blocked: prev.blocked + 1, payments }
        case 'classified':
          upsert(ev.payment_id, {
            index: ev.index,
            failure_class: ev.failure_class,
            confidence: ev.confidence,
            reasoning: ev.reasoning,
          })
          return { ...prev, index, completed, payments }
        case 'strategy':
          upsert(ev.payment_id, { index: ev.index, strategy: ev.strategy, plan: ev.reasoning })
          return { ...prev, index, completed, payments }
        case 'result':
          upsert(ev.payment_id, {
            index: ev.index,
            status: ev.initiated ? 'initiated' : 'failed',
            details: ev.details,
            amount: ev.amount,
            entityId: ev.razorpay_entity_id,
            simulated: ev.simulated,
          })
          return {
            ...prev,
            index,
            completed,
            initiated: prev.initiated + (ev.initiated ? 1 : 0),
            failed: prev.failed + (ev.initiated ? 0 : 1),
            payments,
          }
        case 'held_out':
          upsert(ev.payment_id, {
            index: ev.index,
            status: 'holdout',
            details: 'Control group: not contacted, so we can see who pays on their own',
          })
          return { ...prev, index, completed, heldOut: prev.heldOut + 1, payments }
        case 'error':
          upsert(ev.payment_id, { index: ev.index, status: 'error', details: ev.error })
          return { ...prev, index, completed, failed: prev.failed + 1, payments }
        case 'done':
          return {
            ...prev,
            done: true,
            batchId: ev.batch_id ?? prev.batchId,
            total: ev.total ?? prev.total,
            index: ev.total ?? prev.index,
            completed: ev.completed ?? ev.total ?? prev.completed,
            initiated: ev.initiated ?? prev.initiated,
            confirmed: ev.confirmed ?? prev.confirmed,
            failed: ev.failed ?? prev.failed,
            blocked: ev.skipped ?? prev.blocked,
            heldOut: ev.held_out ?? prev.heldOut,
            eligible: ev.eligible ?? prev.eligible,
            amountInitiated: ev.total_amount_initiated ?? prev.amountInitiated,
            recoveryRate: ev.recovery_rate ?? prev.recoveryRate,
            payments,
          }
        default:
          return prev
      }
    })
  }, [])

  /** Side effects live here, outside the updater. Idempotent via `doneRef`. */
  const handleEvent = useCallback(
    (ev) => {
      applyEvent(ev)
      if (ev.type !== 'done' || doneRef.current) return
      doneRef.current = true
      closeStream()
      const batchId = ev.batch_id
      timerRef.current = setTimeout(() => {
        timerRef.current = null
        onDoneRef.current?.(batchId)
      }, 1200)
    },
    [applyEvent, closeStream]
  )

  const failStream = useCallback((message) => {
    if (doneRef.current) return
    doneRef.current = true
    setProgress((prev) => (prev ? { ...prev, done: true, error: message } : prev))
  }, [])

  const start = useCallback(
    (size, onDone, mode) => {
      onDoneRef.current = onDone
      doneRef.current = false
      closeStream()
      setProgress(blankProgress(size, mode))
      const source = new EventSource(`${BASE}/batch/stream?size=${size}`)
      sourceRef.current = source
      source.onmessage = (e) => {
        try {
          handleEvent(JSON.parse(e.data))
        } catch {
          /* keep-alive or a partial frame — ignore */
        }
      }
      source.onerror = () => {
        source.close()
        if (sourceRef.current === source) sourceRef.current = null
        failStream('Stream disconnected before the batch finished')
      }
    },
    [handleEvent, closeStream, failStream]
  )

  const startCustom = useCallback(
    (payments, onDone, mode) => {
      onDoneRef.current = onDone
      doneRef.current = false
      closeStream()
      setProgress(blankProgress(payments.length, mode))
      const ctrl = new AbortController()
      abortRef.current = ctrl
      ;(async () => {
        try {
          const res = await fetch(`${BASE}/batch/stream`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ payments }),
            signal: ctrl.signal,
          })
          if (!res.ok) throw new Error(`${res.status} ${(await res.text()).slice(0, 160)}`)
          const reader = res.body.getReader()
          const dec = new TextDecoder()
          let buf = ''
          let sawDone = false
          for (;;) {
            const { done, value } = await reader.read()
            if (done) break
            buf += dec.decode(value, { stream: true })
            const frames = buf.split('\n\n')
            buf = frames.pop() ?? ''
            for (const frame of frames) {
              for (const raw of frame.split('\n')) {
                const line = raw.trim()
                if (!line.startsWith('data:')) continue
                try {
                  const ev = JSON.parse(line.slice(5))
                  if (ev?.type === 'done') sawDone = true
                  handleEvent(ev)
                } catch {
                  /* comment / keep-alive frame — ignore */
                }
              }
            }
          }
          // The server closed without a terminal `done` frame — the batch
          // died mid-flight. Without this the overlay stays up forever:
          // Escape, the close button and the error footer are all gated on
          // the run having finished.
          if (!sawDone && !ctrl.signal.aborted) {
            failStream('The batch stream ended before the run completed.')
          }
        } catch (e) {
          if (ctrl.signal.aborted) return
          failStream(errText(e))
        }
      })()
    },
    [handleEvent, closeStream, failStream]
  )

  const reset = useCallback(() => {
    if (timerRef.current) {
      clearTimeout(timerRef.current)
      timerRef.current = null
    }
    closeStream()
    doneRef.current = false
    onDoneRef.current = null
    setProgress(null)
  }, [closeStream])

  useEffect(
    () => () => {
      if (timerRef.current) clearTimeout(timerRef.current)
      closeStream()
    },
    [closeStream]
  )

  return { progress, start, startCustom, reset }
}

/* ── live progress: the overlay ───────────────────────────────────────── */

const LINE_STATE = {
  processing: { label: 'Working', color: T.amber },
  blocked: { label: STATUS.blocked.label, color: STATUS.blocked.color, glyph: '⊘' },
  initiated: { label: STATUS.initiated.label, color: STATUS.initiated.color, glyph: '✓' },
  failed: { label: STATUS.failed.label, color: STATUS.failed.color, glyph: '✕' },
  error: { label: 'Error', color: STATUS.failed.color, glyph: '✕' },
  holdout: { label: 'Held out (control)', color: STATUS.holdout.color, glyph: '◌' },
}

function PaymentLine({ p, total }) {
  const state = LINE_STATE[p.status] || { label: 'Queued', color: STATUS.queued.color, glyph: '·' }
  const cm = p.failure_class ? classMeta(p.failure_class) : null
  const sm = p.strategy ? strategyMeta(p.strategy) : null

  return (
    <div
      className="av-rise"
      style={{
        display: 'flex',
        gap: '0.6rem',
        alignItems: 'flex-start',
        padding: '0.6rem 0',
        borderBottom: `1px solid ${T.borderSoft}`,
      }}
    >
      <div
        style={{
          width: '1rem',
          display: 'flex',
          justifyContent: 'center',
          marginTop: '0.15rem',
          flexShrink: 0,
        }}
      >
        {p.status === 'processing' ? (
          <Spinner />
        ) : (
          <span aria-hidden="true" style={{ color: state.color, fontSize: '0.85rem', lineHeight: 1 }}>
            {state.glyph}
          </span>
        )}
      </div>

      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', flexWrap: 'wrap' }}>
          <span style={{ ...MONO, color: p.status === 'initiated' ? T.amber : T.text }}>
            {shortId(p.payment_id)}
          </span>
          {p.method && (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Dot color={methodColor(p.method)} />
              <span style={{ fontSize: '0.7rem', color: T.muted }}>{p.method}</span>
            </span>
          )}
          {p.amount != null && (
            <span className="av-tnum" style={{ ...MONO, color: T.text2 }}>
              {inr(p.amount)}
            </span>
          )}
          <span style={{ marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: '0.5rem' }}>
            <span style={{ fontSize: '0.68rem', fontWeight: 600, color: state.color }}>
              {state.label}
            </span>
            <span className="av-tnum" style={{ ...MONO, color: T.dim }}>
              [{p.index ?? '?'}/{total || '?'}]
            </span>
          </span>
        </div>

        {p.status === 'blocked' && (
          <p style={{ fontSize: '0.7rem', color: T.muted, margin: '0.2rem 0 0' }}>
            <span style={{ ...MONO, color: STATUS.blocked.color }}>{p.rule || 'stopping_rule'}</span>
            {p.reason ? ` · ${p.reason}` : ''}
            {p.scheduled && (
              <span style={{ color: STATUS.queued.color, marginLeft: '0.35rem' }}>
                · auto-retry in {p.retry_in_minutes ?? '?'}m
              </span>
            )}
          </p>
        )}

        {(cm || sm) && (
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '0.4rem',
              flexWrap: 'wrap',
              margin: '0.2rem 0 0',
            }}
          >
            {cm && (
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
                <Dot color={cm.color} />
                <span style={{ fontSize: '0.71rem', color: T.text2 }}>{cm.label}</span>
                {p.confidence != null && (
                  <span className="av-tnum" style={{ ...MONO, color: T.dim }}>
                    {Math.round(pct(p.confidence * 100))}%
                  </span>
                )}
              </span>
            )}
            {sm && (
              <>
                <span aria-hidden="true" style={{ color: T.dim, fontSize: '0.71rem' }}>
                  →
                </span>
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
                  <Dot color={sm.color} />
                  <span
                    style={{
                      fontSize: '0.71rem',
                      fontWeight: 600,
                      color: p.status === 'initiated' ? T.amber : T.text2,
                    }}
                  >
                    {sm.label}
                  </span>
                </span>
              </>
            )}
            {p.simulated && <Chip color={T.muted} bg={T.surface3} border={T.borderLit}>simulated</Chip>}
          </div>
        )}

        {p.details && p.status !== 'processing' && (
          <p
            style={{
              fontSize: '0.7rem',
              margin: '0.2rem 0 0',
              color: p.status === 'initiated' ? T.muted : STATUS.failed.color,
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
            }}
            title={String(p.details)}
          >
            {p.details}
            {p.entityId ? ` · ${p.entityId}` : ''}
          </p>
        )}
      </div>
    </div>
  )
}

function ProgressOverlay({ progress, onDismiss }) {
  const listRef = useRef(null)
  const done = progress.done
  const bar = progress.total > 0 ? pct((progress.completed / progress.total) * 100) : 0

  useEffect(() => {
    if (listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight
  }, [progress.payments.length, progress.completed])

  // Escape closes the dialog, but only once the batch has actually finished —
  // a run in flight must not be dismissable by a stray keypress.
  useEffect(() => {
    if (!done) return undefined
    const onKey = (e) => {
      if (e.key === 'Escape') onDismiss()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [done, onDismiss])

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Batch progress"
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 80,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
      }}
    >
      <div
        aria-hidden="true"
        style={{
          position: 'absolute',
          inset: 0,
          background: T.bg,
          opacity: 0.86,
          backdropFilter: 'blur(5px)',
        }}
      />

      <div
        style={{
          position: 'relative',
          width: '100%',
          maxWidth: '40rem',
          borderRadius: 'var(--radius-lg)',
          background: T.surface,
          border: `1px solid ${T.borderLit}`,
          boxShadow: 'var(--shadow-lg)',
          overflow: 'hidden',
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: '0.9rem 1.15rem',
            borderBottom: `1px solid ${T.border}`,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '1rem',
            flexWrap: 'wrap',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', minWidth: 0 }}>
            {done ? (
              <span aria-hidden="true" style={{ color: progress.error ? STATUS.failed.color : T.amber }}>
                {progress.error ? '✕' : '✓'}
              </span>
            ) : (
              <Spinner size={15} />
            )}
            <h2
              style={{
                fontFamily: 'var(--font-display)',
                fontSize: '1.02rem',
                fontWeight: 700,
                color: T.text,
              }}
            >
              {progress.error
                ? 'Batch interrupted'
                : done
                  ? 'Batch complete'
                  : `Working a batch of ${progress.total}`}
            </h2>
            {progress.batchId && (
              <span style={{ ...MONO, color: T.muted }}>{progress.batchId}</span>
            )}
            {progress.mode === 'live' ? (
              <Chip color={T.amber} bg={T.amberWash} border={T.amberRing}>
                <Dot color={T.amber} pulse />
                LIVE
              </Chip>
            ) : (
              <Chip color={T.text2} bg={T.surface3} border={T.borderLit}>
                SIMULATION
              </Chip>
            )}
          </div>

          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '0.8rem',
              fontSize: '0.7rem',
              flexWrap: 'wrap',
            }}
          >
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Dot color={STATUS.initiated.color} />
              <span className="av-tnum" style={{ color: T.amber, fontWeight: 600 }}>
                {progress.initiated} initiated
              </span>
            </span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
              <Dot color={STATUS.blocked.color} />
              <span className="av-tnum" style={{ color: T.muted }}>
                {progress.blocked} blocked
              </span>
            </span>
            {progress.heldOut > 0 && (
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
                <Dot color={STATUS.holdout.color} />
                <span className="av-tnum" style={{ color: T.muted }}>
                  {progress.heldOut} held out
                </span>
              </span>
            )}
            {progress.failed > 0 && (
              <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.3rem' }}>
                <Dot color={STATUS.failed.color} />
                <span className="av-tnum" style={{ color: STATUS.failed.color }}>
                  {progress.failed} failed
                </span>
              </span>
            )}
            {done && (
              <button
                type="button"
                onClick={onDismiss}
                aria-label="Close batch progress"
                {...hoverBg(T.surface3, T.surface2)}
                style={{
                  padding: '0.24rem 0.6rem',
                  borderRadius: 'var(--radius-sm)',
                  fontSize: '0.7rem',
                  fontWeight: 600,
                  background: T.surface2,
                  border: `1px solid ${T.borderLit}`,
                  color: T.text2,
                  cursor: 'pointer',
                }}
              >
                ✕ Close
              </button>
            )}
          </div>
        </div>

        {/* Progress bar — length is the only encoding; the count is the label. */}
        <div style={{ padding: '0.8rem 1.15rem', borderBottom: `1px solid ${T.borderSoft}` }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.8rem' }}>
            <div
              role="progressbar"
              aria-label="Payments processed"
              aria-valuemin={0}
              aria-valuemax={progress.total || 0}
              aria-valuenow={done ? progress.total : progress.completed}
              style={{ flex: 1, height: '6px', borderRadius: '2px', background: T.surface3 }}
            >
              <div
                className={done ? undefined : 'av-shimmer'}
                style={{
                  height: '100%',
                  width: `${done ? 100 : bar}%`,
                  borderRadius: '0 3px 3px 0',
                  transition: 'width 0.4s ease',
                  ...(done ? { background: progress.error ? T.terra : T.amber } : {}),
                }}
              />
            </div>
            <span
              className="av-tnum"
              style={{ ...MONO, color: T.amber, minWidth: '3.4rem', textAlign: 'right' }}
            >
              {done ? progress.total : progress.completed}/{progress.total}
            </span>
          </div>
          {progress.error && (
            <p style={{ fontSize: '0.72rem', color: STATUS.failed.color, margin: '0.5rem 0 0' }}>
              {progress.error}
            </p>
          )}
        </div>

        {/* Live log */}
        <div ref={listRef} style={{ maxHeight: '21rem', overflowY: 'auto', padding: '0 1.15rem' }}>
          {progress.payments.length === 0 ? (
            <p style={{ padding: '2.5rem 0', textAlign: 'center', fontSize: '0.75rem', color: T.dim }}>
              Opening the stream…
            </p>
          ) : (
            progress.payments.map((p) => (
              <PaymentLine key={p.payment_id} p={p} total={progress.total} />
            ))
          )}
        </div>

        {/* Footer */}
        {done && progress.error && (
          <div
            style={{
              padding: '0.7rem 1.15rem',
              borderTop: `1px solid ${T.border}`,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: '1rem',
              flexWrap: 'wrap',
              background: T.surface2,
            }}
          >
            <span style={{ fontSize: '0.72rem', color: T.muted }}>
              The batch may have partially completed — check Batch History.
            </span>
            <button
              type="button"
              onClick={onDismiss}
              onMouseEnter={(e) => {
                e.currentTarget.style.background = T.amberLit
              }}
              onMouseLeave={(e) => {
                e.currentTarget.style.background = T.amber
              }}
              style={{
                padding: '0.4rem 0.9rem',
                borderRadius: 'var(--radius-sm)',
                fontSize: '0.78rem',
                fontWeight: 700,
                border: 'none',
                background: T.amber,
                color: T.onAmber,
                cursor: 'pointer',
              }}
            >
              Back to console
            </button>
          </div>
        )}

        {done && !progress.error && (
          <div
            style={{
              padding: '0.7rem 1.15rem',
              borderTop: `1px solid ${T.border}`,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: '1rem',
              flexWrap: 'wrap',
              background: T.surface2,
            }}
          >
            <span className="av-tnum" style={{ fontSize: '0.72rem', color: T.text2 }}>
              {progress.eligible != null && <>{progress.eligible} eligible · </>}
              {progress.confirmed > 0 && <>{progress.confirmed} webhook-confirmed · </>}
              {progress.amountInitiated != null && <>{inrCompact(progress.amountInitiated)} attempted · </>}
              {progress.recoveryRate != null && (
                <strong style={{ color: T.amber }}>{pctText(progress.recoveryRate)} recovery rate</strong>
              )}
            </span>
            <span style={{ fontSize: '0.72rem', color: T.muted }}>Opening the batch report…</span>
          </div>
        )}
      </div>
    </div>
  )
}

/* ── page ─────────────────────────────────────────────────────────────── */

export default function Dashboard({ onViewBatch, onHome }) {
  const [config, setConfig] = useState(null)
  const [overview, setOverview] = useState(null)
  const [history, setHistory] = useState([])
  const [classRows, setClassRows] = useState([])
  const [strategyRows, setStrategyRows] = useState([])
  const [escalated, setEscalated] = useState([])
  const [queue, setQueue] = useState([])
  const [lift, setLift] = useState(null)
  const [diagnosis, setDiagnosis] = useState(null)
  const [outbox, setOutbox] = useState([])
  const [report, setReport] = useState(null)

  const [size, setSize] = useState(null)
  const [sizeError, setSizeError] = useState(false)
  const [error, setError] = useState(null)
  const [showCustomModal, setShowCustomModal] = useState(false)
  const [queueRunning, setQueueRunning] = useState(false)

  const { progress, start, startCustom, reset } = useProgress()

  const asList = (v) => (Array.isArray(v) ? v : [])

  const refresh = useCallback(async () => {
    const results = await Promise.allSettled([
      get('/batch/history'),
      get('/analytics/overview'),
      get('/analytics/by-class'),
      get('/analytics/by-strategy'),
      get('/escalated'),
      get('/scheduler/queue'),
      get('/analytics/lift'),
      get('/analytics/diagnosis'),
      get('/outbox?limit=12'),
      get('/insights/report?days=7'),
    ])
    const [h, o, c, s, e, q, l, d, m, r] = results
    if (h.status === 'fulfilled') setHistory(asList(h.value))
    if (o.status === 'fulfilled') setOverview(o.value)
    if (c.status === 'fulfilled') setClassRows(asList(c.value))
    if (s.status === 'fulfilled') setStrategyRows(asList(s.value))
    if (e.status === 'fulfilled') setEscalated(asList(e.value))
    if (q.status === 'fulfilled') setQueue(asList(q.value))
    if (l.status === 'fulfilled') setLift(l.value)
    if (d.status === 'fulfilled') setDiagnosis(d.value)
    if (m.status === 'fulfilled') setOutbox(asList(m.value))
    // Keep a note Claude already wrote while the data under it is unchanged.
    if (r.status === 'fulfilled')
      setReport((prev) =>
        prev?.note?.written_by === 'ai' && prev.facts?.payments === r.value?.facts?.payments
          ? prev
          : r.value
      )
    const bad = results.find((res) => res.status === 'rejected')
    setError(bad ? errText(bad.reason) : null)
  }, [])

  useEffect(() => {
    // Initial load of the four dashboard queues. `refresh` is a stable
    // useCallback and settles every fetch before touching state.
    // oxlint-disable-next-line react/set-state-in-effect
    refresh()
  }, [refresh])

  useEffect(() => {
    let alive = true
    get('/config')
      .then((c) => {
        if (alive) setConfig(c)
      })
      .catch(() => {})
    return () => {
      alive = false
    }
  }, [])

  const afterBatch = useCallback(
    (batchId) => {
      refresh()
      reset()
      if (batchId) onViewBatch(batchId)
    },
    [refresh, reset, onViewBatch]
  )

  /**
   * Terminal-state escape hatch for the overlay. Cancels the pending
   * auto-navigation and refetches, so a stream that died mid-batch still
   * leaves the partially-written batch visible in Batch History.
   */
  const handleDismiss = useCallback(() => {
    reset()
    refresh()
  }, [reset, refresh])

  const busy = progress !== null
  const mode = config?.execution_mode || 'simulation'
  const live = mode === 'live'
  const rules = config?.stopping_rules

  const handleRun = () => {
    if (!size) {
      setSizeError(true)
      setTimeout(() => setSizeError(false), 1800)
      return
    }
    setError(null)
    start(size, afterBatch, mode)
  }

  const handleCustomRun = (payments) => {
    setShowCustomModal(false)
    setError(null)
    startCustom(payments, afterBatch, mode)
  }

  const handleRunNow = async () => {
    setQueueRunning(true)
    try {
      await post('/dev/scheduler/run-now')
      await refresh()
    } catch (e) {
      setError(errText(e))
    } finally {
      setQueueRunning(false)
    }
  }

  const handleResolve = useCallback(
    async (paymentId, note) => {
      await post(`/escalated/${encodeURIComponent(paymentId)}/resolve`, { note })
      await refresh()
    },
    [refresh]
  )

  const handleWriteNote = useCallback(async () => {
    const fresh = await post('/insights/note?days=7')
    setReport(fresh)
  }, [])

  const ov = overview || {}
  const batchCount = ov.batches ?? history.length

  return (
    <div style={{ minHeight: '100vh', color: T.text, fontFamily: 'var(--font-sans)' }}>
      {showCustomModal && (
        <CustomBatchModal onClose={() => setShowCustomModal(false)} onRun={handleCustomRun} />
      )}

      {/* ── Nav ─────────────────────────────────────────────────────── */}
      <nav
        style={{
          position: 'sticky',
          top: 0,
          zIndex: 40,
          background: T.surface,
          borderBottom: `1px solid ${T.border}`,
          backdropFilter: 'blur(10px)',
        }}
      >
        <div
          style={{
            maxWidth: '82rem',
            margin: '0 auto',
            padding: '0 1.5rem',
            height: '3.5rem',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '1rem',
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.7rem', minWidth: 0 }}>
            <button
              type="button"
              onClick={onHome}
              aria-label="Aviato — back to the overview"
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: '0.55rem',
                background: 'none',
                border: 'none',
                padding: 0,
                cursor: 'pointer',
              }}
            >
              <Mark size={22} />
              <span
                style={{
                  fontFamily: 'var(--font-display)',
                  fontSize: '1.2rem',
                  fontWeight: 700,
                  letterSpacing: '-0.02em',
                  color: T.text,
                }}
              >
                Aviato
              </span>
            </button>
            <span aria-hidden="true" style={{ color: T.borderLit }}>
              /
            </span>
            <span style={{ fontSize: '0.76rem', color: T.muted, whiteSpace: 'nowrap' }}>
              AI Revenue Recovery
            </span>
          </div>

          <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
            {error && (
              <span
                role="status"
                style={{
                  fontSize: '0.7rem',
                  padding: '0.25rem 0.6rem',
                  borderRadius: 'var(--radius-sm)',
                  color: STATUS.failed.color,
                  background: T.terraWash,
                  border: `1px solid ${T.terraRing}`,
                  maxWidth: '22rem',
                  overflow: 'hidden',
                  textOverflow: 'ellipsis',
                  whiteSpace: 'nowrap',
                }}
                title={error}
              >
                {error}
              </span>
            )}
            <span title={config?.model ? `Model: ${config.model}` : 'Execution mode'}>
              <Chip
                color={live ? T.amber : T.text2}
                bg={live ? T.amberWash : T.surface3}
                border={live ? T.amberRing : T.borderLit}
              >
                <Dot color={live ? T.amber : STATUS.blocked.color} pulse={live} />
                {live ? 'LIVE EXECUTION' : 'SIMULATION'}
              </Chip>
            </span>
            <span className="av-tnum" style={{ fontSize: '0.72rem', color: T.muted, whiteSpace: 'nowrap' }}>
              {plural(batchCount, 'batch', 'batches')} run
            </span>
          </div>
        </div>
      </nav>

      {progress && <ProgressOverlay progress={progress} onDismiss={handleDismiss} />}

      <main
        style={{
          maxWidth: '82rem',
          margin: '0 auto',
          padding: '2.25rem 1.5rem 4rem',
          display: 'flex',
          flexDirection: 'column',
          gap: '2rem',
        }}
      >
        {/* ── Heading ────────────────────────────────────────────────── */}
        <header>
          <p
            style={{
              ...MONO,
              color: T.amber,
              letterSpacing: '0.16em',
              textTransform: 'uppercase',
              margin: 0,
            }}
          >
            Detect · Diagnose · Intervene · Audit
          </p>
          <h1
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: 'clamp(2rem, 4.5vw, 2.9rem)',
              fontWeight: 700,
              letterSpacing: '-0.03em',
              lineHeight: 1.05,
              color: T.text,
              margin: '0.4rem 0 0',
            }}
          >
            Recovery console
          </h1>
          <p style={{ fontSize: '0.88rem', color: T.muted, margin: '0.5rem 0 0', maxWidth: '46rem' }}>
            Feed the agent a batch of failed, abandoned or lapsed payments. It classifies each
            failure, picks a recovery play inside the compliance bounds, executes it, and writes
            every decision to the audit trail.
          </p>
        </header>

        {/* ── Run a batch ────────────────────────────────────────────── */}
        <section
          style={{
            border: `1px solid ${T.border}`,
            borderRadius: 'var(--radius-lg)',
            background: T.surface,
          }}
        >
          <SectionLabel
            right={
              rules ? (
                <span className="av-tnum" style={{ ...MONO, color: T.dim, whiteSpace: 'nowrap' }}>
                  max {rules.max_retries} retries · {rules.cooldown_minutes}m cooldown ·{' '}
                  {inr(rules.min_amount_paise)} floor · {rules.max_age_hours}h window
                </span>
              ) : null
            }
          >
            Run a batch
          </SectionLabel>

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(20rem, 1fr))',
            }}
          >
            {/* Synthetic */}
            <div style={{ padding: '1.35rem 1.15rem', borderRight: `1px solid ${T.border}` }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginBottom: '0.4rem' }}>
                <h2
                  style={{
                    fontFamily: 'var(--font-display)',
                    fontSize: '1.08rem',
                    fontWeight: 700,
                    color: T.text,
                  }}
                >
                  Synthetic batch
                </h2>
                <Chip>demo</Chip>
              </div>
              <p style={{ fontSize: '0.79rem', color: T.muted, margin: '0 0 1.1rem', lineHeight: 1.55 }}>
                Generated failed payments spanning every failure type — UPI, card, netbanking,
                mandate and checkout abandonment.
              </p>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
                <SizeDropdown
                  value={size}
                  onChange={(v) => {
                    setSize(v)
                    setSizeError(false)
                  }}
                  options={SIZES}
                  disabled={busy}
                  highlight={sizeError}
                />
                <button
                  type="button"
                  onClick={handleRun}
                  disabled={busy}
                  onMouseEnter={(e) => {
                    if (!busy) e.currentTarget.style.background = T.amberLit
                  }}
                  onMouseLeave={(e) => {
                    if (!busy) e.currentTarget.style.background = T.amber
                  }}
                  style={{
                    flex: 1,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: '0.45rem',
                    padding: '0.6rem 1rem',
                    borderRadius: 'var(--radius-sm)',
                    fontSize: '0.84rem',
                    fontWeight: 700,
                    border: 'none',
                    cursor: busy ? 'not-allowed' : 'pointer',
                    background: busy ? T.surface3 : T.amber,
                    color: busy ? T.muted : T.onAmber,
                    transition: 'background 0.15s',
                  }}
                >
                  <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                    <polygon points="5,3 19,12 5,21" />
                  </svg>
                  {busy ? 'Running…' : 'Run batch'}
                </button>
              </div>
              {sizeError && (
                <p role="alert" style={{ fontSize: '0.71rem', color: T.terraLit, margin: '0.5rem 0 0' }}>
                  Pick a batch size first.
                </p>
              )}
            </div>

            {/* Custom */}
            <div style={{ padding: '1.35rem 1.15rem', background: T.amberGlow }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem', marginBottom: '0.4rem' }}>
                <h2
                  style={{
                    fontFamily: 'var(--font-display)',
                    fontSize: '1.08rem',
                    fontWeight: 700,
                    color: T.text,
                  }}
                >
                  Custom batch
                </h2>
                <Chip color={T.amber} bg={T.amberWash} border={T.amberRing}>
                  your data
                </Chip>
              </div>
              <p style={{ fontSize: '0.79rem', color: T.muted, margin: '0 0 1.1rem', lineHeight: 1.55 }}>
                Paste a JSON array or upload a CSV of real payment records. The agent classifies and
                acts on each row under the same stopping rules.
              </p>
              <button
                type="button"
                onClick={() => setShowCustomModal(true)}
                disabled={busy}
                onMouseEnter={(e) => {
                  if (!busy) e.currentTarget.style.background = T.amberWash
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.background = 'transparent'
                }}
                style={{
                  width: '100%',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: '0.45rem',
                  padding: '0.6rem 1rem',
                  borderRadius: 'var(--radius-sm)',
                  fontSize: '0.84rem',
                  fontWeight: 700,
                  background: 'transparent',
                  color: busy ? T.muted : T.amber,
                  border: `1px solid ${busy ? T.border : T.amberRing}`,
                  cursor: busy ? 'not-allowed' : 'pointer',
                  transition: 'background 0.15s',
                }}
              >
                <svg
                  width="12"
                  height="12"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2.4"
                  strokeLinecap="round"
                  aria-hidden="true"
                >
                  <path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M17 8l-5-5-5 5M12 3v12" />
                </svg>
                Upload / paste payments
              </button>
            </div>
          </div>
        </section>

        {/* ── Lifetime ledger ───────────────────────────────────────── */}
        <section
          aria-label="Lifetime recovery figures"
          style={{ display: 'flex', flexDirection: 'column', gap: '0.75rem' }}
        >
          <div
            style={{
              display: 'grid',
              gap: '0.75rem',
              gridTemplateColumns: 'repeat(auto-fit, minmax(13rem, 1fr))',
            }}
          >
            <StatTile
              label="Payments processed"
              value={(ov.payments ?? 0).toLocaleString('en-IN')}
              sub={`across ${plural(batchCount, 'batch', 'batches')} · ${ov.skipped ?? 0} skipped by rule`}
            />
            <StatTile
              label="Actions initiated"
              value={(ov.initiated ?? 0).toLocaleString('en-IN')}
              sub={`${inrCompact(ov.amount_initiated)} attempted`}
              tone="amber"
            />
            <StatTile
              label="Webhook confirmed"
              value={(ov.confirmed ?? 0).toLocaleString('en-IN')}
              sub={`${inrCompact(ov.amount_confirmed)} captured · ${pctText(ov.confirmation_rate)} of initiated`}
              tone="amber"
            />
            <StatTile
              label="Initiation rate"
              value={pctText(ov.initiation_rate)}
              sub={`of ${(ov.eligible ?? 0).toLocaleString('en-IN')} eligible payments`}
              tone="amber"
            />
            <StatTile
              label="False escalation rate"
              value={pctText(ov.false_escalation_rate)}
              sub="Sent to a human with no attempt made — lower is better"
              tone="watch"
            />
          </div>

          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: '1.1rem',
              flexWrap: 'wrap',
              padding: '0.6rem 1.05rem',
              borderRadius: 'var(--radius)',
              border: `1px solid ${T.border}`,
              background: T.surface,
              fontSize: '0.72rem',
              color: T.muted,
            }}
          >
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <Dot color={STATUS.blocked.color} />
              <span className="av-tnum">
                {(ov.blocked_by_rule ?? 0).toLocaleString('en-IN')} blocked by a stopping rule
              </span>
            </span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <Dot color={STATUS.queued.color} />
              <span className="av-tnum">
                {pctText(ov.escalation_rate)} escalated to merchant review
              </span>
            </span>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
              <Dot color={STATUS.confirmed.color} />
              <span className="av-tnum">{pctText(ov.confirmation_rate)} webhook confirmation</span>
            </span>
            {config?.model && (
              <span style={{ marginLeft: 'auto', ...MONO, color: T.dim, whiteSpace: 'nowrap' }}>
                classifier: {config.model}
                {config.razorpay_configured ? ' · razorpay keys loaded' : ' · razorpay keys absent'}
              </span>
            )}
          </div>
        </section>

        {/* ── Is it working? ─────────────────────────────────────────── */}
        <section
          aria-label="Results and insights"
          style={{
            display: 'grid',
            gap: '0.75rem',
            gridTemplateColumns: 'repeat(auto-fit, minmax(min(100%, 30rem), 1fr))',
            alignItems: 'stretch',
          }}
        >
          <LiftPanel lift={lift} />
          <DiagnosisPanel diagnosis={diagnosis} />
          <MerchantNotePanel
            report={report}
            aiAvailable={Boolean(config?.claude_configured)}
            onWrite={handleWriteNote}
          />
          <OutboxPanel messages={outbox} emailConfigured={Boolean(config?.email?.configured)} />
        </section>

        {/* ── Work queues ───────────────────────────────────────────── */}
        <WorkPanel
          history={history}
          classRows={classRows}
          strategyRows={strategyRows}
          escalated={escalated}
          queue={queue}
          onViewBatch={onViewBatch}
          onRunNow={handleRunNow}
          onResolve={handleResolve}
          onError={setError}
          queueRunning={queueRunning}
        />
      </main>
    </div>
  )
}
