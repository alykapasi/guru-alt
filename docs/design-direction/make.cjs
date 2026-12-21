const fs = require("fs");
const { chromium } = require(process.env.PLAYWRIGHT_PATH || "playwright");
const scale = Number(process.argv[2] || 1);
const only = process.argv[3];
(async () => {
  const b = await chromium.launch();
  for (const mod of ["./trail.cjs", "./bench.cjs"]) {
    delete require.cache[require.resolve(mod)];
    const d = require(mod);
    if (only && d.name !== only) continue;
    fs.writeFileSync(
      `${__dirname}/${d.name}.html`,
      `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>${d.name}</title>
<link rel="stylesheet" href="node_modules/katex/dist/katex.min.css">${d.fonts.map((f) => `<link rel="stylesheet" href="node_modules/@fontsource-variable/${f}">`).join("")}
<style>${d.css}</style><script>{const t=new URLSearchParams(location.search).get("theme");if(t)document.documentElement.dataset.theme=t}</script></head><body>${d.html}</body></html>`,
    );
    const out = `${__dirname}/shots-${d.name}`;
    fs.mkdirSync(out, { recursive: true });
    for (const theme of ["light", "dark"]) {
      const page = await (
        await b.newContext({
          viewport: { width: 1440, height: 900 },
          deviceScaleFactor: scale,
        })
      ).newPage();
      for (const s of ["today", "lesson", "check", "onboarding", "map"]) {
        await page.goto(
          `file://${__dirname}/${d.name}.html?theme=${theme}#${s}`,
        );
        await page.evaluate(() => document.fonts.ready);
        await page.waitForTimeout(250);
        await page.screenshot({ path: `${out}/${s}-${theme}.png` });
      }
    }
    const ph = await (
      await b.newContext({
        viewport: { width: 390, height: 844 },
        deviceScaleFactor: scale,
      })
    ).newPage();
    for (const s of ["lesson", "check"]) {
      await ph.goto(`file://${__dirname}/${d.name}.html?theme=light#${s}`);
      await ph.evaluate(() => document.fonts.ready);
      await ph.waitForTimeout(250);
      await ph.screenshot({ path: `${out}/${s}-phone.png` });
    }
  }
  await b.close();
  console.log("done");
})();
