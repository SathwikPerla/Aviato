/**
 * Aviato design tokens: "Amber Daylight" (light theme).
 *
 * Single source of truth for anything a component needs in JS (inline
 * styles, SVG strokes, chart fills). Every value here mirrors a CSS custom
 * property in `index.css`; import from here rather than hardcoding hex, so
 * the palette stays swappable in one place.
 */

/** Raw brand palette. */
export const BRAND = {
  amber: '#B8800C', // primary
  terra: '#B5352B', // secondary
  plum: '#8A3FA8', // accent
  cream: '#FAF6F0', // neutral
}

/** Surfaces, ink and action colours. Prefer the `var(--…)` form in CSS. */
export const T = {
  bg: 'var(--bg)',
  surface: 'var(--surface)',
  surface2: 'var(--surface-2)',
  surface3: 'var(--surface-3)',
  border: 'var(--border)',
  borderSoft: 'var(--border-soft)',
  borderLit: 'var(--border-lit)',

  text: 'var(--text)',
  text2: 'var(--text-2)',
  muted: 'var(--muted)',
  dim: 'var(--dim)',

  amber: 'var(--amber)',
  amberLit: 'var(--amber-lit)',
  amberDeep: 'var(--amber-deep)',
  amberWash: 'var(--amber-wash)',
  amberWash2: 'var(--amber-wash-2)',
  amberRing: 'var(--amber-ring)',
  amberGlow: 'var(--amber-glow)',
  onAmber: 'var(--on-amber)',

  terra: 'var(--terra)',
  terraLit: 'var(--terra-lit)',
  terraWash: 'var(--terra-wash)',
  terraRing: 'var(--terra-ring)',
}

/** Literal hex: for canvas/SVG contexts that can't resolve CSS vars. */
export const HEX = {
  bg: '#FAF6F0',
  surface: '#FFFFFF',
  surface2: '#F6F0E7',
  surface3: '#F3EAF6',
  border: '#E7DDD0',
  borderLit: '#D6C7B5',
  text: '#2A1B2E',
  muted: '#675B6B',
  dim: '#726676',
  amber: '#9A5B0A',
  amberLit: '#B8800C',
  amberDeep: '#7A4708',
  terra: '#A3301F',
}

/**
 * Outcome status. Reserved: never reuse these for a data series. Each is
 * always rendered with a dot/icon *and* a text label, so the state is never
 * communicated by colour alone.
 */
export const STATUS = {
  initiated: { color: 'var(--st-initiated)', label: 'Link sent' },
  confirmed: { color: 'var(--st-confirmed)', label: 'Paid' },
  failed: { color: 'var(--st-failed)', label: 'Failed' },
  blocked: { color: 'var(--st-blocked)', label: 'Blocked' },
  queued: { color: 'var(--st-queued)', label: 'Deferred' },
  holdout: { color: 'var(--st-holdout)', label: 'Held out' },
}

/**
 * Failure classes, grouped by *recovery posture*. The four family colours
 * were validated as a set in light mode on white (see index.css header).
 *
 * `label` is rendered next to the swatch in every single usage, so colour
 * is reinforcement, never the identity channel.
 */
export const CLASS_META = {
  bank_timeout: {
    label: 'Bank Timeout',
    color: 'var(--fam-transient)',
    family: 'transient',
    posture: 'Temporary: the same method should work on a retry',
  },
  upi_failure: {
    label: 'UPI Failure',
    color: 'var(--fam-transient)',
    family: 'transient',
    posture: 'Depends on the Razorpay reason: retry UPI, or offer another way',
  },
  card_decline: {
    label: 'Card Decline',
    color: 'var(--fam-hard)',
    family: 'hard',
    posture: 'The card could not pay: retry if it was a typing mistake, else another method',
  },
  bank_decline: {
    label: 'Bank Decline',
    color: 'var(--fam-hard)',
    family: 'hard',
    posture: 'The bank refused (not a timeout): offer another method',
  },
  mandate_failure: {
    label: 'Mandate Failure',
    color: 'var(--fam-hard)',
    family: 'hard',
    posture: 'Retried within NPCI limits, or handed off if the mandate is broken',
  },
  subscription_lapse: {
    label: 'Subscription Lapse',
    color: 'var(--fam-hard)',
    family: 'hard',
    posture: 'The stored card or mandate needs the customer again',
  },
  checkout_abandon: {
    label: 'Checkout Abandon',
    color: 'var(--fam-sand)',
    family: 'behavioural',
    posture: 'The customer left: re-engage with a time-bound link',
  },
  merchant_config: {
    label: 'Merchant Setup',
    color: 'var(--fam-inert)',
    family: 'inert',
    posture: 'The merchant must fix a setting; messaging the customer will not help',
  },
  unknown: {
    label: 'Unknown',
    color: 'var(--fam-inert)',
    family: 'inert',
    posture: 'Unclassified: escalate if it is worth a human, else write off',
  },
  blocked_by_rule: {
    label: 'Blocked by Rule',
    color: 'var(--st-blocked)',
    family: 'inert',
    posture: 'Stopped by a compliance or timing rule before any action',
  },
}

/** Recovery strategies. Every customer-facing one is a payment link + email. */
export const STRATEGY_META = {
  retry_same_method: { label: 'Retry link · same method', color: 'var(--fam-transient)' },
  retry_alternate_method: { label: 'Retry link · other method', color: 'var(--fam-hard)' },
  send_payment_link: { label: 'Payment Link', color: 'var(--fam-hard)' },
  send_recovery_link: { label: 'Checkout Link', color: 'var(--fam-sand)' },
  retry_mandate: { label: 'Mandate Retry', color: 'var(--st-queued)' },
  escalate_to_merchant: { label: 'To Merchant', color: 'var(--fam-inert)' },
  write_off: { label: 'Written Off', color: 'var(--st-blocked)' },
  blocked: { label: 'Blocked', color: 'var(--st-blocked)' },
  holdout: { label: 'Held out (control)', color: 'var(--st-holdout)' },
}

/** What has to happen before the money can arrive (backend reason_table). */
export const FIX_META = {
  temporary_glitch: { label: 'Temporary glitch', color: 'var(--fam-transient)' },
  customer_mistake: { label: 'Customer typo', color: 'var(--fam-transient)' },
  needs_other_method: { label: 'Needs other method', color: 'var(--fam-hard)' },
  merchant_setup: { label: 'Merchant setup', color: 'var(--fam-inert)' },
  mandate_issue: { label: 'Mandate issue', color: 'var(--st-queued)' },
  already_paid: { label: 'Already paid', color: 'var(--st-confirmed)' },
  customer_dropped: { label: 'Left or timed out', color: 'var(--fam-sand)' },
  still_pending: { label: 'Still pending', color: 'var(--st-holdout)' },
  unclear: { label: 'Unclear', color: 'var(--st-blocked)' },
}

/** Who made a decision. Rules are free and reproducible; AI only for unclear. */
export const DECIDER_META = {
  rules: { label: 'Rules', hint: 'Razorpay reason table' },
  policy: { label: 'Policy', hint: 'Fixed recovery policy' },
  ai: { label: 'Claude', hint: 'Rules could not read it' },
  fallback: { label: 'Fallback', hint: 'Claude was needed but unavailable' },
}

/** Payment rails. */
export const METHOD_COLOR = {
  upi: 'var(--fam-transient)',
  card: 'var(--fam-hard)',
  netbanking: 'var(--fam-sand)',
  emandate: 'var(--fam-inert)',
  nach: 'var(--fam-inert)',
  subscription: 'var(--st-queued)',
  recurring: 'var(--st-queued)',
  wallet: 'var(--st-holdout)',
}

/** Audit-trail step glyphs. */
export const ACTION_META = {
  gate_check: { label: 'Compliance Gate', glyph: '⬡' },
  classify_done: { label: 'Diagnosed', glyph: '◈' },
  held_out: { label: 'Held Out (control group)', glyph: '◌' },
  strategy_selected: { label: 'Action Chosen', glyph: '◉' },
  outreach_check: { label: 'Timing / Contact Rule', glyph: '◷' },
  execute_start: { label: 'Execution Started', glyph: '▶' },
  execute_done: { label: 'Execution Done', glyph: '✓' },
  message: { label: 'Customer Email', glyph: '✉' },
  link_cancelled: { label: 'Link Cancelled (paid elsewhere)', glyph: '⊘' },
  retry_scheduled: { label: 'Deferred', glyph: '↻' },
  recovery_confirmed: { label: 'Paid (confirmed)', glyph: '₹' },
  recovery_lapsed: { label: 'Not paid', glyph: '·' },
  holdout_lapsed: { label: 'Did not pay on own', glyph: '·' },
  error: { label: 'Error', glyph: '✕' },
}

export const fixMeta = (k) => FIX_META[k] || { label: k || 'Unclear', color: 'var(--muted)' }
export const deciderMeta = (k) => DECIDER_META[k] || { label: k || '—', hint: '' }
export const classMeta = (k) =>
  CLASS_META[k] || { label: k || 'Unknown', color: 'var(--muted)', family: 'inert', posture: '' }
export const strategyMeta = (k) =>
  STRATEGY_META[k] || { label: k || '—', color: 'var(--muted)' }
export const methodColor = (k) => METHOD_COLOR[k] || 'var(--muted)'

/** ₹ from paise, Indian digit grouping. */
export function inr(paise, { decimals = 0 } = {}) {
  const n = Number(paise || 0) / 100
  return '₹' + n.toLocaleString('en-IN', { maximumFractionDigits: decimals })
}

/** Compact ₹ for stat tiles: ₹1.2L, ₹3.4Cr. */
export function inrCompact(paise) {
  const n = Number(paise || 0) / 100
  if (n >= 1e7) return '₹' + (n / 1e7).toFixed(n >= 1e8 ? 0 : 1) + 'Cr'
  if (n >= 1e5) return '₹' + (n / 1e5).toFixed(n >= 1e6 ? 0 : 1) + 'L'
  if (n >= 1e3) return '₹' + (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'K'
  return '₹' + n.toLocaleString('en-IN', { maximumFractionDigits: 0 })
}

export function timeAgo(iso) {
  if (!iso) return '—'
  const d = Math.floor((Date.now() - new Date(iso).getTime()) / 1000)
  if (!Number.isFinite(d)) return '—'
  if (d < 0) return 'just now'
  if (d < 60) return 'just now'
  if (d < 3600) return `${Math.floor(d / 60)}m ago`
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`
  return `${Math.floor(d / 86400)}d ago`
}

export function untilTime(iso) {
  if (!iso) return '—'
  const mins = Math.ceil((new Date(iso).getTime() - Date.now()) / 60000)
  if (!Number.isFinite(mins)) return '—'
  return mins > 0 ? `in ${mins}m` : 'due now'
}

export function fmtDateTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleString('en-IN', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}

/** Clamp any number to a 0–100 percentage. */
export function pct(value) {
  const n = Number(value)
  if (!Number.isFinite(n)) return 0
  return Math.max(0, Math.min(100, n))
}

/** A percentage as display text — whole numbers stay whole. */
export function pctText(value) {
  const n = pct(value)
  return (Number.isInteger(n) ? n.toFixed(0) : n.toFixed(1)) + '%'
}

/**
 * A payment id trimmed for display. One implementation so the same payment
 * renders identically on every screen.
 */
export function shortId(id, max = 14) {
  const core = String(id || '').replace(/^pay_(test_)?/, '')
  if (!core) return '—'
  return core.length > max ? `${core.slice(0, max)}…` : core
}

/** Last `n` characters of an id — for compact batch references. */
export function tailId(id, n = 8) {
  return id ? String(id).slice(-n) : '—'
}

export function fmtTime(iso) {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleTimeString('en-IN', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}
