// Builds proto.html: Guru design-direction prototype. Screens are chosen by #hash, theme by ?theme=.
const fs = require("fs");
const katex = require("katex");
const m = (t) => katex.renderToString(t, { throwOnError: false });
const M = (t) =>
  katex.renderToString(t, { displayMode: true, throwOnError: false });

const icon = {
  today: '<path d="M4 7h16M4 12h10M4 17h7"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  gear: '<circle cx="12" cy="12" r="3"/><path d="M12 3v3M12 18v3M3 12h3M18 12h3M5.6 5.6l2.1 2.1M16.3 16.3l2.1 2.1M5.6 18.4l2.1-2.1M16.3 7.7l2.1-2.1"/>',
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  ask: '<path d="M5 18l-1 3 3.5-1.5A8.5 8.5 0 1 0 5 18z"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
};
const svg = (n, s = 20) =>
  `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${icon[n]}</svg>`;

// A mastery ring: the same glyph names a subject in the rail and a concept on the map.
const ring = (p, label, size = 40) => {
  const r = size / 2 - 3,
    c = 2 * Math.PI * r;
  return `<span class="ring" style="--s:${size}px"><svg width="${size}" height="${size}" aria-hidden="true">
  <circle cx="${size / 2}" cy="${size / 2}" r="${r}" class="track"/>
  <circle cx="${size / 2}" cy="${size / 2}" r="${r}" class="fill" stroke-dasharray="${c * p} ${c}" transform="rotate(-90 ${size / 2} ${size / 2})"/></svg><b>${label}</b></span>`;
};

const rail = (active) => `
<nav class="rail" aria-label="Main">
  <a class="mark" href="#today" aria-label="Guru">g</a>
  <a class="${active === "today" ? "on" : ""}" href="#today" title="Today">${svg("today")}<span>Today</span></a>
  <div class="subjects">
    <a class="${active === "calc" ? "on" : ""}" href="#map" title="Calculus">${ring(0.62, "C", 36)}<span>Calculus</span></a>
    <a href="#map" title="Statistics for work">${ring(0.18, "S", 36)}<span>Statistics</span></a>
    <a href="#map" title="Spanish">${ring(0.4, "E", 36)}<span>Spanish</span></a>
    <a class="add" href="#onboarding" title="Learn something new">${svg("plus")}<span>New</span></a>
  </div>
  <a class="foot" href="#today" title="Account and settings"><span class="me">A</span></a>
</nav>`;

// The highlighter: the one bold device. It marks whatever is the learner's to do.
const hl = (text) => `<span class="hl">${text}</span>`;

const cards = [
  [`Derivative of ${m("\\sin x")}`, "Calculus"],
  ["What does a p-value measure?", "Statistics"],
  [`${m("\\int 2x\\,dx")}`, "Calculus"],
  ["“I would have gone” in Spanish", "Spanish"],
];

const today = `
<section id="today" class="app">${rail("today")}
<main class="today">
  <p class="date">Thursday 11 December</p>
  <div class="next">
    <p class="kicker">Next up in Calculus</p>
    <h1>${hl("The chain rule")}</h1>
    <p class="why">You can differentiate ${m("x^n")} and ${m("\\sin x")}. This lesson joins them: how to differentiate a function inside another function.</p>
    <div class="row"><a class="btn primary" href="#lesson">Continue lesson</a><span class="meta">${svg("clock", 16)} About 6 minutes, 3 of 6 steps done</span></div>
  </div>
  <div class="split">
    <div>
      <h2>Due for review</h2>
      <p class="sub">Four things you learned are starting to fade. A quick recall keeps them.</p>
      <div class="deck">${cards.map(([q, s], i) => `<div class="card" style="--i:${i}"><p class="q">${q}</p><p class="s">${s}</p></div>`).join("")}</div>
      <a class="btn" href="#lesson">Review 4 cards</a>
    </div>
    <div>
      <h2>Calculus so far</h2>
      <p class="sub">Each circle is one idea. Fuller means more secure.</p>
      <div class="mini">${[
        ["Limits", 0.95],
        ["Continuity", 0.9],
        ["Derivative", 0.85],
        ["Power rule", 0.8],
        ["Product rule", 0.55],
        ["Chain rule", 0.15, "now"],
        ["Implicit", 0],
        ["Related rates", 0],
        ["Integrals", 0],
      ]
        .map(
          ([n, p, k]) =>
            `<span class="node ${k || ""}">${ring(p, "", 30)}<i>${n}</i></span>`,
        )
        .join("")}</div>
      <a class="link" href="#map">Open the map</a>
    </div>
  </div>
</main></section>`;

const spine = (
  at,
  total = 6,
  labels = ["Idea", "Example", "Your turn", "Idea", "Diagram", "Recap"],
) =>
  `<ol class="spine" aria-label="Lesson progress">${labels
    .slice(0, total)
    .map(
      (l, i) =>
        `<li class="${i < at ? "done" : i === at ? "here" : ""}"><span></span>${l}</li>`,
    )
    .join("")}</ol>`;

const lessonTop = (title, at) => `
<header class="ltop">
  <a class="icon" href="#today" aria-label="Close lesson">${svg("x")}</a>
  <div class="lt"><p>Calculus</p><h1>${title}</h1></div>
  ${spine(at)}
  <a class="btn quiet" href="#lesson">${svg("ask", 18)} Ask about this</a>
</header>`;

const lesson = `
<section id="lesson" class="focus">${lessonTop("The chain rule", 1)}
<main class="stage">
  <aside class="trail" aria-label="Earlier in this lesson">
    <p class="done">${svg("check", 16)} A function inside a function</p>
    <p class="here">Worked example</p>
  </aside>
  <article class="block example">
    <p class="kind">Worked example</p>
    <h2>Differentiate ${m("f(x) = (3x + 1)^2")}</h2>
    <ol class="steps">
      <li><p>Name the inside and the outside.</p>${M("u = 3x + 1, \\qquad f = u^2")}</li>
      <li><p>Differentiate each on its own.</p>${M("\\frac{df}{du} = 2u, \\qquad \\frac{du}{dx} = 3")}</li>
      <li class="hidden-step"><p>Multiply them, then put ${m("u")} back.</p><button class="reveal">Show this step</button></li>
    </ol>
  </article>
  <aside class="margin">
    <p class="note">Why this works: a small change in ${m("x")} is stretched by ${m("3")} on the way in, then by ${m("2u")} on the way out.</p>
  </aside>
</main>
<footer class="lfoot"><span class="meta">Step 2 of 6</span><a class="btn primary" href="#check">Continue</a></footer>
</section>`;

const opts = [
  [m("3(2x^2+1)^2"), ""],
  [m("12x(2x^2+1)^2"), "right"],
  [m("6x(2x^2+1)^2"), ""],
  [m("3(4x)^2"), ""],
];
const check = `
<section id="check" class="focus">${lessonTop("The chain rule", 2)}
<main class="stage">
  <aside class="trail" aria-label="Earlier in this lesson">
    <p class="done">${svg("check", 16)} A function inside a function</p>
    <p class="done">${svg("check", 16)} Worked example</p>
    <p class="here">Your turn</p>
  </aside>
  <article class="block turn">
    <p class="kind">${hl("Your turn")}</p>
    <h2>Differentiate ${m("g(x) = (2x^2 + 1)^3")}</h2>
    <div class="opts" role="radiogroup">${opts
      .map(
        ([t, k], i) =>
          `<button class="opt ${k}" role="radio" aria-checked="${k ? "true" : "false"}"><span class="key">${"ABCD"[i]}</span>${t}${k ? `<span class="tick">${svg("check", 18)}</span>` : ""}</button>`,
      )
      .join("")}</div>
    <div class="feedback">
      <p><b>That's it.</b> Outside: ${m("3u^2")}. Inside: ${m("4x")}. Multiply: ${m("3(2x^2+1)^2 \\cdot 4x = 12x(2x^2+1)^2")}.</p>
      <p class="moved">${ring(0.42, "", 22)} Chain rule is now 42% secure. One more answer tomorrow will lock it in.</p>
    </div>
  </article>
  <aside class="margin"></aside>
</main>
<footer class="lfoot"><span class="meta">Step 3 of 6</span><a class="btn primary" href="#map">Continue</a></footer>
</section>`;

const onboarding = `
<section id="onboarding" class="focus">
<header class="ltop">
  <a class="icon" href="#today" aria-label="Close">${svg("x")}</a>
  <div class="lt"><p>Your first lesson</p><h1>Statistics for work</h1></div>
  ${spine(2, 4, ["Hello", "Warm-up", "Your call", "Your plan"])}
  <span></span>
</header>
<main class="stage onb">
  <div class="col">
    <p class="said">“I keep seeing averages in reports at work and I'm never sure what to trust.”</p>
    <article class="block">
      <p class="kind">Idea</p>
      <h2>An average can hide what most people see</h2>
      <p>Nine people earn £30k and one earns £1.2m. The mean salary is £147k. Nobody in that room earns anything like it.</p>
      ${M("\\bar{x} = \\frac{9 \\times 30 + 1200}{10} = 147")}
    </article>
    <article class="block turn">
      <p class="kind">${hl("Your call")}</p>
      <h2>How would you like to go on?</h2>
      <div class="choices">
        <button class="choice on">Let me try one myself</button>
        <button class="choice">Show me another example first</button>
        <button class="choice">Go deeper: why the median resists this</button>
      </div>
    </article>
  </div>
  <aside class="noticing" aria-label="What Guru is noticing">
    <h2>What I'm noticing</h2>
    <p class="sub">These shape your lessons. Change any of them.</p>
    <ul>
      <li><b>You learn this for work.</b> Examples will come from reports and real data, not dice.<button class="edit">Change</button></li>
      <li><b>You like to try first.</b> Fewer worked examples before you have a go.<button class="edit">Change</button></li>
      <li><b>Percentages are solid.</b> You got both warm-up questions right, so we skip them.<button class="edit">Change</button></li>
      <li class="pending">Still working out how much depth you want.</li>
    </ul>
  </aside>
</main>
</section>`;

// Map: three topic regions; a node's fill is how secure it is, a dashed ring means review due.
const nodes = [
  ["Limits", 120, 150, 0.95],
  ["One-sided limits", 230, 95, 0.9],
  ["Continuity", 250, 215, 0.9, "due"],
  ["Derivative", 420, 150, 0.85],
  ["Power rule", 540, 90, 0.8],
  ["Product rule", 560, 210, 0.55, "due"],
  ["Chain rule", 690, 150, 0.42, "now"],
  ["Implicit", 810, 95, 0],
  ["Related rates", 830, 215, 0],
  ["Antiderivative", 990, 110, 0],
  ["Area", 1010, 225, 0],
];
const edges = [
  [0, 1],
  [0, 2],
  [0, 3],
  [3, 4],
  [3, 5],
  [4, 6],
  [5, 6],
  [6, 7],
  [6, 8],
  [9, 10],
];
const map = `
<section id="map" class="app">${rail("calc")}
<main class="mapview">
  <header class="mhead"><div><p class="kicker">Calculus</p><h1>Your map</h1></div>
  <p class="sub">11 ideas. 6 secure, 2 due for a quick review, 1 you're learning now.</p></header>
  <div class="mapwrap">
  <svg class="graph" viewBox="40 20 1040 290" role="img" aria-label="Concept map of Calculus">
    <g class="regions"><text x="90" y="45">Limits</text><text x="470" y="45">Derivatives</text><text x="955" y="45">Integrals</text></g>
    <path d="M436 134 C 580 0, 850 0, 972 96"/>
    ${edges.map(([a, b]) => `<line x1="${nodes[a][1]}" y1="${nodes[a][2]}" x2="${nodes[b][1]}" y2="${nodes[b][2]}"/>`).join("")}
    ${nodes
      .map(([n, x, y, p, k]) => {
        const r = 22,
          c = 2 * Math.PI * r;
        return `<g class="n ${k || ""} ${p ? "" : "new"}" transform="translate(${x} ${y})">
      ${k === "now" ? `<rect class="hlr" x="-58" y="31" width="116" height="20" rx="3"/>` : ""}
      <circle r="${r}" class="track"/>${p ? `<circle r="${r}" class="fill" stroke-dasharray="${c * p} ${c}" transform="rotate(-90)"/>` : ""}
      ${k === "due" ? `<circle r="${r + 7}" class="due"/>` : ""}
      <text y="46">${n}</text></g>`;
      })
      .join("")}
  </svg>
  </div>
  <div class="detail">
    <div><p class="kicker">Product rule</p><h2>Due for a quick review</h2>
    <p>Last answered 9 days ago. You got the last two right without hints; one recall now keeps it for about three weeks.</p></div>
    <a class="btn primary" href="#check">Review it now</a>
  </div>
</main></section>`;

const css = fs.readFileSync(__dirname + "/proto.css", "utf8");
fs.writeFileSync(
  __dirname + "/proto.html",
  `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Guru direction prototype</title>
<link rel="stylesheet" href="node_modules/katex/dist/katex.min.css">
<link rel="stylesheet" href="node_modules/@fontsource-variable/recursive/full.css">
<link rel="stylesheet" href="node_modules/@fontsource-variable/atkinson-hyperlegible-next/index.css">
<style>${css}</style>
<script>{const t=new URLSearchParams(location.search).get("theme");if(t)document.documentElement.dataset.theme=t}</script>
</head><body>${today}${lesson}${check}${onboarding}${map}</body></html>`,
);
console.log("built");
