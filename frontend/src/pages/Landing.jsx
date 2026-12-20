import { useEffect, useState } from 'react'
import { T, classMeta, strategyMeta, inr } from '../theme'
import { BASE } from '../api'
import Mark from '../Mark'


const MONO = 'var(--font-mono)'
const DISPLAY = 'var(--font-display)'

/** Family word for the shared failure-class colours (colour groups posture). */
const FAMILY_LABEL = {
  transient: 'Transient',
  hard: 'Hard decline',
  behavioural: 'Customer-side',
  inert: 'Inert',
}

const LOOP = [
  {
    n: '01',
    title: 'Detect',
    body: 'Ingest a batch of failed, abandoned and lapsed payments — bank timeouts, UPI drops, card declines, dead AutoPay mandates — and gate every one against the stopping rules before a single rupee of work is done.',
  },
  {
    n: '02',
    title: 'Diagnose',
    body: 'Plain rules read Razorpay’s own failure reason (98 of them mapped) and decide what has to happen before the money can arrive. Only the payments the rules cannot read go to Claude, which returns a typed verdict, never free text.',
  },
  {
    n: '03',
    title: 'Intervene',
    body: 'A fixed policy picks the action: a Razorpay payment link emailed to the customer in English, Hindi or Telugu, or a hand-off to the merchant. Before anything is sent, Aviato checks (in live mode) that the order is not already paid, respects quiet hours and NPCI’s AutoPay limits, and never emails one customer twice in a day.',
  },
  {
    n: '04',
    title: 'Audit',
    body: 'Every decision is written to the trail before the action fires, never after. Each batch reports eligible volume, initiated actions, webhook-confirmed captures and the rupees that actually came back.',
  },
]

const SCOPE = [
  { value: '98', label: 'Razorpay failure reasons mapped' },
  { value: '20%', label: 'Held out as a control group' },
  { value: '3', label: 'Languages for customer emails' },
  { value: '100%', label: 'Actions logged pre-execution' },
]

const COVERAGE = [
  {
    key: 'bank_timeout',
    rails: 'netbanking · card',
    action: 'Email a link to pay again the same way; after two misses, offer another method.',
    strategies: ['retry_same_method'],
  },
  {
    key: 'upi_failure',
    rails: 'upi',
    action: 'Wrong PIN or a timeout gets a retry link; a refusing UPI app gets another method.',
    strategies: ['retry_same_method', 'retry_alternate_method'],
  },
  {
    key: 'card_decline',
    rails: 'card',
    action: 'Email a payment link so the customer can pick a different method.',
    strategies: ['send_payment_link'],
  },
  {
    key: 'checkout_abandon',
    rails: 'upi · card · netbanking',
    action: 'Email a 24-hour link that drops the customer back into checkout.',
    strategies: ['send_recovery_link'],
  },
  {
    key: 'subscription_lapse',
    rails: 'subscription · recurring',
    action: 'Short of funds: ask again later. Broken mandate: the merchant asks for a new one.',
    strategies: ['retry_mandate', 'escalate_to_merchant'],
  },
  {
    key: 'mandate_failure',
    rails: 'emandate · nach',
    action: 'Retry within NPCI’s 1 + 3 limit and outside peak hours, then hand to the merchant.',
    strategies: ['retry_mandate', 'escalate_to_merchant'],
  },
]

const eyebrowStyle = {
  fontFamily: MONO,
  fontSize: '0.68rem',
  letterSpacing: '0.16em',
  textTransform: 'uppercase',
  color: T.muted,
}

export default function Landing({ onEnter }) {
  const [config, setConfig] = useState(null)
  const [settled, setSettled] = useState(false)

  useEffect(() => {
    let live = true
    const controller = new AbortController()

    fetch(`${BASE}/config`, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!live) return
        if (data) setConfig(data)
        setSettled(true)
      })
      .catch(() => {
        /* landing page must render with the API down */
        if (live) setSettled(true)
      })

    return () => {
      live = false
      controller.abort()
    }
  }, [])

  const rules = (config && config.stopping_rules) || {}
  const compliance = [
    {
      figure: String(rules.max_retries ?? 4),
      unit: 'attempts',
      name: 'Hard retry cap',
      body: 'A payment is never touched more than this, whatever the strategy says.',
    },
    {
      figure: String(rules.cooldown_minutes ?? 45),
      unit: 'minutes',
      name: 'Cooldown floor',
      body: 'Anything inside the window is parked on the scheduler, not hammered.',
    },
    {
      figure: inr(rules.min_amount_paise ?? 1500),
      unit: 'minimum',
      name: 'Value floor',
      body: 'Below this the recovery costs more than the payment is worth. Skip it.',
    },
    {
      figure: String(rules.max_age_hours ?? 96),
      unit: 'hours',
      name: 'Recovery window',
      body: 'Past this age the attempt is a nuisance, so the agent writes it off.',
    },
  ]

  return (
    <div className="flex min-h-screen flex-col">
      {/* ── Nav ─────────────────────────────────────────────── */}
      <header
        style={{
          position: 'sticky',
          top: 0,
          zIndex: 20,
          background: T.surface,
          borderBottom: `1px solid ${T.border}`,
        }}
      >
        <div className="mx-auto flex w-full max-w-6xl items-center justify-between gap-4 px-6 py-3.5 sm:px-10">
          <div className="flex items-center gap-2.5">
            <Mark />
            <span
              style={{
                fontFamily: DISPLAY,
                fontSize: '1.18rem',
                fontWeight: 700,
                letterSpacing: '-0.02em',
                color: T.text,
              }}
            >
              Aviato
            </span>
          </div>
          <span
            className="whitespace-nowrap rounded-full px-3 py-1"
            style={{
              fontFamily: MONO,
              fontSize: '0.66rem',
              letterSpacing: '0.04em',
              color: T.text2,
              background: T.surface2,
              border: `1px solid ${T.border}`,
            }}
          >
            Razorpay Buildathon 2026 · Track 03
          </span>
        </div>
      </header>

      <main className="flex-1">
        {/* ── Hero ──────────────────────────────────────────── */}
        <section
          aria-labelledby="hero-heading"
          className="mx-auto w-full max-w-6xl px-6 pt-16 pb-14 sm:px-10 sm:pt-24 sm:pb-20"
        >
          <div className="av-rise flex flex-wrap items-center gap-3">
            <p style={eyebrowStyle}>AI Revenue Recovery · Track 03</p>
          </div>

          <h1
            id="hero-heading"
            className="av-rise mt-6 max-w-[24ch]"
            style={{
              fontFamily: DISPLAY,
              fontWeight: 700,
              fontSize: 'clamp(2.7rem, 7.6vw, 5.4rem)',
              lineHeight: 1.02,
              letterSpacing: '-0.035em',
              color: T.text,
            }}
          >
            Don&rsquo;t chase failed payments.
            <br />
            <span style={{ color: T.amber }}>Recover them.</span>
          </h1>

          <p
            className="av-rise mt-7 max-w-[52ch] text-[1.02rem] leading-[1.72]"
            style={{ color: T.text2 }}
          >
            Aviato is an agent that works a batch of broken payments end to end —{' '}
            <span style={{ color: T.text, fontWeight: 500 }}>
              detect → diagnose → intervene → audit
            </span>{' '}
            — inside retry, cooldown, value and age limits it cannot talk itself out of. It does
            not hand you a chart of what went wrong. It tells you what it did, on which payment,
            and how many rupees came back.
          </p>

          <div className="av-rise mt-9 flex flex-wrap items-center gap-x-6 gap-y-3">
            <button
              type="button"
              onClick={onEnter}
              className="inline-flex items-center gap-2 rounded-xl px-7 py-3.5 transition hover:brightness-110 active:scale-[0.985]"
              style={{
                background: T.amber,
                color: T.onAmber,
                border: 'none',
                fontFamily: 'inherit',
                fontSize: '0.95rem',
                fontWeight: 600,
                letterSpacing: '0.005em',
                cursor: 'pointer',
                boxShadow: 'var(--shadow-md)',
              }}
            >
              Open the console →
            </button>
            <span style={{ ...eyebrowStyle, letterSpacing: '0.1em' }}>
              Live batch stream · full audit trail · CSV export
            </span>
          </div>

          {/* Scope figures */}
          <div className="mt-14 grid grid-cols-2 gap-px lg:grid-cols-4" style={{ background: T.border }}>
            {SCOPE.map((tile) => (
              <div key={tile.label} className="px-5 py-6" style={{ background: T.surface }}>
                <div
                  className="av-tnum"
                  style={{
                    fontFamily: DISPLAY,
                    fontSize: '2.15rem',
                    fontWeight: 700,
                    lineHeight: 1,
                    letterSpacing: '-0.03em',
                    color: T.text,
                  }}
                >
                  {tile.value}
                </div>
                <div className="mt-2" style={{ ...eyebrowStyle, letterSpacing: '0.1em', lineHeight: 1.5 }}>
                  {tile.label}
                </div>
              </div>
            ))}
          </div>
        </section>

        {/* ── The agent loop ────────────────────────────────── */}
        <section
          aria-labelledby="loop-heading"
          className="mx-auto w-full max-w-6xl px-6 pb-16 sm:px-10 sm:pb-20"
        >
          <div style={{ borderTop: `1px solid ${T.border}` }} className="pt-12">
            <p style={eyebrowStyle}>The agent loop</p>
            <h2
              id="loop-heading"
              className="mt-3 max-w-[34ch]"
              style={{
                fontFamily: DISPLAY,
                fontSize: 'clamp(1.6rem, 3.4vw, 2.3rem)',
                fontWeight: 600,
                letterSpacing: '-0.028em',
                color: T.text,
              }}
            >
              Four passes over every payment, in the same order, every time.
            </h2>

            <ol className="mt-9 grid grid-cols-1 gap-px sm:grid-cols-2 lg:grid-cols-4" style={{ background: T.border }}>
              {LOOP.map((item) => (
                <li key={item.n} className="p-6" style={{ background: T.surface }}>
                  <div
                    className="av-tnum"
                    style={{
                      fontFamily: MONO,
                      fontSize: '0.72rem',
                      letterSpacing: '0.1em',
                      color: T.amberDeep,
                    }}
                  >
                    {item.n}
                  </div>
                  <h3
                    className="mt-2"
                    style={{
                      fontFamily: DISPLAY,
                      fontSize: '1.32rem',
                      fontWeight: 600,
                      letterSpacing: '-0.02em',
                      color: T.text,
                    }}
                  >
                    {item.title}
                  </h3>
                  <p className="mt-2.5 text-[0.84rem] leading-[1.62]" style={{ color: T.muted }}>
                    {item.body}
                  </p>
                </li>
              ))}
            </ol>
          </div>
        </section>

        {/* ── Compliance strip ──────────────────────────────── */}
        <section
          aria-labelledby="rules-heading"
          className="mx-auto w-full max-w-6xl px-6 pb-16 sm:px-10 sm:pb-20"
        >
          <div
            className="overflow-hidden"
            style={{
              border: `1px solid ${T.borderLit}`,
              borderRadius: 'var(--radius-lg)',
              background: T.surface,
            }}
          >
            <div
              className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-2 px-6 py-5 sm:px-8"
              style={{ borderBottom: `1px solid ${T.border}`, background: T.surface2 }}
            >
              <div>
                <p style={eyebrowStyle}>Stopping rules · checked before the model is ever called</p>
                <h2
                  id="rules-heading"
                  className="mt-2"
                  style={{
                    fontFamily: DISPLAY,
                    fontSize: 'clamp(1.5rem, 3vw, 2.05rem)',
                    fontWeight: 600,
                    letterSpacing: '-0.028em',
                    color: T.text,
                  }}
                >
                  The agent is allowed to stop. Usually it must.
                </h2>
              </div>
              {settled && (
                <p
                  style={{
                    fontFamily: MONO,
                    fontSize: '0.66rem',
                    letterSpacing: '0.06em',
                    color: config ? T.text2 : T.dim,
                  }}
                >
                  {config ? 'live from GET /config' : 'defaults · API unreachable'}
                </p>
              )}
            </div>

            <div className="grid grid-cols-1 gap-px sm:grid-cols-2 lg:grid-cols-4" style={{ background: T.border }}>
              {compliance.map((rule) => (
                <div key={rule.name} className="px-6 py-7" style={{ background: T.surface }}>
                  <div className="flex items-baseline gap-1.5">
                    <span
                      className="av-tnum"
                      style={{
                        fontFamily: DISPLAY,
                        fontSize: '2.6rem',
                        fontWeight: 700,
                        lineHeight: 1,
                        letterSpacing: '-0.04em',
                        color: T.amber,
                      }}
                    >
                      {rule.figure}
                    </span>
                    <span
                      style={{
                        fontFamily: MONO,
                        fontSize: '0.68rem',
                        letterSpacing: '0.08em',
                        color: T.muted,
                      }}
                    >
                      {rule.unit}
                    </span>
                  </div>
                  <div
                    className="mt-3"
                    style={{ fontSize: '0.92rem', fontWeight: 600, color: T.text }}
                  >
                    {rule.name}
                  </div>
                  <p className="mt-1.5 text-[0.82rem] leading-[1.6]" style={{ color: T.muted }}>
                    {rule.body}
                  </p>
                </div>
              ))}
            </div>

            <p
              className="px-6 py-4 text-[0.82rem] sm:px-8"
              style={{ borderTop: `1px solid ${T.border}`, color: T.text2 }}
            >
              A blocked payment is a logged outcome, not a silent drop: the rule that fired, the
              reason, and the cooldown it was re-queued for all land in the audit trail. Exhaust
              the retries and the payment escalates to a human with its full history attached.
            </p>
          </div>
        </section>

        {/* ── Recovery coverage ─────────────────────────────── */}
        <section
          aria-labelledby="coverage-heading"
          className="mx-auto w-full max-w-6xl px-6 pb-16 sm:px-10 sm:pb-20"
        >
          <div style={{ borderTop: `1px solid ${T.border}` }} className="pt-12">
            <p style={eyebrowStyle}>Recovery coverage</p>
            <h2
              id="coverage-heading"
              className="mt-3 max-w-[38ch]"
              style={{
                fontFamily: DISPLAY,
                fontSize: 'clamp(1.6rem, 3.4vw, 2.3rem)',
                fontWeight: 600,
                letterSpacing: '-0.028em',
                color: T.text,
              }}
            >
              Six failure classes, six different answers.
            </h2>

            <div
              className="mt-8 overflow-x-auto"
              style={{
                border: `1px solid ${T.border}`,
                borderRadius: 'var(--radius)',
                background: T.surface,
              }}
            >
              <table
                className="w-full min-w-[46rem]"
                style={{ borderCollapse: 'collapse', textAlign: 'left' }}
              >
                <caption
                  className="px-6 py-4 text-left text-[0.8rem] leading-[1.6]"
                  style={{ color: T.muted }}
                >
                  Failure class, the rails it arrives on, and the action Aviato takes. Dot colour
                  groups the recovery posture — the label always names the exact class.
                </caption>
                <thead>
                  <tr style={{ background: T.surface2 }}>
                    <th
                      scope="col"
                      className="px-6 py-3"
                      style={{
                        ...eyebrowStyle,
                        letterSpacing: '0.12em',
                        borderTop: `1px solid ${T.border}`,
                        borderBottom: `1px solid ${T.border}`,
                        fontWeight: 500,
                      }}
                    >
                      Failure class
                    </th>
                    <th
                      scope="col"
                      className="px-6 py-3"
                      style={{
                        ...eyebrowStyle,
                        letterSpacing: '0.12em',
                        borderTop: `1px solid ${T.border}`,
                        borderBottom: `1px solid ${T.border}`,
                        fontWeight: 500,
                      }}
                    >
                      Rails
                    </th>
                    <th
                      scope="col"
                      className="px-6 py-3"
                      style={{
                        ...eyebrowStyle,
                        letterSpacing: '0.12em',
                        borderTop: `1px solid ${T.border}`,
                        borderBottom: `1px solid ${T.border}`,
                        fontWeight: 500,
                      }}
                    >
                      Agent action
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {COVERAGE.map((row, i) => {
                    const meta = classMeta(row.key)
                    return (
                      <tr
                        key={row.key}
                        style={{
                          borderTop: i === 0 ? 'none' : `1px solid ${T.borderSoft}`,
                        }}
                      >
                        <td className="px-6 py-4 align-top">
                          <div className="flex items-center gap-2.5">
                            <span
                              aria-hidden="true"
                              style={{
                                width: 9,
                                height: 9,
                                borderRadius: 99,
                                background: meta.color,
                                flex: 'none',
                                display: 'inline-block',
                              }}
                            />
                            <span
                              style={{ fontSize: '0.9rem', fontWeight: 600, color: T.text }}
                            >
                              {meta.label}
                            </span>
                          </div>
                          <span
                            className="mt-1.5 inline-block"
                            style={{
                              fontFamily: MONO,
                              fontSize: '0.62rem',
                              letterSpacing: '0.1em',
                              textTransform: 'uppercase',
                              color: T.muted,
                            }}
                          >
                            {FAMILY_LABEL[meta.family] || 'Unclassified'}
                          </span>
                        </td>
                        <td
                          className="px-6 py-4 align-top"
                          style={{
                            fontFamily: MONO,
                            fontSize: '0.74rem',
                            color: T.text2,
                            whiteSpace: 'nowrap',
                          }}
                        >
                          {row.rails}
                        </td>
                        <td className="px-6 py-4 align-top">
                          <div style={{ fontSize: '0.86rem', color: T.text2 }}>{row.action}</div>
                          <div
                            className="mt-1.5"
                            style={{
                              fontFamily: MONO,
                              fontSize: '0.66rem',
                              letterSpacing: '0.06em',
                              color: T.dim,
                            }}
                          >
                            {row.strategies.map((s) => strategyMeta(s).label).join(' → ')}
                          </div>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </section>
      </main>

      {/* ── Footer ──────────────────────────────────────────── */}
      <footer style={{ borderTop: `1px solid ${T.border}`, background: T.surface }}>
        <div className="mx-auto flex w-full max-w-6xl flex-wrap items-center justify-between gap-6 px-6 py-8 sm:px-10">
          <div className="flex items-start gap-3">
            <Mark size={22} />
            <div>
              <div
                style={{
                  fontFamily: DISPLAY,
                  fontSize: '1rem',
                  fontWeight: 700,
                  letterSpacing: '-0.02em',
                  color: T.text,
                }}
              >
                Aviato
              </div>
              <div style={{ ...eyebrowStyle, letterSpacing: '0.1em', marginTop: 2 }}>
                detect → diagnose → intervene → audit
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
            <span style={{ fontSize: '0.82rem', color: T.muted }}>
              Measured recovery across a batch, with the receipts.
            </span>
            <button
              type="button"
              onClick={onEnter}
              className="inline-flex items-center gap-2 rounded-lg px-5 py-2.5 transition hover:brightness-110 active:scale-[0.985]"
              style={{
                background: 'transparent',
                color: T.amber,
                border: `1px solid ${T.amberRing}`,
                fontFamily: 'inherit',
                fontSize: '0.85rem',
                fontWeight: 500,
                cursor: 'pointer',
              }}
            >
              Open the console →
            </button>
          </div>
        </div>
      </footer>
    </div>
  )
}
