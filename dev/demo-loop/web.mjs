// SPDX-FileCopyrightText: 2026 missing-foss
// SPDX-License-Identifier: AGPL-3.0-or-later

// The web half of the README's demo loop, as stills: each key step is a 2x
// screenshot clipped to a 16:9 box around the action, so it reads at README
// width; stitch.sh holds each still for a fixed time. Against the showcase
// library only (dev/README.md), with no selections yet. Also renders the
// phone outline the stitch draws around the phone's screens.
//
// B=<server URL> TROBAR_DEMO_USER=... TROBAR_DEMO_PASSWORD=... OUT=<dir> node dev/demo-loop/web.mjs
import { chromium } from '@playwright/test';

const need = (k) => { const v = process.env[k]; if (!v) throw new Error(`${k} is not set`); return v; };
const B = need('B'), OUT = need('OUT');
const PLAYLIST = process.env.PLAYLIST || 'Kitchen Dancing';
// Narrow enough that the row fills the frame, wide enough (sm: is 640) to keep it on one line.
const VW = 720, VH = 800;
const b = await chromium.launch();
const ctx = await b.newContext({ viewport: { width: VW, height: VH }, deviceScaleFactor: 2 });
const p = await ctx.newPage();
await p.goto(B + '/login');
await p.fill('input[name=username]', need('TROBAR_DEMO_USER'));
await p.fill('input[name=password]', need('TROBAR_DEMO_PASSWORD'));
await p.click('button[type=submit]'); await p.waitForLoadState('networkidle');

// A 16:9 box that holds every given element plus a margin, kept inside the page.
async function clipAround(locs, pad = 24, minW = 420) {
  const boxes = [];
  for (const l of locs) { const bb = await l.boundingBox(); if (bb) boxes.push(bb); }
  if (!boxes.length) throw new Error('nothing to clip around');
  let x0 = Math.min(...boxes.map(r => r.x)) - pad, y0 = Math.min(...boxes.map(r => r.y)) - pad;
  let x1 = Math.max(...boxes.map(r => r.x + r.width)) + pad, y1 = Math.max(...boxes.map(r => r.y + r.height)) + pad;
  let w = Math.max(x1 - x0, minW), h = y1 - y0;
  if (w / h < 16 / 9) w = h * 16 / 9; else h = w * 9 / 16;
  const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
  const vw = VW, vh = VH;
  w = Math.min(w, vw); h = Math.min(h, vh);
  const x = Math.min(Math.max(cx - w / 2, 0), vw - w), y = Math.min(Math.max(cy - h / 2, 0), vh - h);
  return { x, y, width: w, height: h };
}

// For the demo only: the showcase files are silent, so every size would read 0.0 GB.
// Hide the space parts of the Sync to... dialog: the legend, each device's bar and its line, and the size in the summary.
async function hideSpace(dlg) {
  await dlg.evaluate(el => {
    el.querySelectorAll('[data-picker-line], canvas[data-picker-bar]').forEach(n => { (n.closest('span.block') || n).style.display = 'none'; });
    el.querySelectorAll('div[aria-hidden="true"].flex-wrap').forEach(n => { n.style.display = 'none'; });
    const w = el.querySelector('[data-picker-what]'); if (w) w.textContent = w.textContent.replace(/ · [\d.]+ GB$/, '');
  });
}
let n = 0;
async function shot(name, locs, pad) {
  n += 1;
  const file = `${OUT}/w${String(n).padStart(2, '0')}_${name}.png`;
  await p.screenshot({ path: file, clip: await clipAround(locs, pad) });
  console.log(file);
}


const ARTIST = process.env.ARTIST || 'Marigold Avenue', ALBUM = process.env.ALBUM || 'Polaroid Hearts';
// 1. The library: an album, for the phone.
await p.goto(B + '/#library'); await p.waitForTimeout(2000);
const artistBtn = p.getByText(ARTIST, { exact: true }).locator('visible=true').first();
await artistBtn.scrollIntoViewIfNeeded(); await p.waitForTimeout(300);
await shot('artist', [artistBtn], 60);
await artistBtn.click(); await p.waitForTimeout(1500);
const albumTitle = p.getByText(ALBUM, { exact: true }).locator('visible=true').first();
const albumRow = albumTitle.locator('xpath=ancestor::div[.//button[normalize-space()="Sync to…"]][1]');
const albumSync = albumRow.getByRole('button', { name: 'Sync to…' }).first();
const heading = p.getByRole('heading', { name: ARTIST }).first();
await heading.scrollIntoViewIfNeeded(); await p.evaluate(() => window.scrollBy(0, -40)); await p.waitForTimeout(300);
await shot('album', [heading, albumSync, albumRow.locator('img').first()], 24);
await albumSync.click(); await p.waitForTimeout(900);
const dlgA = p.locator('dialog[open], [role=dialog]').locator('visible=true').first();
await dlgA.locator('input[type=checkbox]').first().check(); await p.waitForTimeout(500);
await hideSpace(dlgA);
await shot('album_ticked', [dlgA], 20);
await dlgA.getByRole('button', { name: 'Add & send now' }).click();
const toastA = p.getByText(/queued to/).locator('visible=true').first();
await toastA.waitFor({ timeout: 5000 }); await p.waitForTimeout(300);
await shot('album_queued', [toastA, p.getByText('Library', { exact: true }).locator('visible=true').first()], 24);
await p.waitForTimeout(4000);

// 2. The second example: a playlist.
await p.goto(B + '/#playlists'); await p.waitForTimeout(2000);
const row = p.getByText(PLAYLIST, { exact: true }).first().locator('xpath=ancestor::div[contains(@class,"py-2")][1]');
const actions = row.getByRole('button', { name: /Actions/ });
await shot('row', [row], 40);

await actions.click(); await p.waitForTimeout(600);
const syncTo = p.getByText('Sync to…').locator('visible=true').first();
await shot('menu', [row, syncTo], 28);

await syncTo.click(); await p.waitForTimeout(900);
const dialog = p.locator('dialog[open], [role=dialog]').locator('visible=true').first();
await hideSpace(dialog);
await shot('dialog', [dialog], 20);

const box = dialog.locator('input[type=checkbox]').first();
await box.check(); await p.waitForTimeout(500);
await hideSpace(dialog);
await shot('ticked', [dialog], 20);

await dialog.getByRole('button', { name: 'Add & send now' }).click();
const toast = p.getByText(/queued to/).locator('visible=true').first();
await toast.waitFor({ timeout: 5000 }); await p.waitForTimeout(300);
await shot('queued', [toast, p.getByText('Library', { exact: true }).locator('visible=true').first()], 24);

// The phone outline: a dark frame with rounded corners, transparent inside.
const fp = await b.newPage({ viewport: { width: 328, height: 700 } });
await fp.setContent('<body style="margin:0;background:transparent"><div style="box-sizing:border-box;width:328px;height:700px;'
  + 'border:12px solid #1d1b20;border-radius:46px;box-shadow:0 0 0 1.5px #5d5a60 inset"></div></body>');
await fp.screenshot({ path: `${OUT}/phone-frame.png`, omitBackground: true });

await ctx.close(); await b.close();
