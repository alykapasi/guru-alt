// Direction C, "Workbench": precise and hands-on. You do the working; Guru checks each line.
const katex = require("katex");
const m = (t) => katex.renderToString(t, { throwOnError: false });
const M = (t) =>
  katex.renderToString(t, { displayMode: true, throwOnError: false });
const I = {
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  warn: '<path d="M12 8v5M12 16.5v.5"/><circle cx="12" cy="12" r="9"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4 4"/>',
  back: '<path d="M14 6l-6 6 6 6"/>',
};
const ic = (n, s = 18) =>
  `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${I[n]}</svg>`;
const kbd = (k) => `<kbd>${k}</kbd>`;

const top = (
  crumbs,
) => `<header class="top"><a class="mark" href="#today">Guru</a><p class="crumbs">${crumbs}</p>
<button class="jump">${ic("search", 16)} Jump to a subject, idea or note ${kbd("⌘K")}</button></header>`;

const outline = (
  here,
) => `<nav class="outline" aria-label="Calculus outline"><p class="h">Calculus</p>
${[
  [
    "Limits",
    [
      ["Limits", 0.95],
      ["One-sided limits", 0.9],
      ["Continuity", 0.9, "due"],
    ],
  ],
  [
    "Derivatives",
    [
      ["Derivative", 0.85],
      ["Power rule", 0.8],
      ["Product rule", 0.55, "due"],
      ["Chain rule", 0.42, "here"],
      ["Implicit", 0],
      ["Related rates", 0],
    ],
  ],
  [
    "Integrals",
    [
      ["Antiderivative", 0],
      ["Area", 0],
    ],
  ],
]
  .map(
    ([t, xs]) =>
      `<p class="t">${t}</p><ul>${xs.map(([n, p, k]) => `<li class="${k === "here" && here ? "on" : ""}"><span class="bar"><i style="width:${p * 100}%"></i></span>${n}${k === "due" ? '<span class="dot" title="Review due"></span>' : ""}</li>`).join("")}</ul>`,
  )
  .join("")}
</nav>`;

const queue = [
  [
    "1",
    "Continue",
    "The chain rule",
    "Calculus, lesson, step 3 of 6",
    "6 min",
    "go",
  ],
  [
    "2",
    "Recall",
    "4 fading cards",
    "Calculus 2, Statistics 1, Spanish 1",
    "2 min",
  ],
  [
    "3",
    "Recall",
    "Product rule",
    "Due today, 9 days since last answer",
    "1 min",
  ],
  [
    "4",
    "Start",
    "Implicit differentiation",
    "Unlocks after the chain rule",
    "8 min",
  ],
];
const fading = [
  ["Derivative of sin x", 0.71],
  ["p-value meaning", 0.64],
  ["∫ 2x dx", 0.82],
  ["Conditional: would have gone", 0.58],
  ["Product rule", 0.76],
];
const today = `<section id="today" class="app">${top("Today")}
<main class="todaym">
  <div class="q">
    <h1>Your queue</h1><p class="sub">Ordered by what will help most right now. Press a number to start.</p>
    <ol class="queue">${queue.map(([k, verb, what, meta, t, go]) => `<li class="${go || ""}"><span class="kk">${kbd(k)}</span><span class="verb">${verb}</span><span class="what"><b>${what}</b><small>${meta}</small></span><span class="t">${t}</span></li>`).join("")}</ol>
  </div>
  <aside class="ret"><h2>What you'd recall today</h2><p class="sub">Chance you'd get each right if asked now. Recalling resets it near 100%.</p>
  <ul>${fading.map(([n, p]) => `<li><span>${n}</span><span class="meter"><i style="width:${p * 100}%"></i></span><b>${Math.round(p * 100)}%</b></li>`).join("")}</ul></aside>
</main></section>`;

const work = (lines, cursor) => `<div class="work" aria-label="Your working">
<div class="wh"><b>Your working</b><span>Type a line, Guru checks it. ${kbd("↵")} new line</span></div>
<ol>${lines.map(([src, tex, s, note]) => `<li class="${s}"><code>${src}</code><span class="pv">${m(tex)}</span><span class="st">${s === "ok" ? ic("check", 16) : s === "off" ? ic("warn", 16) : ""}</span>${note ? `<p class="note">${note}</p>` : ""}</li>`).join("")}
${cursor ? `<li class="cur"><code>${cursor}<i class="caret"></i></code><span class="pv"></span><span class="st"></span></li>` : ""}</ol></div>`;

const lesson = `<section id="lesson" class="app">${top("Calculus / Derivatives / The chain rule")}
<div class="three">${outline(true)}
<main class="explain"><p class="kind">Worked example ${kbd("2/6")}</p><h2>Differentiate ${m("f(x)=(3x+1)^2")}</h2>
<p>Split it into an outside and an inside, differentiate each, multiply.</p>
${M("\\frac{df}{dx} = \\frac{df}{du}\\cdot\\frac{du}{dx}")}
<p class="try">Now you: write the steps on the right. Stuck? ${kbd("H")} for a hint.</p></main>
${work(
  [
    ["u = 3x + 1", "u = 3x + 1", "ok"],
    ["f = u^2", "f = u^2", "ok"],
    ["df/du = 2u", "\\frac{df}{du} = 2u", "ok"],
  ],
  "du/dx = 3",
)}
</div><footer class="kb">${kbd("↵")} check line ${kbd("H")} hint ${kbd("⌘↵")} submit ${kbd("?")} ask about this</footer></section>`;

const check = `<section id="check" class="app">${top("Calculus / Derivatives / The chain rule")}
<div class="three">${outline(true)}
<main class="explain"><p class="kind turn">Your turn ${kbd("3/6")}</p><h2>Differentiate ${m("g(x)=(2x^2+1)^3")}</h2>
<p>Show your working. Each line is marked, so a slip costs one step, not the whole answer.</p>
<div class="score"><b>2 of 3 steps right</b><span class="meter"><i style="width:66%"></i></span><small>Chain rule 42% → 51%. Partial credit counts.</small></div></main>
${work(
  [
    ["u = 2x^2 + 1", "u = 2x^2 + 1", "ok"],
    ["dg/du = 3u^2", "\\frac{dg}{du} = 3u^2", "ok"],
    [
      "du/dx = 2x",
      "\\frac{du}{dx} = 2x",
      "off",
      `The inside is ${m("2x^2+1")}, so its derivative is ${m("4x")}: bring the 2 down and keep the ${m("x")}.`,
    ],
  ],
  "du/dx = 4x",
)}
</div><footer class="kb">${kbd("↵")} check line ${kbd("H")} hint ${kbd("⌘↵")} submit ${kbd("?")} ask about this</footer></section>`;

const onboarding = `<section id="onboarding" class="app">${top("New subject")}
<main class="setup">
  <div class="sent"><p class="kind">Your first lesson starts as you fill this in</p>
  <p class="madlib">I want to learn <span class="slot">statistics</span> so that I can <span class="slot">trust the averages in reports at work</span>. I already know <span class="slot">percentages</span>, and I'd rather <span class="slot on">try a problem first</span> than read first.</p>
  <p class="sub">Every blank is editable later in settings. Guru also adjusts as it sees how you answer.</p></div>
  <div class="preview"><p class="kind">First problem, built from your sentence</p>
  <h2>Nine people earn £30k and one earns £1.2m. What's the mean salary, and would you report it?</h2>
  ${work(
    [
      ["(9*30 + 1200)/10", "\\frac{9 \\times 30 + 1200}{10}", "ok"],
      ["= 147", "= 147", "ok"],
    ],
    "median = ",
  )}
  </div>
</main></section>`;

const rows = [
  [
    "Limits",
    [
      ["Limits", 95],
      ["One-sided", 90],
      ["Continuity", 90, "due"],
    ],
  ],
  [
    "Derivatives",
    [
      ["Derivative", 85],
      ["Power rule", 80],
      ["Product rule", 55, "due"],
      ["Chain rule", 42, "here"],
      ["Implicit", 0],
      ["Related rates", 0],
    ],
  ],
  [
    "Integrals",
    [
      ["Antiderivative", 0],
      ["Area", 0],
    ],
  ],
];
const map = `<section id="map" class="app">${top("Calculus / Map")}
<main class="matrix"><div class="mh"><h1>Calculus</h1><p class="sub">11 ideas. Shade is how secure; a dot means a review is due. Arrows show what each idea needs first.</p></div>
<div class="grid">${rows.map(([t, xs]) => `<div class="row"><p class="rt">${t}</p><div class="cells">${xs.map(([n, p, k], i) => `<div class="cell ${k || ""} ${p ? "" : "zero"}" style="--p:${p / 100}"><b>${n}</b><span>${p ? p + "%" : "not started"}</span>${k === "due" ? '<i class="dot"></i>' : ""}${i < xs.length - 1 ? '<em aria-hidden="true">›</em>' : ""}</div>`).join("")}</div></div>`).join("")}</div>
<div class="sel"><div><b>Product rule</b>, 55%. Needs: Derivative (85%). Needed by: Chain rule. Last answered 9 days ago.</div><button class="btn">Recall now ${kbd("R")}</button></div>
</main></section>`;

const css = `
:root{color-scheme:light dark;--bg:light-dark(#fbfbfa,#131315);--panel:light-dark(#f1f1ee,#1b1b1e);--ink:light-dark(#17171b,#ececef);
--soft:light-dark(#55565e,#a3a4ad);--line:light-dark(#e0e0db,#2c2c31);--acc:light-dark(#c8285f,#ff6b9d);--acc-ink:light-dark(#ffffff,#1a0a10);
--ok:light-dark(#1e7a4c,#5fd394);--off:light-dark(#a1460b,#ffb066);--off-bg:light-dark(#fdf1e7,#2b1f14);--sans:"Schibsted Grotesk Variable",system-ui,sans-serif;--mono:"JetBrains Mono Variable",ui-monospace,monospace}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}html,body{margin:0;height:100%}
body{background:var(--bg);color:var(--ink);font:16px/1.55 var(--sans)}
h1,h2{margin:0;letter-spacing:-0.02em}h1{font-size:34px;font-weight:700;line-height:1.1}h2{font-size:22px;font-weight:650;line-height:1.25}
p{margin:0}a{color:inherit;text-decoration:none}button{font:inherit;color:inherit}
section{display:none;height:100vh;flex-direction:column}section:target{display:flex}body:not(:has(section:target)) #today{display:flex}
kbd{font:500 12px var(--mono);padding:1px 6px;border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;background:var(--bg);color:var(--soft);white-space:nowrap}
.sub{color:var(--soft);font-size:15px;margin:4px 0 16px}
.btn{display:inline-flex;align-items:center;gap:10px;height:40px;padding:0 14px;border-radius:8px;border:0;background:var(--acc);color:var(--acc-ink);font-weight:650;cursor:pointer}
.btn kbd{background:transparent;color:inherit;border-color:currentColor;opacity:.8}
button:focus-visible,a:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.top{display:flex;align-items:center;gap:20px;height:52px;padding:0 20px;border-bottom:1px solid var(--line)}
.mark{font-weight:800;letter-spacing:-0.03em;font-size:18px}.crumbs{color:var(--soft);font-size:14px;flex:1}
.jump{display:flex;align-items:center;gap:10px;height:34px;padding:0 10px;min-width:380px;border:1px solid var(--line);border-radius:8px;background:var(--panel);color:var(--soft);font-size:14px}
.jump kbd{margin-left:auto}
.todaym{flex:1;display:grid;grid-template-columns:minmax(0,1.4fr) minmax(0,1fr);gap:40px;padding:36px 40px;overflow:auto;align-items:start;max-width:1320px}
.queue{list-style:none;margin:0;padding:0;border:1px solid var(--line);border-radius:12px;overflow:hidden}
.queue li{display:grid;grid-template-columns:40px 84px minmax(0,1fr) auto;gap:14px;align-items:center;padding:16px 18px;border-top:1px solid var(--line)}
.queue li:first-child{border-top:0}.queue li.go{background:var(--panel);box-shadow:inset 3px 0 0 var(--acc)}
.queue .verb{font-weight:650;color:var(--acc);font-size:14px}.queue .what b{display:block;font-size:17px;font-weight:650}.queue small{color:var(--soft);font-size:14px}
.queue .t{font:500 13px var(--mono);color:var(--soft)}
.ret{border:1px solid var(--line);border-radius:12px;padding:22px}.ret h2{font-size:18px}
.ret ul{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:12px}
.ret li{display:grid;grid-template-columns:minmax(0,1fr) 120px 40px;gap:12px;align-items:center;font-size:15px}.ret b{font:600 13px var(--mono);text-align:right}
.meter{height:8px;border-radius:4px;background:var(--line);overflow:hidden;display:block}.meter i{display:block;height:100%;background:var(--ink)}
.three{flex:1;display:grid;grid-template-columns:240px minmax(0,1fr) minmax(0,1.05fr);min-height:0}
.outline{border-right:1px solid var(--line);padding:18px 14px;overflow:auto;font-size:14px}
.outline .h{font-weight:700;margin-bottom:10px}.outline .t{color:var(--soft);font-size:13px;font-weight:600;margin:14px 0 6px}
.outline ul{list-style:none;margin:0;padding:0}.outline li{display:flex;align-items:center;gap:10px;padding:6px 8px;border-radius:6px}
.outline li.on{background:var(--panel);font-weight:650;box-shadow:inset 2px 0 0 var(--acc)}
.outline .bar{width:28px;height:6px;border-radius:3px;background:var(--line);overflow:hidden;flex:none}.outline .bar i{display:block;height:100%;background:var(--ink)}
.dot{width:7px;height:7px;border-radius:50%;background:var(--acc);margin-left:auto;flex:none}
.explain{padding:32px 36px;overflow:auto;display:flex;flex-direction:column;gap:14px;max-width:640px}
.kind{display:flex;align-items:center;gap:10px;font-size:14px;font-weight:650;color:var(--soft)}.kind.turn{color:var(--acc)}
.explain h2{font-size:26px}.explain h2 .katex{font-size:1em}
.try{padding:12px 14px;border-radius:8px;background:var(--panel);font-size:15px}
.score{display:grid;gap:8px;padding:16px;border:1px solid var(--line);border-radius:10px}.score small{color:var(--soft)}.score .meter i{background:var(--acc)}
.work{background:var(--panel);border-left:1px solid var(--line);display:flex;flex-direction:column;min-height:0}
.wh{display:flex;justify-content:space-between;gap:12px;align-items:center;padding:14px 20px;border-bottom:1px solid var(--line);font-size:14px}.wh span{color:var(--soft);display:flex;gap:6px;align-items:center}
.work ol{list-style:none;margin:0;padding:10px 0;counter-reset:l;overflow:auto}
.work li{counter-increment:l;display:grid;grid-template-columns:28px minmax(0,1fr) minmax(0,1fr) 24px;gap:12px;align-items:center;padding:8px 20px 8px 12px;position:relative}
.work li::before{content:counter(l);font:500 12px var(--mono);color:var(--soft);text-align:right}
.work code{font:500 15px var(--mono)}.work .pv{font-size:17px}.work .st{color:var(--ok)}
.work li.off{background:var(--off-bg)}.work li.off .st{color:var(--off)}
.work .note{grid-column:2/-1;font-size:14px;color:var(--off);padding-top:2px}
.work li.cur code{display:flex;align-items:center}.caret{display:inline-block;width:2px;height:18px;background:var(--acc);margin-left:2px}
.kb{display:flex;gap:18px;align-items:center;justify-content:center;height:40px;border-top:1px solid var(--line);font-size:13px;color:var(--soft)}
.kb kbd{margin-right:4px}
.setup{flex:1;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:0;min-height:0}
.sent{padding:56px 48px;display:flex;flex-direction:column;gap:20px;border-right:1px solid var(--line)}
.madlib{font-size:32px;line-height:1.5;font-weight:500;letter-spacing:-0.01em}
.slot{border-bottom:2px solid var(--acc);padding:0 2px;font-weight:650}.slot.on{background:var(--panel);outline:2px solid var(--acc);outline-offset:2px;border-radius:3px}
.preview{padding:56px 0 0;display:flex;flex-direction:column;gap:14px;background:var(--panel)}.preview>.kind,.preview>h2{padding:0 40px}
.preview .work{border-left:0;border-top:1px solid var(--line);margin-top:12px;flex:1}
.matrix{flex:1;padding:32px 40px;display:flex;flex-direction:column;gap:20px;overflow:auto}
.grid{display:flex;flex-direction:column;gap:14px}.row{display:grid;grid-template-columns:120px minmax(0,1fr);gap:16px;align-items:stretch}
.rt{font-weight:650;color:var(--soft);font-size:14px;padding-top:12px}
.cells{display:flex;gap:18px;flex-wrap:wrap}
.cell{position:relative;width:150px;min-height:74px;padding:10px 12px;border-radius:8px;border:1px solid var(--line);
background:color-mix(in oklab,var(--acc) calc(var(--p)*38%),var(--bg));display:flex;flex-direction:column;justify-content:space-between}
.cell b{font-size:14px;font-weight:650}.cell span{font:500 12px var(--mono)}
.cell.zero{background:var(--bg);border-style:dashed;color:var(--soft)}
.cell.here{outline:2px solid var(--ink);outline-offset:2px}
.cell .dot{position:absolute;top:8px;right:8px;background:var(--ink);box-shadow:0 0 0 2px var(--bg)}
.cell em{position:absolute;right:-15px;top:50%;translate:0 -50%;font-style:normal;color:var(--soft)}
.sel{display:flex;justify-content:space-between;align-items:center;gap:20px;padding:14px 16px;border:1px solid var(--line);border-radius:10px;font-size:15px}
@media (max-width:700px){.top{padding:0 12px}.crumbs,.jump{display:none}.three{grid-template-columns:1fr;grid-template-rows:auto 1fr}.outline{display:none}
.explain{padding:18px;gap:10px}.explain h2{font-size:21px}.explain>.katex-display,.explain p:not(.kind){display:none}.explain .score{display:grid}.score small{display:block}
.work{border-left:0;border-top:1px solid var(--line)}.wh span{display:none}.work li{grid-template-columns:20px minmax(0,1fr) auto 20px;padding:8px 12px 8px 4px}.kb{display:none}}
`;
module.exports = {
  name: "bench",
  fonts: ["schibsted-grotesk/index.css", "jetbrains-mono/index.css"],
  html: today + lesson + check + onboarding + map,
  css,
};
