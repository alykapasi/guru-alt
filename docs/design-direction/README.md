# Design direction prototype (December 2026)

Static prototype of the proposed "study desk" direction: Today, a lesson (worked example and an
answered check), the first-lesson onboarding, and a subject map, in light and dark. Not wired to
the app; sample content throughout. Shown for review before any rebuild.

To render it: in a scratch folder, `npm install katex@0.16.47 @fontsource-variable/recursive
@fontsource-variable/atkinson-hyperlegible-next`, copy these files in, run `node build.cjs`, open
`proto.html#today` (or `#lesson`, `#check`, `#onboarding`, `#map`; add `?theme=dark`), or run
`node shoot.cjs 2` for screenshots (needs Playwright, e.g. from `frontend/node_modules`).

## Two more directions

- `trail.cjs`: "Trail", playful and colour-blocked; a subject is a path of stops (Gabarito; pine and tangerine).
- `bench.cjs`: "Workbench", precise and hands-on; explanation beside your own working, marked line by line
  (Schibsted Grotesk and JetBrains Mono; graphite and raspberry).

Run `node make.cjs 2` (also install `@fontsource-variable/gabarito`, `schibsted-grotesk` and
`jetbrains-mono`) to write `trail.html` and `bench.html` and their screenshots.
