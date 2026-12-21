// Every web screen: how to reach it from a fixture. Used by screens.mjs (screenshots and
// side-by-side sheets) and a11y.mjs (accessibility, 200% text, reduced motion).
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const ART = path.resolve(here, '../../../design/Artwork');
const TV_ID = '5a1e7c1e-0000-4000-8000-00000000c457';
const PIN = 'p1nFixtureOnly0000000000000000000000000000w';
const OFFER = 'OfferFixtureOnly0001';
const SHARE = encodeURIComponent('https://youtu.be/ALPINELIGHT?t=734');
const OTHER_TVS = JSON.stringify([{ origin: 'https://bedroom.cast.home.example', name: 'Bedroom TV' }, { origin: 'https://studio.cast.home.example', name: 'Studio TV' }]);

async function previewFromShare(page, url, share = SHARE) {
  await page.goto(`${url}/cast#u=${share}`);
  await page.getByRole('button', { name: /Play now|Ask to play now|Add to queue/ }).first().waitFor();
}

export const SCREENS = [
  { id: 'P01', name: 'setup', design: 'P01-android-setup.png', fixture: 'household (info: artwork, APK)', role: 'none', path: '/setup' },
  { id: 'P01', name: 'setup-apk-details', design: 'P01-android-setup.png', fixture: 'household (info.android_apk)', role: 'none', path: '/setup', extra: true,
    act: async (page) => { await page.getByRole('button', { name: 'Download Android app' }).click(); await page.getByRole('dialog').waitFor(); } },
  { id: 'P02', name: 'find-a-tv', design: 'P02-find-a-tv.png', fixture: 'household (info)', role: 'none', path: '/connect' },
  { id: 'P02', name: 'pairing-code', design: 'P02-find-a-tv.png', fixture: 'household (info)', role: 'none', path: '/connect/code', extra: true,
    act: async (page) => { await page.getByLabel('Code on the TV').fill('7kq4mxd2'); } },
  { id: 'P03', name: 'iphone-setup', design: 'P03-iphone-setup.png', fixture: 'household; info.shortcut_url set (sample)', role: 'none', path: '/setup/iphone', scenario: { info: { artwork: true, shortcut: true, apk: true, airplay: true } } },
  { id: 'P03', name: 'iphone-setup-no-shortcut', design: 'P03-iphone-setup.png', fixture: 'household; no shortcut_url (default)', role: 'none', path: '/setup/iphone', extra: true },
  { id: 'P03', name: 'shortcut-guide', design: 'P03-iphone-setup.png', fixture: 'household', role: 'none', path: '/setup/iphone/shortcut', extra: true },
  { id: 'P04', name: 'pairing-approval', design: 'P04-pairing-approval.png', fixture: 'household; pairing pending', role: 'none', path: `/pair#v=1&tv=${TV_ID}&pin=${PIN}&o=${OFFER}`, ua: 'desktop',
    act: async (page) => { await page.getByLabel('Name this phone').fill('Alex’s iPhone'); await page.getByRole('button', { name: 'Pair this browser' }).click(); await page.getByText('Check your TV').waitFor(); } },
  { id: 'P05', name: 'dashboard', design: 'P05-dashboard.png', fixture: 'household', role: 'device', path: '/' },
  { id: 'P07', name: 'browser-sender', design: 'P07-browser-sender.png', fixture: 'household', role: 'device', path: '/cast',
    act: async (page) => { await page.getByLabel('Link', { exact: true }).fill('https://youtu.be/ALPINELIGHT?t=734'); await page.getByLabel('Link', { exact: true }).blur(); } },
  { id: 'P08', name: 'media-preview', design: 'P08-media-preview.png', fixture: 'household; resolve Alpine Light t=734', role: 'device', path: null,
    act: async (page, url) => previewFromShare(page, url) },
  { id: 'P09', name: 'remote-control', design: 'P09-remote-control.png', fixture: 'household', role: 'device', path: '/remote' },
  { id: 'P10', name: 'shared-queue', design: 'P10-shared-queue.png', fixture: 'household', role: 'device', path: '/queue' },
  { id: 'P11', name: 'cast-history', design: 'P11-cast-history.png', fixture: 'household (history)', role: 'device', path: '/history' },
  { id: 'P12', name: 'your-televisions', design: 'P12-your-televisions.png', fixture: 'household + two remembered TV addresses', role: 'device', path: '/tvs', storage: { 'couchloom.tvs.v1': OTHER_TVS } },
  { id: 'P13', name: 'immich-picker', design: 'P13-immich-picker.png', fixture: 'photos (album items)', role: 'device', path: '/photos/al-italian-summer',
    act: async (page) => { await page.getByRole('button', { name: /^Photo 4 of 9/ }).click(); } },
  { id: 'P14', name: 'photo-controls', design: 'P14-photo-controls.png', fixture: 'photos', role: 'device', path: '/photos/now', scenario: { fixture: 'photos' } },
  { id: 'P15', name: 'local-transfer', design: 'P15-local-transfer.png', fixture: 'household; 32 MB file, upload slowed', role: 'device', path: '/file', scenario: { slowUpload: 60 },
    act: async (page) => {
      const img = fs.readFileSync(path.join(ART, 'italian-summer-06.jpg'));
      const buf = Buffer.concat([img, Buffer.alloc(32 * 1024 * 1024 - img.length)]);
      await page.locator('#file-input').setInputFiles({ name: 'Into the blue.jpg', mimeType: 'image/jpeg', buffer: buf });
      await page.getByRole('button', { name: 'Send to TV' }).click();
      await page.waitForFunction(() => { const p = document.querySelector('[role=progressbar]'); return p && Number(p.getAttribute('aria-valuenow')) >= 42; }, null, { timeout: 30000 });
      await page.evaluate(() => fetch('/__mock/scenario', { method: 'POST', body: JSON.stringify({ slowUpload: 100000 }) }));
    } },
  { id: 'P15', name: 'local-transfer-chosen', design: 'P15-local-transfer.png', fixture: 'household', role: 'device', path: '/file', extra: true,
    act: async (page) => { await page.locator('#file-input').setInputFiles(path.join(ART, 'italian-summer-06.jpg')); } },
  { id: 'P16', name: 'guest-browser', design: 'P16-guest-browser.png', fixture: 'guest-request (guest view); invite link', role: 'none', path: '/g#i=InviteFixtureOnly001', scenario: { fixture: 'guest-request-guest-view' },
    act: async (page) => {
      await page.getByLabel('Your name').fill('Jules');
      await page.getByLabel('Link to share').fill('https://youtu.be/COASTBYRAIL');
      await page.getByRole('button', { name: 'Preview' }).click();
      await page.getByRole('img', { name: 'Ready to send' }).waitFor();
    } },
  { id: 'P17', name: 'music-controls', design: 'P17-music-controls.png', fixture: 'music', role: 'device', path: '/now', scenario: { fixture: 'music' } },
  { id: 'P18', name: 'ready-in-stremio', design: 'P18-ready-in-stremio.png', fixture: 'household; resolve The Crossing (ambiguous)', role: 'device', path: null,
    act: async (page, url) => {
      await previewFromShare(page, url, encodeURIComponent('https://films.example/the-crossing'));
      await page.getByRole('button', { name: 'Play now' }).click();
      await page.getByText('Ready in Stremio TV').waitFor();
    } },
  { id: 'P19', name: 'screen-mirroring', design: 'P19-screen-mirroring.png', fixture: 'household (AirPlay on and reachable)', role: 'device', path: '/mirror' },
  { id: 'P21', name: 'preferences', design: 'P21-preferences.png', fixture: 'household + two remembered TVs', role: 'device', path: '/more', storage: { 'couchloom.tvs.v1': OTHER_TVS } },
  { id: 'P22', name: 'offline-recovery', design: 'P22-offline-recovery.png', fixture: 'household; network cut while sending', role: 'device', path: null, expectNetworkErrors: true,
    act: async (page, url, ctx) => {
      await previewFromShare(page, url);
      await ctx.setOffline(true);
      await page.getByRole('button', { name: 'Play now' }).click();
      await page.getByText(/is offline/).waitFor();
    } },
  { id: 'P23', name: 'player-override', design: 'P23-player-override.png', fixture: 'household; two players for YouTube', role: 'device', path: null,
    act: async (page, url) => { await previewFromShare(page, url); await page.getByRole('link', { name: /VacuumTube/ }).click(); await page.getByText('Available on this TV').waitFor(); } },
  { id: 'P24', name: 'guest-request', design: 'P24-guest-request.png', fixture: 'guest-request (guest view); ask to play now', role: 'none', path: '/g#i=InviteFixtureOnly001', scenario: { fixture: 'guest-request-guest-view' },
    act: async (page) => {
      await page.getByLabel('Your name').fill('Jules');
      await page.getByLabel('Link to share').fill('https://youtu.be/COASTBYRAIL');
      await page.getByRole('button', { name: 'Preview' }).click();
      await page.getByRole('button', { name: 'Ask to play now' }).click();
      await page.getByText('Waiting for approval').waitFor();
    } },
];
