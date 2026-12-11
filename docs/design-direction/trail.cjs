// Direction B, "Trail": playful and colour-blocked. A subject is a path of stops you walk.
const fs = require("fs");
const katex = require("katex");
const m = (t) => katex.renderToString(t, { throwOnError: false });
const M = (t) =>
  katex.renderToString(t, { displayMode: true, throwOnError: false });
const I = {
  x: '<path d="M6 6l12 12M18 6L6 18"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  flag: '<path d="M6 21V4M6 4h11l-2 4 2 4H6"/>',
  ask: '<path d="M5 18l-1 3 3.5-1.5A8.5 8.5 0 1 0 5 18z"/>',
  bolt: '<path d="M13 3L5 14h6l-1 7 8-11h-6z"/>',
};
const ic = (n, s = 20) =>
  `<svg width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${I[n]}</svg>`;

const top = (on) => `<header class="bar"><a class="logo" href="#today">guru</a>
<nav aria-label="Subjects">${["Calculus", "Statistics", "Spanish"].map((s) => `<a class="${s === on ? "on" : ""}" href="#map">${s}</a>`).join("")}<a class="add" href="#onboarding">+ New</a></nav>
<a class="due" href="#check">${ic("bolt", 18)} 4 to recall</a></header>`;

// A short stretch of trail: stops along a wavy line.
const stretch = (stops, here) => {
  const w = 520,
    step = w / (stops.length - 1);
  const pts = stops.map((_, i) => [
    52 + i * step * 0.84,
    72 + (i % 2 ? -26 : 22),
  ]);
  const d = pts
    .map((p, i) =>
      i
        ? `S ${p[0] - step * 0.45} ${p[1]} ${p[0]} ${p[1]}`
        : `M ${p[0]} ${p[1]}`,
    )
    .join(" ");
  return `<svg class="stretch" viewBox="0 0 540 150" role="img" aria-label="Your trail">
  <path d="${d}" class="road"/>${pts
    .map(
      (
        [x, y],
        i,
      ) => `<g transform="translate(${x} ${y})" class="stop ${i < here ? "done" : i === here ? "here" : ""}">
  <circle r="${i === here ? 17 : 12}"/>${i < here ? `<path d="M-5 0l3.5 3.5L5-4" class="tk"/>` : ""}<text y="${i % 2 ? -26 : 34}">${stops[i]}</text></g>`,
    )
    .join("")}</svg>`;
};

const today = `<section id="today">${top("Calculus")}
<main class="today">
  <div class="hero">
    <div>
      <p class="pre">Next stop on your Calculus trail</p>
      <h1>The chain rule</h1>
      <p class="why">Functions inside functions. You've got ${m("x^n")} and ${m("\\sin x")} down; this joins them.</p>
      <a class="btn go" href="#lesson">Start, 6 min</a>
    </div>
    ${stretch(["Power rule", "Product rule", "Chain rule", "Implicit", "Rates"], 2)}
  </div>
  <h2>Quick recall</h2>
  <p class="sub">Four things are slipping. Thirty seconds each.</p>
  <div class="tiles">${[
    [`Derivative of ${m("\\sin x")}`, "Calculus"],
    ["What a p-value measures", "Statistics"],
    [m("\\int 2x\\,dx"), "Calculus"],
    ["“I would have gone”", "Spanish"],
  ]
    .map(
      ([q, s]) =>
        `<a class="tile" href="#check"><b>${q}</b><span>${s}</span></a>`,
    )
    .join("")}</div>
</main></section>`;

const dots = (at, n = 6) =>
  `<ol class="dots" aria-label="Step ${at + 1} of ${n}">${Array.from({ length: n }, (_, i) => `<li class="${i < at ? "done" : i === at ? "here" : ""}"></li>`).join("")}</ol>`;
const ltop = (at) =>
  `<header class="lbar"><a class="x" href="#today" aria-label="Leave lesson">${ic("x", 22)}</a>${dots(at)}<a class="ask" href="#lesson">${ic("ask", 18)} Ask</a></header>`;

const lesson = `<section id="lesson" class="ls">${ltop(1)}
<main class="lmain"><article class="card">
  <p class="tag">Worked example</p>
  <h2>Differentiate ${m("f(x) = (3x + 1)^2")}</h2>
  <div class="chips">
    <div class="chip"><span class="n">1</span><div><p>Inside and outside</p>${M("u = 3x+1,\\quad f = u^2")}</div></div>
    <div class="chip"><span class="n">2</span><div><p>Each on its own</p>${M("f'(u) = 2u,\\quad u'(x) = 3")}</div></div>
    <button class="chip locked"><span class="n">3</span><div><p>Multiply and put ${m("u")} back</p><span class="peek">Guess first, then tap to check</span></div></button>
  </div>
</article></main>
<footer class="lfoot"><a class="btn go wide" href="#check">Continue</a></footer></section>`;

const opts = [
  m("3(2x^2+1)^2"),
  m("12x(2x^2+1)^2"),
  m("6x(2x^2+1)^2"),
  m("3(4x)^2"),
];
const check = `<section id="check" class="ls">${ltop(2)}
<main class="lmain"><article class="card">
  <p class="tag turn">Your turn</p>
  <h2>Differentiate ${m("g(x) = (2x^2 + 1)^3")}</h2>
  <div class="answers">${opts.map((o, i) => `<button class="ans ${i === 1 ? "right" : ""}"><span class="k">${i + 1}</span>${o}</button>`).join("")}</div>
</article></main>
<footer class="lfoot good"><div class="fb"><span class="ok">${ic("check", 26)}</span><div><b>Spot on.</b> ${m("3u^2 \\cdot 4x = 12x(2x^2+1)^2")}<br><small>Chain rule moved 3 steps up the trail.</small></div></div><a class="btn go" href="#map">Keep going</a></footer></section>`;

const onboarding = `<section id="onboarding" class="ls onb">${`<header class="lbar"><a class="x" href="#today" aria-label="Close">${ic("x", 22)}</a>${dots(2, 5)}<span></span></header>`}
<div class="stickers" aria-label="What Guru has noticed so far"><span>For work</span><span>Tries first</span><span>Percentages: solid</span><span class="ghost">Depth: still working it out</span></div>
<main class="lmain"><article class="card">
  <p class="tag">Statistics for work, first lesson</p>
  <h2>Nine people earn £30k. One earns £1.2m. What's the “average” salary?</h2>
  ${M("\\bar{x} = \\frac{9 \\times 30 + 1200}{10} = 147")}
  <p class="lead">£147k, and nobody in the room earns anything like it. What next?</p>
  <div class="answers three">
    <button class="ans pick"><span class="k">1</span>Let me try one</button>
    <button class="ans"><span class="k">2</span>Another example</button>
    <button class="ans"><span class="k">3</span>Why does this happen?</button>
  </div>
</article></main></section>`;

// The trail map: one winding road, a camp per topic, a stop per idea.
const ideas = [
  ["Limits", 1, "Limits"],
  ["One-sided", 1],
  ["Continuity", 0.9, null, "due"],
  ["Derivative", 0.85, "Derivatives"],
  ["Power rule", 0.8],
  ["Product rule", 0.55, null, "due"],
  ["Chain rule", 0.4, null, "here"],
  ["Implicit", 0],
  ["Rates", 0],
  ["Antiderivative", 0, "Integrals"],
  ["Area", 0],
];
const road = (() => {
  const pts = ideas.map((_, i) => [70 + i * 100, 180 + Math.sin(i * 0.9) * 90]);
  const d = pts
    .map((p, i) =>
      i ? `S ${p[0] - 50} ${p[1]} ${p[0]} ${p[1]}` : `M ${p[0]} ${p[1]}`,
    )
    .join(" ");
  return `<svg class="road-map" viewBox="0 0 1160 360" role="img" aria-label="Calculus trail">
  <path d="${d}" class="road wide"/><path d="${d}" class="road"/>
  ${pts
    .map(([x, y], i) => {
      const [n, p, camp, k] = ideas[i];
      return `${camp ? `<g class="camp" transform="translate(${x} ${y < 180 ? y + 70 : y - 62})"><rect x="-58" y="-18" width="116" height="34" rx="17"/><text y="5">${camp}</text></g>` : ""}
    <g class="stop ${p >= 0.8 ? "done" : p > 0 ? "part" : ""} ${k || ""}" transform="translate(${x} ${y})">
    <circle r="${k === "here" ? 22 : 16}"/>${p >= 0.8 ? `<path d="M-6 0l4 4L6-5" class="tk"/>` : ""}
    ${k === "due" ? `<g class="fl" transform="translate(10 -34)"><path d="M0 22V0h16l-4 6 4 6H0"/></g>` : ""}
    <text y="${k === "here" ? 44 : 38}">${n}</text></g>`;
    })
    .join("")}</svg>`;
})();
const map = `<section id="map">${top("Calculus")}
<main class="mapm"><div class="mh"><h1>Calculus trail</h1><p class="sub">6 stops cleared, 2 flagged for a quick recall, you're at the chain rule.</p></div>
<div class="mapbox">${road}</div>
<div class="legendless"><div><b>Product rule</b> has a flag: it's been 9 days. One recall now keeps it for about three weeks.</div><a class="btn go" href="#check">Recall it</a></div>
</main></section>`;

const css = `
:root{color-scheme:light dark;--ground:light-dark(#f2f6f1,#0a1917);--card:light-dark(#ffffff,#11272a);--ink:light-dark(#122321,#e7f3ef);
--soft:light-dark(#4c605c,#9db8b1);--line:light-dark(#d8e3dd,#23403d);--pine:light-dark(#0e4b43,#0f3d37);--pine-ink:#effaf6;
--tan:#ff7a1a;--tan-ink:#2a1300;--tan-edge:#c4520a;--mint:light-dark(#d4f5e3,#16443a);--mint-ink:light-dark(#11633f,#7fe0ae);--f:"Gabarito Variable",system-ui,sans-serif}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}html,body{margin:0;height:100%}
body{background:var(--ground);color:var(--ink);font:500 17px/1.55 var(--f)}
h1,h2{margin:0;font-weight:850;letter-spacing:-0.01em}h1{font-size:56px;line-height:1}h2{font-size:28px;line-height:1.15}
p{margin:0}a{color:inherit;text-decoration:none}button{font:inherit;color:inherit}
section{display:none;min-height:100vh;flex-direction:column}section:target{display:flex}body:not(:has(section:target)) #today{display:flex}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;height:52px;padding:0 26px;border-radius:16px;font-weight:800;font-size:18px;cursor:pointer;border:0}
.btn.go{background:var(--tan);color:var(--tan-ink);box-shadow:0 4px 0 var(--tan-edge)}
.btn.wide{min-width:300px}
a:focus-visible,button:focus-visible{outline:3px solid var(--tan);outline-offset:3px}
.sub{color:var(--soft);margin:4px 0 18px}
.bar{display:flex;align-items:center;gap:28px;padding:14px 32px}
.logo{font-weight:900;font-size:28px;letter-spacing:-0.03em;color:var(--pine)}
:root[data-theme=dark] .logo{color:var(--tan)}
.bar nav{display:flex;gap:8px;flex:1}
.bar nav a{padding:8px 16px;border-radius:999px;font-weight:700;border:2px solid var(--line)}
.bar nav a.on{background:var(--pine);border-color:var(--pine);color:var(--pine-ink)}
.bar nav .add{border-style:dashed;color:var(--soft)}
.due{display:flex;align-items:center;gap:6px;font-weight:800;color:var(--tan-ink);background:var(--tan);padding:8px 14px;border-radius:999px}
.today{padding:8px 32px 40px;max-width:1280px}
.hero{background:var(--pine);color:var(--pine-ink);border-radius:28px;padding:40px 44px;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,540px);gap:24px;align-items:center;margin-bottom:36px}
.hero .pre{font-weight:700;opacity:.85}.hero h1{font-size:68px;margin:6px 0 12px}.hero .why{max-width:40ch;margin-bottom:24px;opacity:.92}
.stretch .road{fill:none;stroke:#ffffff33;stroke-width:6;stroke-dasharray:2 12;stroke-linecap:round}
.stretch .stop circle{fill:var(--pine);stroke:#ffffff66;stroke-width:3}
.stretch .stop.done circle{fill:#ffffff;stroke:#fff}.stretch .tk{fill:none;stroke:var(--pine);stroke-width:2.6;stroke-linecap:round;stroke-linejoin:round}
.stretch .stop.here circle{fill:var(--tan);stroke:#fff;stroke-width:4}
.stretch text{fill:var(--pine-ink);font:700 14px var(--f);text-anchor:middle}
.tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px}
.tile{background:var(--card);border:2px solid var(--line);border-radius:20px;padding:20px;min-height:132px;display:flex;flex-direction:column;justify-content:space-between;box-shadow:0 4px 0 var(--line)}
.tile b{font-size:19px;font-weight:750}.tile span{color:var(--soft);font-size:14px;font-weight:700}
.ls{background:var(--ground)}
.lbar{display:grid;grid-template-columns:48px minmax(0,1fr) auto;gap:20px;align-items:center;padding:16px 28px}
.x{display:grid;place-items:center;width:48px;height:48px;border-radius:14px;color:var(--soft)}
.ask{display:flex;gap:6px;align-items:center;font-weight:800;color:var(--soft);padding:10px 14px;border-radius:14px;border:2px solid var(--line)}
.dots{list-style:none;margin:0 auto;padding:0;display:flex;align-items:center;gap:0;width:min(100%,560px)}
.dots li{flex:1;height:12px;border-radius:6px;background:var(--line);margin:0 3px}
.dots li.done{background:var(--pine)}:root[data-theme=dark] .dots li.done{background:var(--mint-ink)}
.dots li.here{background:linear-gradient(90deg,var(--tan) 50%,var(--line) 50%)}
.lmain{flex:1;display:grid;place-items:start center;padding:24px}
.card{width:min(100%,760px);background:var(--card);border-radius:28px;padding:36px 40px;border:2px solid var(--line);box-shadow:0 6px 0 var(--line)}
.tag{display:inline-block;font-weight:800;font-size:15px;background:var(--mint);color:var(--mint-ink);padding:4px 12px;border-radius:999px;margin-bottom:14px}
.tag.turn{background:var(--tan);color:var(--tan-ink)}
.card h2{margin-bottom:22px}.card h2 .katex{font-size:1em}
.chips{display:flex;flex-direction:column;gap:12px}
.chip{display:flex;gap:16px;align-items:flex-start;text-align:left;padding:14px 18px;border-radius:18px;background:var(--ground);border:2px solid transparent;width:100%}
.chip p{font-weight:700}.chip .katex-display{margin:.3em 0 0;text-align:left}.chip .katex-display>.katex{text-align:left}
.chip .n{flex:none;display:grid;place-items:center;width:34px;height:34px;border-radius:12px;background:var(--pine);color:var(--pine-ink);font-weight:850}
.chip.locked{border:2px dashed var(--tan);background:transparent;cursor:pointer}.chip.locked .n{background:var(--tan);color:var(--tan-ink)}
.peek{display:block;color:var(--soft);font-size:15px;margin-top:2px}
.lfoot{display:flex;justify-content:center;align-items:center;gap:24px;padding:20px 28px;border-top:2px solid var(--line)}
.lfoot.good{background:var(--mint);border-color:transparent;justify-content:space-between}
.fb{display:flex;gap:16px;align-items:center;color:var(--mint-ink);font-size:18px}.fb b{font-weight:850}.fb small{font-size:15px;font-weight:700}
.fb .ok{display:grid;place-items:center;width:52px;height:52px;border-radius:50%;background:var(--mint-ink);color:var(--card)}
.fb .katex{color:var(--ink)}
.answers{display:grid;grid-template-columns:1fr 1fr;gap:14px}.answers.three{grid-template-columns:1fr;margin-top:18px}
.ans{display:flex;align-items:center;gap:14px;min-height:72px;padding:14px 18px;border-radius:18px;border:2px solid var(--line);background:var(--card);box-shadow:0 4px 0 var(--line);font-size:21px;font-weight:700;text-align:left;cursor:pointer}
.answers.three .ans{min-height:60px;font-size:18px}
.ans .k{display:grid;place-items:center;flex:none;width:30px;height:30px;border-radius:10px;border:2px solid var(--line);font-size:14px;color:var(--soft)}
.ans.right{border-color:var(--mint-ink);background:var(--mint);box-shadow:0 4px 0 var(--mint-ink)}.ans.right .k{background:var(--mint-ink);border-color:var(--mint-ink);color:var(--card)}
.ans.pick{border-color:var(--pine);box-shadow:0 4px 0 var(--pine)}:root[data-theme=dark] .ans.pick{border-color:var(--tan);box-shadow:0 4px 0 var(--tan-edge)}
.lead{margin-top:4px}
.stickers{display:flex;gap:10px;justify-content:center;flex-wrap:wrap;padding:0 24px 4px}
.stickers span{font-weight:800;font-size:15px;padding:8px 14px;border-radius:12px;background:var(--pine);color:var(--pine-ink);rotate:-1.5deg}
.stickers span:nth-child(2){rotate:1.5deg;background:var(--tan);color:var(--tan-ink)}.stickers span:nth-child(3){rotate:-.5deg}
.stickers .ghost{background:transparent;border:2px dashed var(--line);color:var(--soft);rotate:0deg}
.mapm{padding:8px 32px 32px;display:flex;flex-direction:column;gap:18px}.mapm h1{font-size:48px}
.mapbox{background:var(--card);border:2px solid var(--line);border-radius:28px;padding:16px 20px}
.road-map{width:100%;height:auto}
.road-map .road{fill:none;stroke:var(--line);stroke-width:14;stroke-linecap:round}.road-map .road.wide{stroke:var(--ground);stroke-width:34}
.road-map .stop circle{fill:var(--card);stroke:var(--line);stroke-width:4}
.road-map .stop.done circle{fill:var(--pine);stroke:var(--pine)}:root[data-theme=dark] .road-map .stop.done circle{fill:var(--mint-ink);stroke:var(--mint-ink)}
.road-map .stop.part circle{fill:var(--mint);stroke:var(--mint-ink)}
.road-map .stop.here circle{fill:var(--tan);stroke:var(--tan-edge);stroke-width:5}
.road-map .tk{fill:none;stroke:var(--card);stroke-width:3;stroke-linecap:round;stroke-linejoin:round}
.road-map text{text-anchor:middle;font:750 15px var(--f);fill:var(--ink)}
.road-map .fl path{fill:var(--tan);stroke:var(--tan-edge);stroke-width:2}
.road-map .camp rect{fill:var(--pine)}.road-map .camp text{fill:var(--pine-ink);font-weight:850}
.legendless{display:flex;justify-content:space-between;align-items:center;gap:20px;background:var(--card);border:2px solid var(--line);border-radius:22px;padding:18px 22px}
@media (max-width:700px){.lbar{padding:10px 12px;gap:10px}.ask{padding:8px;font-size:0;gap:0}.lmain{padding:12px}
.card{padding:22px 18px;border-radius:22px}.card h2{font-size:23px}.answers{grid-template-columns:1fr}.ans{min-height:60px;font-size:19px}
.lfoot{padding:14px}.lfoot.good{flex-direction:column;align-items:stretch}.btn.wide,.lfoot .btn{min-width:0;width:100%}.fb{font-size:16px}}
`;
module.exports = {
  name: "trail",
  fonts: ["gabarito/index.css"],
  html: today + lesson + check + onboarding + map,
  css,
};
