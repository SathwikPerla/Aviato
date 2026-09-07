import { T } from './theme'

/**
 * The Aviato mark — one definition, used by every page.
 *
 * Reads as a payment that dropped (the terracotta dot, low-left) recovering
 * along a rising arc and breaking out to the upper right. Deliberately *not*
 * a closed ring with a stroke through it: at nav size a slashed circle reads
 * as a prohibition sign, which is the opposite of what this product does. The
 * arc stays open on the upper-left so the rising stroke exits cleanly.
 *
 * Matches `public/favicon.svg`.
 */
export default function Mark({ size = 24, title }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 28 28"
      fill="none"
      role={title ? 'img' : undefined}
      aria-label={title || undefined}
      aria-hidden={title ? undefined : 'true'}
      focusable="false"
      style={{ display: 'block', flexShrink: 0 }}
    >
      {/* The recovery arc: starts low-left, curves up and out to the right. */}
      <path
        d="M6 22 C 6 12.5, 12.5 6.6, 22 6.2"
        stroke={T.amber}
        strokeWidth="2.4"
        strokeLinecap="round"
      />
      {/* Arrowhead closing the upward movement. */}
      <path
        d="M17.4 3 L 23.4 6.3 L 18.2 10.4"
        stroke={T.amberLit}
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      {/* The dropped payment, at the foot of the curve. */}
      <circle cx="6" cy="22" r="2.7" fill={T.terra} />
    </svg>
  )
}
