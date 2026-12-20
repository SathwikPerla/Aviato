import { useEffect, useMemo, useRef, useState } from 'react'
import { api, ApiError } from '../api'
import { T, STATUS, methodColor, classMeta, inr } from '../theme'

/* ───────────────────────────────────────────────────────────────
   Bring-your-own-data batch.

   The operator pastes (or drops) a CSV / JSON list of failed
   payments, we validate it client-side against the same shape the
   backend's PaymentRecord expects, forecast which rows a stopping
   rule will block, then hand the clean array to onRun().
   ─────────────────────────────────────────────────────────────── */

/** Mirrors config.STOPPING_RULES on the server — the gate forecast below
 *  is advisory; the backend re-checks every rule before it acts. */
const RULES = {
  maxRetries: 4,
  cooldownMinutes: 45,
  minAmountPaise: 1500, // ₹15 floor
  maxAgeHours: 96,
}

/** Server cap for one custom batch (stopping_rules.max_batch_size). */
const MAX_PAYMENTS = 200

const PREVIEW_ROWS = 8
const MAX_SHOWN_ERRORS = 6

const CSV_COLUMNS = [
  'method',
  'amount',
  'status',
  'error_code',
  'error_description',
  'error_reason',
  'error_source',
  'error_step',
  'bank',
  'customer_name',
  'customer_email',
  'customer_language',
  'retry_count',
  'last_retry_at',
  'created_at',
]

/* ── time helpers ─────────────────────────────────────────────── */

/** Naive local ISO (`2026-09-07T14:03:22`) — no `Z`, no offset. The server's
 *  `_parse_ts` accepts naive, `Z`-suffixed and offset timestamps alike (all
 *  are normalised to aware UTC before the cooldown / age math), so this is
 *  just a readable default for the example batch, not a requirement. */
function localIso(date) {
  const p = (n) => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${p(date.getMonth() + 1)}-${p(date.getDate())}` +
    `T${p(date.getHours())}:${p(date.getMinutes())}:${p(date.getSeconds())}`
  )
}

const minutesAgo = (m) => localIso(new Date(Date.now() - m * 60_000))
const hoursAgo = (h) => minutesAgo(h * 60)

/* ── example data ─────────────────────────────────────────────── */

/**
 * Eight rows: one per failure class the classifier knows, plus two rows
 * that are designed to trip a compliance gate so the demo exercises the
 * blocked → audit path rather than only the happy path.
 */
function exampleRows() {
  return [
    {
      // → bank_timeout
      method: 'netbanking',
      amount: 289900,
      status: 'failed',
      error_code: 'GATEWAY_ERROR',
      error_description: 'Bank gateway timed out, no response from issuer',
      retry_count: 0,
      last_retry_at: '',
      created_at: hoursAgo(2),
    },
    {
      // → upi_failure
      method: 'upi',
      amount: 74900,
      status: 'failed',
      error_code: 'BAD_REQUEST_ERROR',
      error_description: 'UPI collect request expired — payer never approved',
      retry_count: 0,
      last_retry_at: '',
      created_at: hoursAgo(4),
    },
    {
      // → card_decline (retried once, well outside the cooldown window)
      method: 'card',
      amount: 459900,
      status: 'failed',
      error_code: 'BAD_REQUEST_ERROR',
      error_description: 'Card declined by issuing bank, insufficient funds',
      retry_count: 1,
      last_retry_at: hoursAgo(3),
      created_at: hoursAgo(6),
    },
    {
      // → checkout_abandon
      method: 'upi',
      amount: 129900,
      status: 'created',
      error_code: '',
      error_description: 'Customer left checkout before authorising the payment',
      retry_count: 0,
      last_retry_at: '',
      created_at: hoursAgo(9),
    },
    {
      // → subscription_lapse
      method: 'subscription',
      amount: 99900,
      status: 'failed',
      error_code: 'BAD_REQUEST_ERROR',
      error_description: 'Subscription renewal failed — stored card has expired',
      retry_count: 1,
      last_retry_at: hoursAgo(11),
      created_at: hoursAgo(12),
    },
    {
      // → mandate_failure (quoted comma — exercises the CSV parser)
      method: 'nach',
      amount: 189900,
      status: 'failed',
      error_code: 'BAD_REQUEST_ERROR',
      error_description: 'NACH debit failed, insufficient funds in mandate account',
      retry_count: 0,
      last_retry_at: '',
      created_at: hoursAgo(20),
    },
    {
      // blocked: below the ₹15 recovery floor
      method: 'upi',
      amount: 500,
      status: 'failed',
      error_code: 'BAD_REQUEST_ERROR',
      error_description: 'UPI AutoPay top-up of ₹5 failed',
      retry_count: 0,
      last_retry_at: '',
      created_at: hoursAgo(1),
    },
    {
      // blocked: retried 6 minutes ago, cooldown is 45 minutes
      method: 'card',
      amount: 249900,
      status: 'failed',
      error_code: 'GATEWAY_ERROR',
      error_description: 'Gateway timeout on the previous retry attempt',
      retry_count: 1,
      last_retry_at: minutesAgo(6),
      created_at: hoursAgo(1),
    },
  ]
}

/** RFC4180 quoting on the way out, so the example round-trips through
 *  our own parser. */
function csvCell(value) {
  const s = value === null || value === undefined ? '' : String(value)
  return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

function exampleCsv() {
  const rows = exampleRows()
  return [
    CSV_COLUMNS.join(','),
    ...rows.map((r) => CSV_COLUMNS.map((c) => csvCell(r[c])).join(',')),
  ].join('\n')
}

function exampleJson() {
  const rows = exampleRows().map((r) => {
    const out = { ...r }
    if (!out.error_code) delete out.error_code
    if (!out.last_retry_at) delete out.last_retry_at
    return out
  })
  return JSON.stringify(rows, null, 2)
}

/* ── CSV parsing ──────────────────────────────────────────────── */

/**
 * RFC4180-ish scanner over the *whole* document. Handles quoted fields
 * containing commas, escaped `""` pairs, embedded newlines, and CRLF /
 * CR line endings. Returns records tagged with the 1-based source line
 * they start on, so validation errors can point at the right row.
 */
function splitCsvRecords(text) {
  const records = []
  let field = ''
  let row = []
  let line = 1
  let recordLine = 1
  let inQuotes = false
  let touched = false

  const endField = () => {
    row.push(field)
    field = ''
  }
  const endRecord = () => {
    endField()
    const blank = row.every((c) => c.trim() === '')
    if (!blank) records.push({ cells: row, line: recordLine })
    row = []
    touched = false
    recordLine = line
  }

  for (let i = 0; i < text.length; i++) {
    const ch = text[i]

    if (!touched) {
      recordLine = line
      touched = true
    }

    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          field += '"'
          i++
        } else {
          inQuotes = false
        }
      } else {
        if (ch === '\n') line++
        field += ch
      }
      continue
    }

    if (ch === '"') {
      inQuotes = true
      continue
    }
    if (ch === ',') {
      endField()
      continue
    }
    if (ch === '\r') {
      if (text[i + 1] === '\n') i++
      line++
      endRecord()
      continue
    }
    if (ch === '\n') {
      line++
      endRecord()
      continue
    }
    field += ch
  }

  if (touched || field !== '' || row.length) endRecord()
  return records
}

/* ── validation ───────────────────────────────────────────────── */

const INT_RE = /^\d+$/

/** Strict integer check — `parseInt('12abc')` returns 12, so parseInt can
 *  never be the gate. Returns { ok, value, reason }. */
function readInteger(raw, field, { required, fallback = 0 }) {
  const s = String(raw ?? '').trim()
  if (!s) {
    if (required) return { ok: false, reason: `${field} is missing` }
    return { ok: true, value: fallback }
  }
  if (INT_RE.test(s)) return { ok: true, value: Number(s) }
  if (/^-\d+(\.\d+)?$/.test(s)) return { ok: false, reason: `${field} "${s}" is negative` }
  if (/^\d*\.\d+$/.test(s))
    return { ok: false, reason: `${field} "${s}" must be a whole number of paise` }
  return { ok: false, reason: `${field} "${s}" is not a number` }
}

const randomId = () => `pay_custom_${Math.random().toString(36).slice(2, 14)}`

const str = (v) => (v === null || v === undefined ? '' : String(v).trim())

/**
 * Turn one loose record into a PaymentRecord, or into an error entry.
 * `label` is what we call the row in the validation summary
 * ("line 4" for CSV, "item 4" for JSON).
 */
function buildPayment(raw, label) {
  const problems = []

  const method = str(raw.method).toLowerCase()
  if (!method) problems.push('method is missing')

  const amount = readInteger(raw.amount, 'amount', { required: true })
  if (!amount.ok) problems.push(amount.reason)

  const retries = readInteger(
    raw.retry_count !== undefined && str(raw.retry_count) !== '' ? raw.retry_count : raw.retries,
    'retry_count',
    { required: false, fallback: 0 },
  )
  if (!retries.ok) problems.push(retries.reason)

  if (problems.length) return { ok: false, error: { label, reasons: problems } }

  const id = str(raw.payment_id) || str(raw.id) || randomId()
  const createdAt = str(raw.created_at) || localIso(new Date())

  return {
    ok: true,
    payment: {
      id,
      order_id: str(raw.order_id) || `order_custom_${id.slice(-8)}`,
      amount: amount.value,
      currency: str(raw.currency).toUpperCase() || 'INR',
      method,
      error_code: str(raw.error_code) || null,
      error_description: str(raw.error_description) || str(raw.error_desc) || null,
      status: str(raw.status) || 'failed',
      created_at: createdAt,
      retry_count: retries.value,
      last_retry_at: str(raw.last_retry_at) || null,
      // Razorpay's structured failure fields: when present, Aviato diagnoses
      // from these with its rule table and never needs the model.
      // Clipped to the API's limits so one long cell cannot reject the batch.
      error_reason: clip(raw.error_reason, 64),
      error_source: clip(raw.error_source, 32),
      error_step: clip(raw.error_step, 64),
      bank: clip(raw.bank, 32),
      customer_name: clip(raw.customer_name, 80),
      customer_email: clip(str(raw.customer_email) || str(raw.email), 254),
      customer_language: clip(str(raw.customer_language).toLowerCase(), 8),
    },
  }
}

/** Optional text field: trimmed, cut to the API's max length, or null. */
function clip(value, max) {
  const v = str(value)
  return v ? v.slice(0, max) : null
}

function parseCsv(text) {
  const records = splitCsvRecords(text)
  if (!records.length) throw new Error('That looks empty — paste a header row plus at least one payment.')
  if (records.length < 2)
    throw new Error('Only a header row was found — add at least one payment line beneath it.')

  const headers = records[0].cells.map((h) => h.trim().toLowerCase().replace(/^"|"$/g, ''))
  if (!headers.includes('amount') || !headers.includes('method'))
    throw new Error(`Header row must contain at least "method" and "amount". Found: ${headers.join(', ') || '(nothing)'}`)

  const payments = []
  const errors = []

  for (const rec of records.slice(1)) {
    const row = {}
    headers.forEach((h, idx) => {
      row[h] = rec.cells[idx] !== undefined ? rec.cells[idx] : ''
    })
    const built = buildPayment(row, `line ${rec.line}`)
    if (built.ok) payments.push(built.payment)
    else errors.push(built.error)
  }

  return { payments, errors }
}

function parseJson(text) {
  let raw
  try {
    raw = JSON.parse(text)
  } catch (e) {
    throw new Error(`Invalid JSON — ${e.message}`, { cause: e })
  }
  const arr = Array.isArray(raw) ? raw : [raw]
  if (!arr.length) throw new Error('The JSON array is empty — add at least one payment object.')

  const payments = []
  const errors = []

  arr.forEach((entry, i) => {
    const label = `item ${i + 1}`
    if (entry === null || typeof entry !== 'object' || Array.isArray(entry)) {
      errors.push({ label, reasons: ['not a JSON object'] })
      return
    }
    const built = buildPayment(entry, label)
    if (built.ok) payments.push(built.payment)
    else errors.push(built.error)
  })

  return { payments, errors }
}

/* ── compliance forecast ──────────────────────────────────────── */

/** Client-side preview of the server's stopping rules. Text label always
 *  accompanies the colour. */
function gateForecast(p) {
  if (p.retry_count >= RULES.maxRetries)
    return { blocked: true, rule: 'Retry cap', detail: `${p.retry_count}/${RULES.maxRetries} attempts used` }

  if (p.retry_count > 0 && p.last_retry_at) {
    const t = new Date(p.last_retry_at).getTime()
    if (Number.isFinite(t)) {
      const mins = (Date.now() - t) / 60_000
      if (mins >= 0 && mins < RULES.cooldownMinutes) {
        const left = Math.max(1, Math.ceil(RULES.cooldownMinutes - mins))
        return { blocked: true, rule: 'Cooldown', detail: `${left}m left of ${RULES.cooldownMinutes}m` }
      }
    }
  }

  if (p.amount < RULES.minAmountPaise)
    return { blocked: true, rule: 'Amount floor', detail: `below ${inr(RULES.minAmountPaise)}` }

  const c = new Date(p.created_at).getTime()
  if (Number.isFinite(c) && (Date.now() - c) / 3_600_000 > RULES.maxAgeHours)
    return { blocked: true, rule: 'Window closed', detail: `older than ${RULES.maxAgeHours}h` }

  return { blocked: false, rule: 'Eligible', detail: 'clears all four gates' }
}

/* ── small presentational pieces ──────────────────────────────── */

const MONO = 'var(--font-mono)'

const labelStyle = {
  fontFamily: MONO,
  fontSize: '0.62rem',
  letterSpacing: '0.14em',
  textTransform: 'uppercase',
  color: T.dim,
}

function Dot({ color }) {
  return (
    <span
      aria-hidden="true"
      style={{
        width: 6,
        height: 6,
        borderRadius: '50%',
        background: color,
        display: 'inline-block',
        flexShrink: 0,
      }}
    />
  )
}

function StatTile({ label, value, hint }) {
  return (
    <div
      style={{
        flex: 1,
        minWidth: 0,
        padding: '0.6rem 0.75rem',
        background: T.surface2,
        border: `1px solid ${T.borderSoft}`,
        borderRadius: 'var(--radius-sm)',
      }}
    >
      <div style={labelStyle}>{label}</div>
      <div
        className="av-tnum"
        style={{ fontFamily: MONO, fontSize: '0.98rem', color: T.text, marginTop: '0.15rem' }}
      >
        {value}
      </div>
      {hint ? (
        <div style={{ fontSize: '0.66rem', color: T.muted, marginTop: '0.1rem' }}>{hint}</div>
      ) : null}
    </div>
  )
}

const cell = {
  padding: '0.45rem 0.7rem',
  fontSize: '0.72rem',
  color: T.text2,
  verticalAlign: 'top',
  whiteSpace: 'nowrap',
}

/** Pull real failed/abandoned payments straight from the operator's own
 *  Razorpay account instead of pasting or uploading a file. This is what
 *  turns the tool from "demo over generated data" into something a merchant
 *  can point at their actual account. */
function RazorpayImportPanel({ limit, onLimitChange, loading, scanned, foundCount, onImport }) {
  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: '0.7rem',
        padding: '0.9rem 1rem',
        background: T.surface2,
        border: `1px solid ${T.borderSoft}`,
        borderRadius: 'var(--radius-sm)',
      }}
    >
      <p style={{ fontSize: '0.76rem', lineHeight: 1.6, color: T.text2, margin: 0 }}>
        Reads your Razorpay account directly — no upload needed. Scans your most recent
        payments and keeps only <code style={{ fontFamily: MONO, color: T.text }}>failed</code> and{' '}
        <code style={{ fontFamily: MONO, color: T.text }}>created</code> (checkout opened, never
        completed) ones. Nothing is created or modified — this only reads.
      </p>

      <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
        <label
          htmlFor="aviato-rz-limit"
          style={{ fontSize: '0.72rem', color: T.muted, fontFamily: MONO }}
        >
          Pull up to
        </label>
        <input
          id="aviato-rz-limit"
          type="number"
          min={1}
          max={MAX_PAYMENTS}
          value={limit}
          onChange={(e) => onLimitChange(Math.max(1, Math.min(MAX_PAYMENTS, Number(e.target.value) || 1)))}
          style={{
            width: '4.5rem',
            background: T.bg,
            border: `1px solid ${T.border}`,
            borderRadius: 'var(--radius-sm)',
            padding: '0.35rem 0.5rem',
            color: T.text,
            fontFamily: MONO,
            fontSize: '0.76rem',
          }}
        />
        <span style={{ fontSize: '0.72rem', color: T.muted }}>recoverable payments</span>

        <button
          type="button"
          onClick={onImport}
          disabled={loading}
          style={{
            marginLeft: 'auto',
            padding: '0.45rem 1.1rem',
            borderRadius: 'var(--radius-sm)',
            fontSize: '0.76rem',
            fontWeight: 600,
            background: loading ? T.surface2 : T.amberWash2,
            color: loading ? T.dim : T.amber,
            border: `1px solid ${loading ? T.borderSoft : T.amberRing}`,
            cursor: loading ? 'not-allowed' : 'pointer',
          }}
        >
          {loading ? 'Pulling from Razorpay…' : 'Pull from Razorpay'}
        </button>
      </div>

      {scanned !== null && (
        <p style={{ fontSize: '0.7rem', color: T.dim, margin: 0, fontFamily: MONO }}>
          scanned {scanned} payment(s) on the account · {foundCount} recoverable
        </p>
      )}
    </div>
  )
}

function PreviewTable({ payments, blockedCount }) {
  const show = payments.slice(0, PREVIEW_ROWS)
  const headers = ['#', 'Rail', 'Amount', 'Source status', 'Error code', 'Retries', 'Gate forecast']

  return (
    <div
      style={{
        border: `1px solid ${T.border}`,
        borderRadius: 'var(--radius-sm)',
        overflow: 'hidden',
        background: T.surface,
      }}
    >
      <div
        style={{
          padding: '0.5rem 0.75rem',
          borderBottom: `1px solid ${T.borderSoft}`,
          background: T.surface2,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          gap: '0.75rem',
        }}
      >
        <span style={labelStyle}>
          Parsed · {payments.length} payment{payments.length === 1 ? '' : 's'}
        </span>
        <span style={{ fontSize: '0.66rem', color: T.muted }}>
          {blockedCount > 0 ? (
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.35rem' }}>
              <Dot color={STATUS.blocked.color} />
              {blockedCount} will be blocked by a rule
            </span>
          ) : (
            'all rows clear the compliance gates'
          )}
          {payments.length > PREVIEW_ROWS ? ` · +${payments.length - PREVIEW_ROWS} not shown` : ''}
        </span>
      </div>

      <div style={{ overflowX: 'auto', maxHeight: '15rem' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse' }}>
          <caption className="sr-only" style={{ position: 'absolute', left: '-9999px' }}>
            Preview of the parsed payments, with the payment rail, amount, source status, error
            code, retry count and the compliance gate forecast for each row.
          </caption>
          <thead>
            <tr style={{ borderBottom: `1px solid ${T.borderSoft}` }}>
              {headers.map((h) => (
                <th
                  key={h}
                  scope="col"
                  style={{ ...labelStyle, padding: '0.4rem 0.7rem', textAlign: 'left', fontWeight: 500 }}
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {show.map((p, i) => {
              const gate = gateForecast(p)
              const gateColor = gate.blocked ? STATUS.blocked.color : T.amber
              return (
                <tr
                  key={p.id}
                  style={{ borderBottom: i < show.length - 1 ? `1px solid ${T.borderSoft}` : 'none' }}
                >
                  <td style={{ ...cell, fontFamily: MONO, color: T.dim }} className="av-tnum">
                    {i + 1}
                  </td>
                  <td style={cell}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                      <Dot color={methodColor(p.method)} />
                      <span style={{ fontFamily: MONO, color: T.text }}>{p.method}</span>
                    </span>
                  </td>
                  <td
                    style={{ ...cell, fontFamily: MONO, color: T.text, textAlign: 'right' }}
                    className="av-tnum"
                  >
                    {inr(p.amount)}
                  </td>
                  <td style={{ ...cell, fontFamily: MONO, fontSize: '0.68rem', color: T.muted }}>
                    {p.status}
                  </td>
                  <td
                    style={{
                      ...cell,
                      fontFamily: MONO,
                      fontSize: '0.68rem',
                      color: T.muted,
                      maxWidth: '11rem',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                    }}
                    title={p.error_description || ''}
                  >
                    {p.error_code || '—'}
                  </td>
                  <td
                    style={{ ...cell, fontFamily: MONO, color: T.muted, textAlign: 'right' }}
                    className="av-tnum"
                  >
                    {p.retry_count}
                  </td>
                  <td style={cell}>
                    <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem' }}>
                      <Dot color={gateColor} />
                      <span style={{ color: gate.blocked ? T.text2 : T.amber }}>{gate.rule}</span>
                      <span style={{ color: T.dim, fontSize: '0.66rem' }}>{gate.detail}</span>
                    </span>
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

/* ── modal ────────────────────────────────────────────────────── */

const FOCUSABLE =
  'a[href], button:not([disabled]), textarea, input:not([type="hidden"]), select, [tabindex]:not([tabindex="-1"])'

export default function CustomBatchModal({ onClose, onRun }) {
  const [tab, setTab] = useState('csv')
  const [text, setText] = useState('')
  const [payments, setPayments] = useState(null)
  const [rowErrors, setRowErrors] = useState([])
  const [fatal, setFatal] = useState(null)
  const [overflow, setOverflow] = useState(0)
  const [dragging, setDragging] = useState(false)
  const [rzLimit, setRzLimit] = useState(20)
  const [rzLoading, setRzLoading] = useState(false)
  const [rzScanned, setRzScanned] = useState(null)

  const panelRef = useRef(null)
  const textRef = useRef(null)
  const fileRef = useRef(null)
  const titleId = 'aviato-custom-batch-title'
  const descId = 'aviato-custom-batch-desc'

  /* The parent passes an inline arrow for onClose, so keep it in a ref —
     otherwise the trap effect below would tear down and re-run (stealing
     focus back to the textarea) on every Dashboard re-render. */
  const closeRef = useRef(onClose)
  useEffect(() => {
    closeRef.current = onClose
  }, [onClose])

  /* Escape to close + Tab focus trap, focus restored on unmount. */
  useEffect(() => {
    const opener = document.activeElement
    textRef.current?.focus()

    const onKeyDown = (e) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        closeRef.current?.()
        return
      }
      if (e.key !== 'Tab') return
      const panel = panelRef.current
      if (!panel) return
      const nodes = Array.from(panel.querySelectorAll(FOCUSABLE)).filter(
        (n) => n.offsetParent !== null || n === document.activeElement,
      )
      if (!nodes.length) return
      const first = nodes[0]
      const last = nodes[nodes.length - 1]
      if (e.shiftKey && (document.activeElement === first || !panel.contains(document.activeElement))) {
        e.preventDefault()
        last.focus()
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', onKeyDown)
    const prevOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.body.style.overflow = prevOverflow
      // Only hand focus back if the opener is still in the document — after a
      // run the trigger may have been replaced by the live progress panel.
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus()
    }
  }, [])

  const clear = () => {
    setPayments(null)
    setRowErrors([])
    setFatal(null)
    setOverflow(0)
  }

  const parse = (raw, format) => {
    clear()
    try {
      const { payments: parsed, errors } = format === 'json' ? parseJson(raw) : parseCsv(raw)
      setRowErrors(errors)
      if (!parsed.length) {
        setFatal(
          errors.length
            ? `No usable payments — every row failed validation (${errors.length} rejected).`
            : 'No payments found in that input.',
        )
        return
      }
      if (parsed.length > MAX_PAYMENTS) setOverflow(parsed.length - MAX_PAYMENTS)
      setPayments(parsed)
    } catch (e) {
      setFatal(e.message)
    }
  }

  const handleText = (val) => {
    setText(val)
    clear()
  }

  const ingestFile = (file) => {
    if (!file) return
    const reader = new FileReader()
    reader.onerror = () => setFatal(`Could not read ${file.name}.`)
    reader.onload = (ev) => {
      const content = String(ev.target.result ?? '')
      const head = content.trim()[0]
      const format = file.name.toLowerCase().endsWith('.json') || head === '[' || head === '{' ? 'json' : 'csv'
      setTab(format)
      setText(content)
      parse(content, format)
    }
    reader.readAsText(file)
  }

  const handleFile = (e) => {
    ingestFile(e.target.files?.[0])
    e.target.value = ''
  }

  const onDrop = (e) => {
    e.preventDefault()
    setDragging(false)
    const file = e.dataTransfer?.files?.[0]
    if (file) ingestFile(file)
  }

  const loadExample = () => {
    const src = tab === 'json' ? exampleJson() : exampleCsv()
    setText(src)
    parse(src, tab)
  }

  const switchTab = (next) => {
    setTab(next)
    setText('')
    setRzScanned(null)
    clear()
  }

  const runImport = async () => {
    clear()
    setRzLoading(true)
    try {
      const { payments: fetched, scanned } = await api.ingestRazorpay(rzLimit)
      setRzScanned(scanned)
      if (!fetched.length) {
        setFatal(
          scanned > 0
            ? `Scanned your last ${scanned} Razorpay payment(s) — none are failed or abandoned right now.`
            : 'No payments found on this Razorpay account yet.',
        )
        return
      }
      if (fetched.length > MAX_PAYMENTS) setOverflow(fetched.length - MAX_PAYMENTS)
      setPayments(fetched)
    } catch (e) {
      setFatal(e instanceof ApiError ? e.message : String(e))
    } finally {
      setRzLoading(false)
    }
  }

  const trimToCap = () => {
    setPayments((prev) => (prev ? prev.slice(0, MAX_PAYMENTS) : prev))
    setOverflow(0)
  }

  const runnable = useMemo(() => (payments ? payments.slice(0, MAX_PAYMENTS) : []), [payments])
  const totals = useMemo(() => {
    let amount = 0
    let blocked = 0
    for (const p of runnable) {
      amount += p.amount
      if (gateForecast(p).blocked) blocked++
    }
    return { amount, blocked, eligible: runnable.length - blocked }
  }, [runnable])

  const canParse = text.trim().length > 0
  const canRun = runnable.length > 0

  const tabStyle = (t) => ({
    padding: '0.35rem 0.9rem',
    fontSize: '0.72rem',
    fontWeight: 600,
    letterSpacing: '0.06em',
    fontFamily: MONO,
    cursor: 'pointer',
    border: 'none',
    borderRadius: 'var(--radius-sm)',
    background: tab === t ? T.amberWash2 : 'transparent',
    color: tab === t ? T.amber : T.muted,
    boxShadow: tab === t ? `inset 0 0 0 1px ${T.amberRing}` : 'none',
  })

  const ghostButton = {
    display: 'inline-flex',
    alignItems: 'center',
    gap: '0.4rem',
    padding: '0.45rem 0.8rem',
    fontSize: '0.74rem',
    fontFamily: 'inherit',
    color: T.text2,
    background: 'transparent',
    border: `1px solid ${T.border}`,
    borderRadius: 'var(--radius-sm)',
    cursor: 'pointer',
  }

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 60,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
      }}
    >
      {/* Scrim — plum wash, click to dismiss. Out of the tab order and the
          a11y tree: Escape and the header close button cover keyboard use. */}
      <button
        type="button"
        aria-hidden="true"
        tabIndex={-1}
        onClick={onClose}
        style={{
          position: 'absolute',
          inset: 0,
          border: 'none',
          padding: 0,
          background: T.bg,
          opacity: 0.86,
          backdropFilter: 'blur(6px)',
          cursor: 'default',
        }}
      />

      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={descId}
        className="av-rise"
        style={{
          position: 'relative',
          width: '100%',
          maxWidth: '46rem',
          maxHeight: '90vh',
          display: 'flex',
          flexDirection: 'column',
          background: T.surface,
          border: `1px solid ${T.borderLit}`,
          borderRadius: 'var(--radius-lg)',
          boxShadow: 'var(--shadow-lg)',
        }}
      >
        {/* Header */}
        <div
          style={{
            padding: '1.1rem 1.4rem',
            borderBottom: `1px solid ${T.border}`,
            display: 'flex',
            alignItems: 'flex-start',
            justifyContent: 'space-between',
            gap: '1rem',
            flexShrink: 0,
          }}
        >
          <div style={{ minWidth: 0 }}>
            <div style={{ ...labelStyle, color: T.amber, marginBottom: '0.3rem' }}>
              Bring your own data
            </div>
            <h2
              id={titleId}
              style={{
                fontFamily: 'var(--font-display)',
                fontSize: '1.35rem',
                fontWeight: 700,
                color: T.text,
                letterSpacing: '-0.02em',
              }}
            >
              Custom recovery batch
            </h2>
            <p id={descId} style={{ fontSize: '0.76rem', color: T.muted, margin: '0.25rem 0 0' }}>
              Paste, upload or drop your failed payments — CSV or a JSON array. Every row is
              validated here, then re-checked against the stopping rules on the server.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close custom batch dialog"
            style={{
              flexShrink: 0,
              width: '1.9rem',
              height: '1.9rem',
              display: 'grid',
              placeItems: 'center',
              background: 'transparent',
              border: `1px solid ${T.border}`,
              borderRadius: 'var(--radius-sm)',
              color: T.muted,
              cursor: 'pointer',
              fontSize: '0.9rem',
              lineHeight: 1,
            }}
          >
            <span aria-hidden="true">✕</span>
          </button>
        </div>

        {/* Body */}
        <div
          style={{
            padding: '1.1rem 1.4rem',
            overflowY: 'auto',
            flex: 1,
            display: 'flex',
            flexDirection: 'column',
            gap: '0.9rem',
          }}
        >
          {/* Tabs + example */}
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.75rem' }}>
            <div
              role="group"
              aria-label="Input format"
              style={{
                display: 'flex',
                gap: '0.3rem',
                padding: '0.2rem',
                background: T.surface2,
                border: `1px solid ${T.borderSoft}`,
                borderRadius: 'var(--radius-sm)',
              }}
            >
              <button type="button" style={tabStyle('csv')} aria-pressed={tab === 'csv'} onClick={() => switchTab('csv')}>
                CSV
              </button>
              <button type="button" style={tabStyle('json')} aria-pressed={tab === 'json'} onClick={() => switchTab('json')}>
                JSON
              </button>
              <button
                type="button"
                style={tabStyle('razorpay')}
                aria-pressed={tab === 'razorpay'}
                onClick={() => switchTab('razorpay')}
              >
                Razorpay
              </button>
            </div>
            {tab !== 'razorpay' && (
              <button
                type="button"
                onClick={loadExample}
                style={{
                  background: 'transparent',
                  border: 'none',
                  cursor: 'pointer',
                  fontSize: '0.73rem',
                  color: T.amber,
                  textDecoration: 'underline',
                  textUnderlineOffset: '3px',
                  padding: '0.2rem 0.1rem',
                }}
              >
                Load example batch
              </button>
            )}
          </div>

          {tab === 'razorpay' ? (
            <RazorpayImportPanel
              limit={rzLimit}
              onLimitChange={setRzLimit}
              loading={rzLoading}
              scanned={rzScanned}
              foundCount={payments?.length ?? 0}
              onImport={runImport}
            />
          ) : (
            <>
              {/* Schema hint */}
              <div
                style={{
                  fontSize: '0.68rem',
                  lineHeight: 1.7,
                  color: T.muted,
                  fontFamily: MONO,
                  padding: '0.55rem 0.7rem',
                  background: T.surface2,
                  borderRadius: 'var(--radius-sm)',
                  border: `1px solid ${T.borderSoft}`,
                }}
              >
                <span style={{ color: T.text2 }}>{tab === 'csv' ? 'Header columns' : 'Object fields'}:</span>{' '}
                method, amount <span style={{ color: T.dim }}>(paise, whole number)</span>, status,
                error_code, error_description, retry_count, last_retry_at, created_at
                <div style={{ marginTop: '0.2rem' }}>
                  <span style={{ color: T.text2 }}>Optional:</span> error_reason, error_source,
                  error_step <span style={{ color: T.dim }}>(Razorpay's fields — best diagnosis)</span>,
                  bank, customer_name, customer_email, customer_language{' '}
                  <span style={{ color: T.dim }}>(en / hi / te)</span>
                </div>
                <div style={{ color: T.dim, marginTop: '0.2rem' }}>
                  method + amount are required · timestamps are local ISO, e.g. {localIso(new Date())}
                </div>
              </div>

              {/* Input */}
              <div
                onDragOver={(e) => {
                  e.preventDefault()
                  setDragging(true)
                }}
                onDragLeave={() => setDragging(false)}
                onDrop={onDrop}
                style={{
                  borderRadius: 'var(--radius-sm)',
                  boxShadow: dragging ? `0 0 0 2px ${T.amberRing}` : 'none',
                }}
              >
            <label htmlFor="aviato-batch-input" style={{ ...labelStyle, display: 'block', marginBottom: '0.35rem' }}>
              {tab === 'csv' ? 'CSV input' : 'JSON input'}
              {dragging ? ' — drop to load file' : ''}
            </label>
            <textarea
              id="aviato-batch-input"
              ref={textRef}
              value={text}
              onChange={(e) => handleText(e.target.value)}
              placeholder={
                tab === 'csv'
                  ? 'method,amount,status,error_code,error_description,retry_count\nupi,99900,failed,BAD_REQUEST_ERROR,"UPI timeout, payer never approved",0'
                  : '[\n  { "method": "upi", "amount": 99900, "status": "failed" }\n]'
              }
              rows={8}
              spellCheck={false}
              style={{
                width: '100%',
                background: T.bg,
                border: `1px solid ${T.border}`,
                borderRadius: 'var(--radius-sm)',
                padding: '0.7rem',
                color: T.text,
                fontFamily: MONO,
                fontSize: '0.72rem',
                lineHeight: 1.65,
                resize: 'vertical',
              }}
            />
          </div>

          {/* Actions */}
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem', flexWrap: 'wrap' }}>
            <button
              type="button"
              onClick={() => parse(text, tab)}
              disabled={!canParse}
              style={{
                padding: '0.45rem 1.1rem',
                borderRadius: 'var(--radius-sm)',
                fontSize: '0.76rem',
                fontWeight: 600,
                background: canParse ? T.amberWash2 : T.surface2,
                color: canParse ? T.amber : T.dim,
                border: `1px solid ${canParse ? T.amberRing : T.borderSoft}`,
                cursor: canParse ? 'pointer' : 'not-allowed',
              }}
            >
              Validate &amp; preview
            </button>

            <button type="button" style={ghostButton} onClick={() => fileRef.current?.click()}>
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                <path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4M17 8l-5-5-5 5M12 3v12" />
              </svg>
              Upload file
            </button>
            <input
              ref={fileRef}
              type="file"
              accept=".csv,.json,.txt"
              onChange={handleFile}
              tabIndex={-1}
              aria-hidden="true"
              style={{ display: 'none' }}
            />

            {text ? (
              <button type="button" style={{ ...ghostButton, color: T.muted }} onClick={() => handleText('')}>
                Clear
              </button>
            ) : null}

            <span style={{ fontSize: '0.68rem', color: T.dim, marginLeft: 'auto' }}>
              max {MAX_PAYMENTS} payments per batch
            </span>
          </div>
            </>
          )}

          {/* Fatal parse error */}
          {fatal ? (
            <div
              role="alert"
              style={{
                padding: '0.6rem 0.75rem',
                borderRadius: 'var(--radius-sm)',
                background: T.terraWash,
                border: `1px solid ${T.terraRing}`,
                fontSize: '0.74rem',
                color: T.terraLit,
                display: 'flex',
                gap: '0.5rem',
              }}
            >
              <span aria-hidden="true">✕</span>
              <span style={{ fontFamily: MONO, wordBreak: 'break-word' }}>{fatal}</span>
            </div>
          ) : null}

          {/* Row-level validation summary */}
          {rowErrors.length ? (
            <div
              role="status"
              style={{
                borderRadius: 'var(--radius-sm)',
                background: T.terraWash,
                border: `1px solid ${T.terraRing}`,
                overflow: 'hidden',
              }}
            >
              <div
                style={{
                  padding: '0.5rem 0.75rem',
                  borderBottom: `1px solid ${T.terraRing}`,
                  fontSize: '0.74rem',
                  color: T.terraLit,
                  fontWeight: 600,
                  display: 'flex',
                  alignItems: 'center',
                  gap: '0.4rem',
                }}
              >
                <span aria-hidden="true">⚠</span>
                {rowErrors.length} row{rowErrors.length === 1 ? '' : 's'} rejected
                {payments ? ` · ${runnable.length} still runnable` : ''}
              </div>
              <ul style={{ margin: 0, padding: '0.5rem 0.75rem', listStyle: 'none', display: 'grid', gap: '0.2rem' }}>
                {rowErrors.slice(0, MAX_SHOWN_ERRORS).map((err) => (
                  <li key={err.label} style={{ fontSize: '0.7rem', fontFamily: MONO, color: T.text2 }}>
                    <span style={{ color: T.terraLit }}>{err.label}</span>
                    <span style={{ color: T.dim }}> — </span>
                    {err.reasons.join('; ')}
                  </li>
                ))}
                {rowErrors.length > MAX_SHOWN_ERRORS ? (
                  <li style={{ fontSize: '0.7rem', color: T.dim }}>
                    +{rowErrors.length - MAX_SHOWN_ERRORS} more rejected row
                    {rowErrors.length - MAX_SHOWN_ERRORS === 1 ? '' : 's'}
                  </li>
                ) : null}
              </ul>
            </div>
          ) : null}

          {/* Over the server cap */}
          {overflow > 0 ? (
            <div
              role="status"
              style={{
                padding: '0.6rem 0.75rem',
                borderRadius: 'var(--radius-sm)',
                background: T.amberWash,
                border: `1px solid ${T.amberRing}`,
                fontSize: '0.74rem',
                color: T.text2,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-between',
                gap: '0.75rem',
                flexWrap: 'wrap',
              }}
            >
              <span>
                <span aria-hidden="true">⬡</span> {payments ? payments.length : 0} payments exceeds
                the {MAX_PAYMENTS}-payment cap for one batch. Only the first {MAX_PAYMENTS} will run.
              </span>
              <button
                type="button"
                onClick={trimToCap}
                style={{
                  ...ghostButton,
                  padding: '0.3rem 0.7rem',
                  fontSize: '0.72rem',
                  color: T.amber,
                  border: `1px solid ${T.amberRing}`,
                }}
              >
                Keep first {MAX_PAYMENTS}
              </button>
            </div>
          ) : null}

          {/* Totals + preview */}
          {canRun ? (
            <>
              <div style={{ display: 'flex', gap: '0.5rem' }}>
                <StatTile label="Payments" value={runnable.length} hint={`of ${payments.length} parsed`} />
                <StatTile label="At risk" value={inr(totals.amount)} hint="gross value in batch" />
                <StatTile
                  label="Gate eligible"
                  value={totals.eligible}
                  hint={`${totals.blocked} blocked by a rule`}
                />
              </div>
              <PreviewTable payments={runnable} blockedCount={totals.blocked} />
              <p style={{ fontSize: '0.68rem', color: T.dim, margin: 0 }}>
                Gate forecast mirrors the server rules — max {RULES.maxRetries} attempts,{' '}
                {RULES.cooldownMinutes}-minute cooldown, {inr(RULES.minAmountPaise)} floor,{' '}
                {RULES.maxAgeHours}h window. Blocked rows are still submitted so the refusal and its
                reason land in the audit trail — they are recorded as{' '}
                {classMeta('blocked_by_rule').label} and never reach the model.
              </p>
            </>
          ) : null}
        </div>

        {/* Footer */}
        <div
          style={{
            padding: '0.9rem 1.4rem',
            borderTop: `1px solid ${T.border}`,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '0.75rem',
            flexShrink: 0,
            background: T.surface,
            borderBottomLeftRadius: 'var(--radius-lg)',
            borderBottomRightRadius: 'var(--radius-lg)',
          }}
        >
          <span style={{ fontSize: '0.68rem', color: T.dim, fontFamily: MONO }}>
            {canRun
              ? `${runnable.length} queued · ${totals.eligible} eligible · ${totals.blocked} blocked`
              : 'Nothing validated yet'}
          </span>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.6rem' }}>
            <button
              type="button"
              onClick={onClose}
              style={{
                padding: '0.5rem 1.1rem',
                borderRadius: 'var(--radius-sm)',
                background: 'transparent',
                border: `1px solid ${T.border}`,
                color: T.text2,
                fontSize: '0.8rem',
                cursor: 'pointer',
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              disabled={!canRun}
              onClick={() => canRun && onRun(runnable)}
              style={{
                padding: '0.5rem 1.35rem',
                borderRadius: 'var(--radius-sm)',
                fontSize: '0.8rem',
                fontWeight: 700,
                background: canRun ? T.amber : T.surface2,
                color: canRun ? T.onAmber : T.dim,
                border: `1px solid ${canRun ? T.amber : T.borderSoft}`,
                cursor: canRun ? 'pointer' : 'not-allowed',
              }}
              onMouseEnter={(e) => {
                if (canRun) e.currentTarget.style.background = T.amberLit
              }}
              onMouseLeave={(e) => {
                if (canRun) e.currentTarget.style.background = T.amber
              }}
            >
              {canRun ? `Run ${runnable.length} payment${runnable.length === 1 ? '' : 's'} →` : 'Run batch →'}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}
