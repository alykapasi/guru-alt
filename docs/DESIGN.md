# Guru — Design system

The one place visual decisions are made. Every value here lives as a token in
`frontend/src/theme/theme.css`; components use the token names, never raw values.

**Direction: a study desk, not a chatbot.** The page is the desk (a warm, slightly darker
surface); what Guru teaches arrives on sheets of paper laid on it, one short piece at a time.
The learner's own words are small notes in the margin. One teal for doing things, one marigold
for "your turn" and progress, and nothing else competing. Calm enough to think in, with small
moments of reward when something is learned.

*Not drawn from reference sites:* the UXKIN library was unreachable when this was written, so
the direction rests on the existing brand, the product's own goals and the rules below.

## Colour

60-30-10: neutrals carry the page, teal marks every action, marigold is rare and means "you".

| Token | Light | Dark | Role |
|---|---|---|---|
| `base-100` | oklch 98.5% paper | oklch 25% | **Paper**: cards, sheets, inputs, the composer |
| `base-200` | oklch 95.5% desk | oklch 21% | **Desk**: page background behind lessons and chat |
| `base-300` | oklch 90.5% | oklch 32% | Borders and dividers (borders before shadows) |
| `base-content` | oklch 27% warm ink | oklch 95% | Text. Faded text never below `/70` (S53) |
| `primary` | teal oklch 48% | teal oklch 64% | Buttons, links, focus rings, the active nav item |
| `accent` | marigold oklch 72% | oklch 75% | **Your turn**: check questions, progress, streak of correct answers. Used as a fill or a 15% tint with ink text, never as text on paper |
| `success` / `warning` / `error` | as before | as before | Grading outcomes and alerts only |

Block tones (lesson blocks, Stage B): *idea* = plain paper; *worked example* = paper with a teal
rule; *check* = marigold tint; *diagram* = paper; *recap* = teal tint.

## Typography

Two families. Body text is 17px, because maths and long reading both want it.

- **Display: Fraunces (variable, `SOFT` 50, `opsz` auto)** for page titles and lesson titles only.
  The soft axis takes the edge off the serif so it reads friendly, not academic.
- **Text: Atkinson Hyperlegible Next** for everything else. It was designed for legibility
  (distinct `Il1`, `O0`, open shapes), which matters when a learner is reading `x_1` beside `l`.
  It replaces Inter, the most default face there is.

| Utility | Size / line | Weight | Use |
|---|---|---|---|
| `text-display` | 56 / 60 | 600 | Landing hero only |
| `text-h1` | 36 / 44 | 600 | Page title |
| `text-h2` | 24 / 32 | 600 | Section, lesson title |
| `text-h3` | 18 / 26 | 600 | Card title |
| `text-body` | 17 / 28 | 400 | All reading text |
| `text-caption` | 14 / 20 | 500 | Labels, metadata |
| `text-eyebrow` | 12 / 16, +0.06em, uppercase | 600 | Block labels ("Worked example", "Your turn") |

Weights in use: 400, 500, 600. Reading measure: `max-w-reading` (68ch).

## Spacing

4px base, Tailwind's scale. Inside a card 16–20px; between transcript turns 24px; between page
sections 48px. Reading column `max-w-reading`; app chrome uses the full width.

## Shape and depth

- Radius: `field` 10px (inputs, buttons), `box` 16px (cards, sheets), `selector` 8px (checkboxes, toggles); chips use `rounded-full`.
- Depth: borders first. One shadow, `shadow-sheet`, for paper that sits on the desk (tutor
  sheets, the composer, an active lesson card). No other shadows, no glass, no gradients.

## Motion

- `--duration-quick` 150ms ease-out for hover and press; `--duration-enter` 220ms
  `cubic-bezier(0.2, 0.8, 0.2, 1)` for a new sheet arriving (opacity + 6px rise).
- Correct-answer moments may use one short scale pop (≤ 300ms). Nothing loops except the
  streaming caret.
- `prefers-reduced-motion`: every enter becomes an opacity fade or nothing.

## Components

- **Buttons**: primary (teal fill), secondary (paper with border), quiet (ghost). Labels are
  verbs. Focus is a 2px teal ring offset from the edge. Disabled is 50% opacity, never hidden.
- **Tutor turn ("sheet")**: paper card on the desk, `shadow-sheet`, `rounded-box`, 20px padding,
  reading width. A small Guru mark sits in the sheet's top edge, not as a chat avatar.
- **Learner turn ("note")**: right-aligned, primary 10% tint, full-contrast ink. It is what they
  said, so it is never faded.
- **Composer**: one paper sheet pinned to the bottom of the desk: textarea, mode switch and send
  button inside the same frame.
- **Display maths**: centred, scrolls horizontally on its own, with breathing room above and
  below. Inline maths inherits the text colour.
- **Chips**: rounded-full, caption size; used for suggestions and modes.
- **Empty states**: a sentence that says what this place is for, and one primary action.

## Icons and imagery

Lucide, 16px in text and 20px in buttons, stroke 1.75. No emoji as icons and no stock
illustration. The product's own content (a rendered equation, a mastery ring) is the imagery.
