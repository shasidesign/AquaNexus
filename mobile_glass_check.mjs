
import { chromium } from 'file:///C:/Projects/aquasentinel/web/node_modules/@playwright/test/index.mjs';

const VIEWPORTS = [
  { width: 320, height: 640 },
  { width: 360, height: 740 },
  { width: 390, height: 844 },
  { width: 430, height: 932 },
];
const SECTIONS = ['Overview', 'Farms & ponds', 'Analytics', 'Sensors & devices', 'Alerts', 'Notifications', 'Settings'];

const browser = await chromium.launch({
  executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  headless: true,
});

let failed = false;
try {
  const context = await browser.newContext({ viewport: VIEWPORTS[0] });
  const page = await context.newPage();
  await page.goto('http://127.0.0.1:4181', { waitUntil: 'networkidle' });
  await page.getByLabel('Email').fill('qa-mobile@example.test');
  await page.getByLabel('Password').fill('QaMobilePass-2026!');
  await page.getByRole('button', { name: /sign in/i }).click();
  await page.getByRole('heading', { name: 'Operations overview' }).waitFor({ timeout: 10000 });
  await page.waitForTimeout(800);

  for (const vp of VIEWPORTS) {
    await page.setViewportSize(vp);
    await page.waitForTimeout(250);
    for (const sec of SECTIONS) {
      await page.getByRole('button', { name: sec, exact: true }).click();
      await page.waitForTimeout(300);
      const report = await page.evaluate(() => {
        const docOverflow = document.documentElement.scrollWidth - window.innerWidth;
        const panel = document.querySelector('.panel');
        const card = document.querySelector('.cards article');
        const header = document.querySelector('.layout header');
        const pStyle = panel ? getComputedStyle(panel) : null;
        const cStyle = card ? getComputedStyle(card) : null;
        const hStyle = header ? getComputedStyle(header) : null;
        const heroImg = document.querySelector('.overview-hero img, .section-hero img, .forecasting-visual img');
        return {
          docOverflow,
          panelBlur: pStyle?.backdropFilter || pStyle?.webkitBackdropFilter || 'none',
          panelBg: pStyle?.backgroundColor || 'none',
          cardBlur: cStyle?.backdropFilter || cStyle?.webkitBackdropFilter || 'none',
          headerBlur: hStyle?.backdropFilter || hStyle?.webkitBackdropFilter || 'none',
          heroLoaded: heroImg ? heroImg.complete && heroImg.naturalWidth > 0 : null,
          heroDecoding: heroImg ? heroImg.getAttribute('decoding') : null,
          heroLoading: heroImg ? heroImg.getAttribute('loading') : null,
        };
      });
      const ok = report.docOverflow <= 1;
      if (!ok) failed = true;
      console.log(`${vp.width}x${vp.height} | ${sec.padEnd(18)} | overflow=${report.docOverflow} | panelBlur=${report.panelBlur} | headerBlur=${report.headerBlur} | panelBg=${report.panelBg} | hero=${report.heroLoaded}`);
    }
  }
} finally {
  await browser.close();
}
if (failed) process.exit(1);
