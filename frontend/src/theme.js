/**
 * Aviato design tokens — "Amber Twilight".
 *
 * Single source of truth for anything a component needs in JS (inline
 * styles, SVG strokes, chart fills). Every value here mirrors a CSS custom
 * property in `index.css`; import from here rather than hardcoding hex, so
 * the palette stays swappable in one place.
 */

/** Raw brand palette. */
export const BRAND = {
  amber: '#E39A4B', // primary
  terra: '#B8543F', // secondary
  plum: '#3D2545', // accent
  cream: '#F8EBD9', // neutral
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

/** Literal hex — for canvas/SVG contexts that can't resolve CSS vars. */
export const HEX = {
  bg: '#140A17',
  surface: '#211425',
  surface2: '#2E1E33',
  surface3: '#3D2545',
  border: '#3E2C44',
  borderLit: '#533D5A',
  text: '#F8EBD9',
  muted: '#978C7E',
  dim: '#6D6357',
  amber: '#E39A4B',
  amberLit: '#F2B96F',
  amberDeep: '#C78234',
  terra: '#B8543F',
}

/**
 * Outcome status. Reserved — never reuse these for a data series. Each is
 * always rendered with a dot/icon *and* a text label, so the state is never
 * communicated by colour alone.
 */
export const STATUS = {
  initiated: { color: 'var(--st-initiated)', label: 'Initiated' },
  confirmed: { color: 'var(--st-confirmed)', label: 'Confirmed' },
  failed: { color: 'var(--st-failed)', label: 'Failed' },
  blocked: { color: 'var(--st-blocked)', label: 'Blocked' },
  queued: { color: 'var(--st-queued)', label: 'Queued' },
}

/**
 * Failure classes, grouped by *recovery posture* rather than by arbitrary
 * hue. The three saturated families were validated all-pairs on the dark
 * surfaces (CVD ΔE 13.9 deutan, normal-vision ΔE 16.0, every one ≥ 3:1);
 * `sand` is a light neutral tint separated from all three by lightness.
 *
 * `label` is rendered next to the swatch in every single usage, so colour
 * is reinforcement, never the identity channel.
 */
export const CLASS_META = {
  bank_timeout: {
    label: 'Bank Timeout',
    color: 'var(--fam-transient)',
    family: 'transient',
    posture: 'Transient — the same rail should work on a retry',
  },
  upi_failure: {
    label: 'UPI Failure',
    color: 'var(--fam-transient)',
    family: 'transient',
    posture: 'Transient — retry UPI, then offer another rail',
  },
  card_decline: {
    label: 'Card Decline',
    color: 'var(--fam-hard)',
    family: 'hard',
    posture: 'Hard decline — the customer must pick another method',
  },
  mandate_failure: {
    label: 'Mandate Failure',
    color: 'var(--fam-hard)',
    family: 'hard',
    posture: 'Hard decline — NPCI-sequenced mandate retry, then escalate',
  },
  subscription_lapse: {
    label: 'Subscription Lapse',
    color: 'var(--fam-hard)',
    family: 'hard',
    posture: 'Hard decline — the stored credential needs re-authorising',
  },
  checkout_abandon: {
    label: 'Checkout Abandon',
    color: 'var(--fam-sand)',
    family: 'behavioural',
    posture: 'Customer-side — re-engage with a time-bound link',
  },
  unknown: {
    label: 'Unknown',
    color: 'var(--fam-inert)',
    family: 'inert',
    posture: 'Unclassified — escalate if it is worth a human, else write off',
  },
  blocked_by_rule: {
    label: 'Blocked by Rule',
    color: 'var(--st-blocked)',
    family: 'inert',
    posture: 'Never reached the model — a stopping rule fired first',
  },
}

/** Recovery strategies. Amber = automated retry, terracotta = new rail, plum = human. */
export const STRATEGY_META = {
  retry_same_method: { label: 'Retry Same', color: 'var(--fam-transient)' },
  retry_alternate_method: { label: 'Retry Alternate', color: 'var(--amber-lit)' },
  send_payment_link: { label: 'Payment Link', color: 'var(--fam-hard)' },
  send_recovery_link: { label: 'Recovery Link', color: 'var(--fam-sand)' },
  retry_mandate: { label: 'Retry Mandate', color: 'var(--st-queued)' },
  escalate_to_merchant: { label: 'Escalated', color: 'var(--fam-inert)' },
  write_off: { label: 'Written Off', color: 'var(--st-blocked)' },
  blocked: { label: 'Blocked', color: 'var(--st-blocked)' },
}

/** Payment rails. Lightness-stepped along the sunset arc. */
export const METHOD_COLOR = {
  upi: 'var(--amber)',
  card: 'var(--fam-hard)',
  netbanking: 'var(--fam-transient)',
  emandate: 'var(--st-queued)',
  nach: 'var(--fam-inert)',
  subscription: 'var(--terra-lit)',
  recurring: 'var(--fam-sand)',
}

/** Audit-trail step glyphs. */
export const ACTION_META = {
  gate_check: { label: 'Compliance Gate', glyph: '⬡' },
  classify_done: { label: 'Classified', glyph: '◈' },
  strategy_selected: { label: 'Strategy Selected', glyph: '◉' },
  execute_start: { label: 'Execution Started', glyph: '▶' },
  execute_done: { label: 'Execution Done', glyph: '✓' },
  error: { label: 'Error', glyph: '✕' },
}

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
