/**
 * Aviato — the "is it working?" panels on the Recovery console.
 *
 *  LiftPanel        treated vs held-out control group: the honest number
 *  DiagnosisPanel   who diagnosed each payment (rules / Claude / fallback)
 *                   and what has to happen before the money can arrive
 *  MerchantNote     the plain-English weekly note for the shop owner
 *  OutboxPanel      every customer email sent, or drafted in dry-run
 *
 * Every number shown here comes from the API as-is. Colour is never the only
 * carrier of meaning: every swatch has its label printed beside it.
 */
import { useState } from 'react'
import { T, STATUS, fixMeta, deciderMeta, inr, inrCompact, timeAgo } from '../theme'

const MONO = { fontFamily: 'var(--font-mono)', fontSize: '0.66rem' }

/* ── shared shell ─────────────────────────────────────────────────────── */

function Panel({ title, right, children, style }) {
  return (
    <section
      className="av-rise"
      style={{
        border: `1px solid ${T.border}`,
        borderRadius: 'var(--radius-lg)',
        background: T.surface,
        overflow: 'hidden',
        display: 'flex',
        flexDirection: 'column',
        ...style,
      }}
    >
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
        <h2
          style={{
            margin: 0,
            fontSize: '0.63rem',
            fontWeight: 700,
            textTransform: 'uppercase',
            letterSpacing: '0.14em',
            color: T.text2,
          }}
        >
          {title}
        </h2>
        {right}
      </div>
      <div style={{ padding: '1.1rem 1.15rem 1.2rem', flex: 1 }}>{children}</div>
    </section>
  )
}

function Pill({ children, color = T.muted, bg = T.surface2, border = T.border, title }) {
  return (
    <span
      title={title}
      style={{
        display: 'inline-flex',
        alignItems: 'center',
        gap: '0.3rem',
        padding: '0.1rem 0.5rem',
        borderRadius: '999px',
        fontSize: '0.64rem',
        fontWeight: 600,
        letterSpacing: '0.03em',
        whiteSpace: 'nowrap',
        fontFamily: 'var(--font-mono)',
        background: bg,
        border: `1px solid ${border}`,
        color,
      }}
    >
      {children}
    </span>
  )
}

function Swatch({ color }) {
  return (
    <span
      aria-hidden="true"
      style={{
        width: '0.6rem',
        height: '0.6rem',
        borderRadius: '2px',
        background: color,
        flexShrink: 0,
        display: 'inline-block',
      }}
    />
  )
}

function Footnote({ children }) {
  return (
    <p style={{ fontSize: '0.7rem', color: T.dim, lineHeight: 1.5, margin: '0.6rem 0 0' }}>
      {children}
    </p>
  )
}

/** SQLite's datetime('now') is UTC with no zone marker; say so. */
const utc = (s) => (s && !/[zZ]|[+-]\d\d:\d\d$/.test(s) ? `${s.replace(' ', 'T')}Z` : s)

const pts = (x) => `${x >= 0 ? '+' : '−'}${Math.abs(x * 100).toFixed(1)} pts`
const rate = (x) => `${(x * 100).toFixed(1)}%`

/* ── 1. Did it help? ──────────────────────────────────────────────────── */

const VERDICT = {
  helped: { label: 'Helped', color: STATUS.confirmed.color },
  hurt: { label: 'Hurt', color: STATUS.failed.color },
  no_clear_difference: { label: 'No clear difference', color: T.text2 },
  not_enough_data: { label: 'Not enough data yet', color: T.muted },
}

/** One horizontal bar, both scaled to the larger of the two rates, labelled in text tokens. */
function RateBar({ label, color, paid, n, value, max }) {
  const width = max > 0 ? Math.max(0, Math.min(100, (value / max) * 100)) : 0
  return (
    <div style={{ display: 'grid', gridTemplateColumns: '7.5rem 1fr 7.5rem', gap: '0.75rem', alignItems: 'center' }}>
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem', fontSize: '0.78rem', color: T.text2 }}>
        <Swatch color={color} />
        {label}
      </span>
      <div
        title={`${label}: ${paid} of ${n} paid (${rate(value)})`}
        style={{ height: '0.7rem', background: T.surface3, borderRadius: '2px' }}
      >
        <div
          style={{
            width: `${width}%`,
            height: '100%',
            background: color,
            borderRadius: '0 4px 4px 0',
            transition: 'width 0.6s ease',
          }}
        />
      </div>
      <span className="av-tnum" style={{ fontSize: '0.78rem', color: T.text, textAlign: 'right' }}>
        {rate(value)} <span style={{ color: T.dim }}>({paid}/{n})</span>
      </span>
    </div>
  )
}

export function LiftPanel({ lift }) {
  if (!lift) {
    return (
      <Panel title="Did Aviato help?">
        <p style={{ fontSize: '0.8rem', color: T.muted, margin: 0 }}>Loading…</p>
      </Panel>
    )
  }
  const t = lift.treated || { n: 0, paid: 0, rate: 0 }
  const h = lift.holdout || { n: 0, paid: 0, rate: 0 }
  const verdict = VERDICT[lift.verdict] || VERDICT.not_enough_data
  const interval = lift.interval_95
  const max = Math.max(t.rate, h.rate, 0.05)

  let sentence
  if (lift.verdict === 'not_enough_data') {
    sentence = `Each group needs at least ${lift.min_group_size} payments before the comparison means anything. So far: ${t.n} contacted, ${h.n} held out.`
  } else if (lift.verdict === 'helped') {
    sentence = `Customers Aviato contacted paid more often than customers it left alone, and the gap is bigger than chance would explain.`
  } else if (lift.verdict === 'hurt') {
    sentence = `Customers Aviato contacted paid less often than customers it left alone. Worth looking at the messages.`
  } else {
    sentence = `The gap between the two groups is small enough that it could be chance. More payments are needed to tell.`
  }

  return (
    <Panel
      title="Did Aviato help?"
      right={
        <span style={{ display: 'inline-flex', gap: '0.4rem' }}>
          {lift.simulated && (
            <Pill color={T.amber} bg={T.amberWash} border={T.amberRing} title={lift.assumption_note}>
              simulated
            </Pill>
          )}
          <Pill>{lift.holdout_percent}% held out</Pill>
        </span>
      }
    >
      <div style={{ display: 'flex', alignItems: 'baseline', gap: '0.75rem', flexWrap: 'wrap' }}>
        <span
          style={{
            fontFamily: 'var(--font-display)',
            fontSize: '1.6rem',
            fontWeight: 700,
            letterSpacing: '-0.02em',
            color: verdict.color,
          }}
        >
          {verdict.label}
        </span>
        {lift.verdict !== 'not_enough_data' && (
          <span className="av-tnum" style={{ fontSize: '0.85rem', color: T.text2 }}>
            {pts(lift.lift)} payment rate
          </span>
        )}
      </div>
      <p style={{ fontSize: '0.8rem', color: T.muted, lineHeight: 1.55, margin: '0.35rem 0 1rem' }}>
        {sentence}
      </p>

      <div style={{ display: 'flex', flexDirection: 'column', gap: '0.6rem' }}>
        <RateBar label="Contacted" color={T.amber} paid={t.paid} n={t.n} value={t.rate} max={max} />
        <RateBar label="Left alone" color={STATUS.holdout.color} paid={h.paid} n={h.n} value={h.rate} max={max} />
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(11rem, 1fr))',
          gap: '0.75rem',
          marginTop: '1.1rem',
        }}
      >
        <div>
          <div style={{ fontSize: '0.64rem', fontWeight: 700, letterSpacing: '0.1em', textTransform: 'uppercase', color: T.muted }}>
            Extra money from Aviato
          </div>
          <div className="av-tnum" style={{ fontFamily: 'var(--font-display)', fontSize: '1.35rem', fontWeight: 700, color: T.text }}>
            {lift.incremental_amount > 0 ? inr(lift.incremental_amount) : '—'}
          </div>
          <div style={{ fontSize: '0.68rem', color: T.dim }}>beyond what customers paid back on their own</div>
        </div>
        <div>
          <div style={{ fontSize: '0.64rem', fontWeight: 700, letterSpacing: '0.1em', textTransform: 'uppercase', color: T.muted }}>
            95% range of the gap
          </div>
          <div className="av-tnum" style={{ fontFamily: 'var(--font-display)', fontSize: '1.35rem', fontWeight: 700, color: T.text }}>
            {interval && lift.verdict !== 'not_enough_data' ? `${pts(interval[0])} to ${pts(interval[1])}` : '—'}
          </div>
          <div style={{ fontSize: '0.68rem', color: T.dim }}>Newcombe interval; “helped” needs it fully above 0</div>
        </div>
      </div>

      {lift.simulated && lift.assumption_note && <Footnote>{lift.assumption_note}</Footnote>}
      {lift.limitations && <Footnote>{lift.limitations}</Footnote>}
    </Panel>
  )
}

/* ── 2. Diagnosis ─────────────────────────────────────────────────────── */

const DECIDER_COLOR = {
  rules: 'var(--fam-sand)',
  ai: 'var(--amber-lit)',
  fallback: 'var(--st-blocked)',
}

export function DiagnosisPanel({ diagnosis }) {
  const total = diagnosis?.total || 0
  const by = diagnosis?.by || {}
  const fixes = diagnosis?.fix_categories || []
  const order = ['rules', 'ai', 'fallback'].filter((k) => by[k])
  const maxFix = Math.max(1, ...fixes.map((f) => f.n))

  return (
    <Panel
      title="Why payments failed"
      right={total ? <Pill>{total} diagnosed</Pill> : null}
    >
      {!total ? (
        <p style={{ fontSize: '0.8rem', color: T.muted, margin: 0 }}>Run a batch to see the diagnosis.</p>
      ) : (
        <>
          <div style={{ fontSize: '0.72rem', color: T.muted, marginBottom: '0.45rem' }}>Who diagnosed them</div>
          <div
            role="img"
            aria-label={order.map((k) => `${deciderMeta(k).label}: ${by[k]}`).join(', ')}
            style={{ display: 'flex', height: '0.7rem', gap: '2px', borderRadius: '3px', overflow: 'hidden' }}
          >
            {order.map((k) => (
              <div
                key={k}
                title={`${deciderMeta(k).label}: ${by[k]} — ${deciderMeta(k).hint}`}
                style={{ flex: by[k], background: DECIDER_COLOR[k] || T.dim }}
              />
            ))}
          </div>
          <div style={{ display: 'flex', gap: '1rem', flexWrap: 'wrap', margin: '0.5rem 0 1.1rem' }}>
            {order.map((k) => (
              <span key={k} style={{ display: 'inline-flex', alignItems: 'center', gap: '0.4rem', fontSize: '0.74rem', color: T.text2 }}>
                <Swatch color={DECIDER_COLOR[k] || T.dim} />
                {deciderMeta(k).label}
                <span className="av-tnum" style={{ color: T.text, fontWeight: 600 }}>{by[k]}</span>
                <span style={{ color: T.dim }}>· {deciderMeta(k).hint}</span>
              </span>
            ))}
          </div>

          <div style={{ fontSize: '0.72rem', color: T.muted, marginBottom: '0.45rem' }}>What has to happen next</div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '0.45rem' }}>
            {fixes.map((f) => {
              const meta = fixMeta(f.fix_category)
              return (
                <div
                  key={f.fix_category}
                  style={{ display: 'grid', gridTemplateColumns: '9.5rem 1fr 6.5rem', gap: '0.7rem', alignItems: 'center' }}
                >
                  <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.45rem', fontSize: '0.76rem', color: T.text2 }}>
                    <Swatch color={meta.color} />
                    {meta.label}
                  </span>
                  <div style={{ height: '0.45rem', background: T.surface3, borderRadius: '2px' }}>
                    <div
                      style={{
                        width: `${(f.n / maxFix) * 100}%`,
                        height: '100%',
                        background: T.amber,
                        borderRadius: '0 4px 4px 0',
                      }}
                    />
                  </div>
                  <span className="av-tnum" style={{ fontSize: '0.74rem', color: T.text, textAlign: 'right' }}>
                    {f.n} <span style={{ color: T.dim }}>· {inrCompact(f.amount)}</span>
                  </span>
                </div>
              )
            })}
          </div>
        </>
      )}
    </Panel>
  )
}

/* ── 3. The merchant's note ───────────────────────────────────────────── */

export function MerchantNotePanel({ report, aiAvailable, onWrite }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const note = report?.note
  const facts = report?.facts

  const write = async () => {
    setBusy(true)
    setError(null)
    try {
      await onWrite()
    } catch (e) {
      setError(String(e?.message || e))
    } finally {
      setBusy(false)
    }
  }

  const writtenByAi = note?.written_by === 'ai'

  return (
    <Panel
      title="This week, for the shop owner"
      right={
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: '0.5rem' }}>
          {note && (
            <Pill
              color={writtenByAi ? T.amber : T.muted}
              bg={writtenByAi ? T.amberWash : T.surface2}
              border={writtenByAi ? T.amberRing : T.border}
              title={note.written_by}
            >
              {writtenByAi ? 'written by Claude' : 'built-in summary'}
            </Pill>
          )}
          <button
            type="button"
            onClick={write}
            disabled={busy || !aiAvailable || !facts?.payments}
            title={aiAvailable ? 'One Claude call. Every number is checked against the data.' : 'Add an Anthropic key to enable'}
            style={{
              padding: '0.25rem 0.7rem',
              borderRadius: 'var(--radius-sm)',
              fontSize: '0.72rem',
              fontWeight: 700,
              border: `1px solid ${T.amberRing}`,
              background: busy ? T.surface3 : T.surface,
              color: busy || !aiAvailable ? T.muted : T.amber,
              cursor: busy || !aiAvailable ? 'not-allowed' : 'pointer',
            }}
          >
            {busy ? 'Writing…' : 'Write with Claude'}
          </button>
        </span>
      }
    >
      {!note || !facts?.payments ? (
        <p style={{ fontSize: '0.8rem', color: T.muted, margin: 0 }}>
          Nothing to report yet. Run a batch first.
        </p>
      ) : (
        <>
          <p
            style={{
              fontFamily: 'var(--font-display)',
              fontSize: '1.08rem',
              fontWeight: 700,
              color: T.text,
              lineHeight: 1.35,
              margin: 0,
            }}
          >
            {note.headline}
          </p>
          {note.points?.length > 0 && (
            <ul style={{ margin: '0.7rem 0 0', paddingLeft: '1.1rem', color: T.text2, fontSize: '0.8rem', lineHeight: 1.6 }}>
              {note.points.map((p) => (
                <li key={p}>{p}</li>
              ))}
            </ul>
          )}
          {note.actions?.length > 0 && (
            <div
              style={{
                marginTop: '0.85rem',
                padding: '0.65rem 0.8rem',
                borderRadius: 'var(--radius)',
                background: T.amberGlow,
                border: `1px solid ${T.amberRing}`,
              }}
            >
              <div style={{ fontSize: '0.64rem', fontWeight: 700, letterSpacing: '0.1em', textTransform: 'uppercase', color: T.amberDeep || T.amber }}>
                What to do
              </div>
              <ul style={{ margin: '0.35rem 0 0', paddingLeft: '1.1rem', color: T.text, fontSize: '0.8rem', lineHeight: 1.6 }}>
                {note.actions.map((a) => (
                  <li key={a}>{a}</li>
                ))}
              </ul>
            </div>
          )}
          <Footnote>
            Last {facts.days} days · {facts.payments} failed payments · {facts.at_stake_rupees != null ? `₹${Number(facts.at_stake_rupees).toLocaleString('en-IN')}` : ''} at stake.
            {writtenByAi ? ' Every number in Claude’s note was checked against the data.' : ''}
          </Footnote>
          {note.written_by?.startsWith('template (') && (
            <p role="status" style={{ fontSize: '0.72rem', color: T.muted, margin: '0.5rem 0 0' }}>
              Claude’s note was not used: {note.written_by.slice(10, -1)}. Showing the built-in summary.
            </p>
          )}
          {error && (
            <p role="alert" style={{ fontSize: '0.72rem', color: STATUS.failed.color, margin: '0.5rem 0 0' }}>
              {error}
            </p>
          )}
        </>
      )}
    </Panel>
  )
}

/* ── 4. Outbox ────────────────────────────────────────────────────────── */

const MSG_STATUS = {
  sent: { label: 'sent', color: STATUS.confirmed.color },
  dry_run: { label: 'draft only', color: T.muted },
  failed: { label: 'failed', color: STATUS.failed.color },
}
const LANG = { en: 'English', hi: 'Hindi', te: 'Telugu' }

export function OutboxPanel({ messages, emailConfigured }) {
  const [open, setOpen] = useState(null)
  const rows = Array.isArray(messages) ? messages : []

  return (
    <Panel
      title="Customer emails"
      right={
        <Pill title="Every email goes only to the test inbox set in .env">
          {emailConfigured ? 'sending to test inbox' : 'dry run: no email set up'}
        </Pill>
      }
    >
      {rows.length === 0 ? (
        <p style={{ fontSize: '0.8rem', color: T.muted, margin: 0 }}>
          No emails yet. When Aviato sends a payment link, the email appears here.
        </p>
      ) : (
        <ul
          style={{
            listStyle: 'none',
            margin: 0,
            padding: 0,
            display: 'flex',
            flexDirection: 'column',
            gap: '0.4rem',
            maxHeight: '26rem',
            overflowY: 'auto',
          }}
        >
          {rows.map((m) => {
            const st = MSG_STATUS[m.status] || { label: m.status, color: T.muted }
            const expanded = open === m.id
            return (
              <li key={m.id} style={{ border: `1px solid ${T.borderSoft || T.border}`, borderRadius: 'var(--radius)' }}>
                <button
                  type="button"
                  onClick={() => setOpen(expanded ? null : m.id)}
                  aria-expanded={expanded}
                  style={{
                    width: '100%',
                    display: 'grid',
                    gridTemplateColumns: 'auto 1fr auto',
                    gap: '0.7rem',
                    alignItems: 'center',
                    padding: '0.55rem 0.75rem',
                    background: 'none',
                    border: 'none',
                    cursor: 'pointer',
                    textAlign: 'left',
                  }}
                >
                  <Pill color={st.color}>{st.label}</Pill>
                  <span style={{ minWidth: 0 }}>
                    <span
                      style={{
                        display: 'block',
                        fontSize: '0.8rem',
                        color: T.text,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {m.subject}
                    </span>
                    <span
                      style={{
                        ...MONO,
                        color: T.dim,
                        display: 'block',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {m.payment_id} · {LANG[m.language] || m.language} · {m.written_by === 'ai' ? 'written by Claude' : 'template'}
                    </span>
                  </span>
                  <span style={{ ...MONO, color: T.dim, whiteSpace: 'nowrap' }}>{timeAgo(utc(m.created_at))}</span>
                </button>
                {expanded && (
                  <div style={{ padding: '0 0.75rem 0.75rem' }}>
                    <pre
                      style={{
                        margin: 0,
                        padding: '0.7rem 0.8rem',
                        background: T.surface2,
                        borderRadius: 'var(--radius-sm)',
                        fontFamily: 'var(--font-sans)',
                        fontSize: '0.78rem',
                        color: T.text2,
                        whiteSpace: 'pre-wrap',
                        lineHeight: 1.55,
                      }}
                    >
                      {m.body}
                    </pre>
                    {m.link_url && (
                      <a
                        href={m.link_url}
                        target="_blank"
                        rel="noreferrer"
                        style={{ display: 'inline-block', marginTop: '0.45rem', fontSize: '0.74rem', color: T.amber }}
                      >
                        Open payment link ↗
                      </a>
                    )}
                    {m.error && (
                      <p style={{ fontSize: '0.72rem', color: STATUS.failed.color, margin: '0.4rem 0 0' }}>{m.error}</p>
                    )}
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </Panel>
  )
}
