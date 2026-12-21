const { chromium } = require(process.env.PLAYWRIGHT_PATH || "playwright");
const P = __dirname,
  OUT = P + "/shots";
require("fs").mkdirSync(OUT, { recursive: true });
const scale = Number(process.argv[2] || 1);
(async () => {
  const b = await chromium.launch();
  for (const theme of ["light", "dark"]) {
    const ctx = await b.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: scale,
    });
    const page = await ctx.newPage();
    for (const s of ["today", "lesson", "check", "onboarding", "map"]) {
      await page.goto(`file://${P}/proto.html?theme=${theme}#${s}`);
      await page.waitForTimeout(400);
      await page.evaluate(() => document.fonts.ready);
      await page.screenshot({ path: `${OUT}/${s}-${theme}.png` });
    }
    await ctx.close();
  }
  const ph = await b.newContext({
    viewport: { width: 390, height: 844 },
    deviceScaleFactor: scale,
  });
  const p2 = await ph.newPage();
  for (const s of ["check", "lesson"]) {
    await p2.goto(`file://${P}/proto.html?theme=light#${s}`);
    await p2.waitForTimeout(400);
    await p2.screenshot({ path: `${OUT}/${s}-phone.png` });
  }
  await b.close();
})();
