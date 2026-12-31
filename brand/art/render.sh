#!/bin/sh
# Turn the artwork pages into pictures. Needs Node with Playwright.
cd "$(dirname "$0")" && NODE_PATH="${NODE_PATH:-$(npm root -g)}" node -e '
const { chromium } = require("playwright");
(async () => {
  const browser = await chromium.launch();
  for (const [name, width, height, scale, out] of [
    ["banner", 1200, 450, 2, "../banner.png"], ["layer", 1200, 380, 2, "../layer.png"],
    ["system", 1600, 1200, 1, "../system.png"], ["card", 1200, 630, 1, "../../site/public/card.png"],
  ]) {
    const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: scale });
    await page.goto(`file://${process.cwd()}/${name}.html`);
    await page.evaluate(() => document.fonts.ready);
    await page.screenshot({ path: out });
  }
  await browser.close();
})();'
