# Guru — Design system

The one place visual decisions are made. Every value here lives as a token in
`frontend/src/theme/theme.css`; components use the token names, never raw values. The
prototype this was chosen from is in `docs/design-direction/` (the "study desk", with the
"trail" direction's title face).

**Direction: a study desk.** White paper on a cool blue-grey desk, dark blue ink, one blue for
doing things, and a yellow highlighter for the one thing that is the learner's to do next. The
app is not a chat window with tabs: a slim rail holds the learner's own subjects (each a mastery
ring), Today says what is next, and a lesson opens as a focus mode, one short block at a time.
Titles are set in a rounded, heavy face so the product feels warm and confident rather than
academic; reading text is set for legibility.

*Not drawn from reference sites:* the UXKIN library was unreachable when this was written, so
the direction rests on three prototyped directions the product owner chose between.

## Colour

60-30-10: paper and desk carry the page, blue marks every action, the highlighter is rare.

| Token | Light | Dark | Role |
|---|---|---|---|
| `base-100` | `#ffffff` | `#161a31` | **Paper**: lesson blocks, cards, inputs, the composer |
| `base-200` | `#eef0f9` | `#0f1328` | **Desk**: the rail, the page behind paper, quiet panels |
| `base-300` | `#e1e4f0` | `#2a2f4e` | Lines: borders, dividers, ring tracks |
| `base-content` | `#1b1f3b` | `#e9ebf7` | **Ink**. Faded text never below `/70` (S53) |
| `secondary` | `#545a7c` | `#a8aecd` | Soft ink, when a fixed soft colour reads better than an alpha |
| `primary` | `#2f45d8` | `#8f9dff` | Blue: buttons, links, focus rings, mastery rings, the current item |
| `accent` | `#ffe14d` | `#ffe14d` | **Highlighter**: what is yours to do. Only behind dark ink (`accent-content`), never as text |
| `success` | `#137a4c` | `#55d095` | A correct answer, a mastered idea |
| `warning` / `error` / `info` | darkened for text contrast | lightened | Alerts and grading outcomes only |

The highlighter is the one bold device. Use it at most once per screen: the next lesson's title
on Today, the step being worked on, the label of the idea selected on the map. The `hl`
utility draws a skewed marker swipe across the lower two thirds of the line in light, and fills
the line in dark.

## Typography

Two families. Body text is 17px, because maths and long reading both want it.

- **Titles: Gabarito (variable, 750–850)**, a rounded geometric sans with heavy weights. Page
  titles, lesson titles, block labels, numbers in rings. Nothing below 15px is set in it.
- **Text: Atkinson Hyperlegible Next (variable)** for everything else. It was designed for
  legibility (distinct `Il1`, `O0`, open shapes), which matters when a learner is reading `x_1`
  beside `l`.

| Utility | Size / line | Weight | Use |
|---|---|---|---|
| `text-display` | 64 / 68, -0.02em | 850 | Today's next-up title, landing hero |
| `text-h1` | 36 / 44, -0.01em | 800 | Page title |
| `text-h2` | 24 / 32 | 750 | Section, lesson title |
| `text-h3` | 18 / 26 | 600 (text face) | Card title |
| `text-body` | 17 / 28 | 400 | All reading text |
| `text-caption` | 14 / 20 | 500 | Labels, metadata |
| `text-eyebrow` | 15 / 20, title face | 750 | Block labels ("Worked example", "Your turn"), sentence case |

No spaced all-caps labels anywhere. Reading measure: `max-w-reading` (68ch).

## Layout

- **Rail** (wide screens, ≥ 1024px, `WIDE_QUERY`): 84px, desk colour, on the left of every
  signed-in page. From the top: the Guru mark, Today, the learner's subjects as mastery rings
  (initials inside), a dashed **New** ring, then Chat, Library (uploads), Notes, Progress, and
  the account at the foot. The current item sits on a paper tile.
- **Narrow screens**: a top bar with the mark, the page's name and a menu button that opens the
  same rail contents as a modal sheet (`SidePanel`).
- **Pages** sit on the desk or on paper as the content asks: Today and lesson screens are
  paper; lists and settings are paper cards on the desk.
- **Lesson focus mode**: no rail. A top bar with close, the lesson title, the step spine
  (one segment per block, current one marked) and "Ask about this". The block sits in a
  680px column; a margin note (highlighter left rule) sits beside it on wide screens. A footer
  carries "Step x of n" and the one forward action.

## Spacing

4px base, Tailwind's scale. Inside a card 16–24px; between blocks 32px; between page sections
48px. Reading column `max-w-reading`; the rail and focus-mode bars use the full width.

## Shape and depth

- Radius: `field` 12px (inputs, buttons), `box` 18px (cards, blocks, sheets), `selector` 8px
  (checkboxes, toggles). Chips and rings are fully round.
- Depth: borders first. One shadow, `shadow-sheet`, for paper lifted off the desk (the current
  rail item, the composer, a review card). No glass, no gradients except the highlighter.

## Motion

- 150ms ease-out for hover and press; `--duration-enter` 220ms `cubic-bezier(0.2, 0.8, 0.2, 1)`
  for a block or reply arriving (opacity + 6px rise).
- A ring may animate its fill when mastery moves (≤ 600ms). Nothing loops except the
  streaming caret.
- `prefers-reduced-motion`: every enter becomes instant.

## Components

- **Buttons**: primary (blue fill), secondary (paper with a line border), quiet (ghost). Labels
  are verbs; no arrows on buttons. Focus is a 2px blue ring offset from the edge.
- **Mastery ring** (`MasteryRing`): a circle track in `base-300` with a blue arc for the
  conservative mastery estimate, initials or a number inside in the title face. Unstarted is a
  dashed track; due for review adds a dashed halo.
- **Tutor turn**: paper card, `shadow-sheet`, `rounded-box`, a small blue Guru seal on its top
  edge, reading width. **Learner turn**: right-aligned, primary 10% tint, full-contrast ink.
- **Lesson blocks**: one paper sheet per block, revealed one at a time with Continue; the
  progress strip names the blocks. *Idea* = paper with a blue eyebrow; *worked example* =
  numbered steps on a vertical line, the last one hidden behind "Show this step"; *your turn* =
  a 4px highlighter rule and the highlighted label (the only highlighter on screen; the side
  card keeps the rule only). The question card stays held until the learner reaches *your
  turn*. Later: multiple-choice options in a 2×2 grid with letter keys, *diagram*, *recap*
  (blue tint).
- **First lesson** (onboarding): `/app/welcome` asks "What do you want to learn?" with a few
  suggestion chips, agrees the goal with the gate, then opens a lesson on it (`?first=1`). After
  the idea, the footer offers "Let me try first" or "Show me an example" and an optional "How
  was that pitched?". A margin note, "What I'm noticing", fills in as the learner chooses (on
  wide screens; on a phone it appears only at the end). Once the answer is marked it becomes
  "Here's what I noticed": each note with the setting it suggests, editable, saved only on
  "Keep this setting". Wanting to try first is a guess Guru keeps loosely, not a setting. No
  questions about learning styles.
- **Where an idea stands** (`StandingBadge`): *Not checked yet* (dashed outline), *Guess: may
  need work* and *Guess: may know it* (dotted), *Needs work* (warning), *Getting there* (blue tint),
  *Mastered* (green). Each has its own words, icon and outline, so the six are told apart without
  colour. The web, the plan and the result card all use it. Always beside it: one line saying why.
- **The web** (`UnderstandingWeb`, on Progress): a subject as its ideas and what each builds on,
  foundations on the left, unlinked ideas in rows underneath. A line joins two ideas; the bar in
  each is the range of its likely score. Choosing a goal lights up everything it rests on, and what
  is needed from other subjects. On a phone, or on "Show as a list", the same ideas are a list.
- **Why it stands there** (`WhyPanel`): beside the web, a sheet on a phone. The state and reason,
  the learner's own answers with the recorded cause, what it builds on, and two actions, *Review*
  and *Test out*.
- **A note has two views**: *Focus* shortens what is mastered and shows what is slipping;
  *Everything* leaves nothing out. Editing always opens *Everything*.
- **Result card** (`CheckResultCard`): the idea, its standing, what it was before, and the reason.
  Scores and percentages wait under "Show the numbers".
- **One main action per screen**: one primary button; everything else is quiet. When a round ends,
  `RoundEnd` replaces the composer, so there is never a dead box.
- **Ways in** (`Doors`): four quiet paper cards, on Today under the next lesson and in an empty chat.
  The message box always works without them.
- **Explained once** (`FirstTimeNote`): a one- or two-line note beside a thing the first time it
  appears in this browser. No tour.
- **Long replies**: past 150 words of plain prose a tutor turn shows its first part and "Keep going".
- **Composer**: one paper sheet pinned to the bottom: textarea, mode chips and send button in the
  same frame.
- **Display maths**: centred, scrolls horizontally on its own, room above and below.
- **Empty states**: a sentence that says what this place is for, and one primary action.

## Icons and imagery

Lucide, 16px in text and 20px in buttons, stroke 1.75. No emoji as icons and no stock
illustration. The product's own content (a rendered equation, a mastery ring, the concept map)
is the imagery.
