// P01 setup landing, P02 (browser variant), P03 iPhone setup, P04 pairing approval, help and the
// hand-built Shortcut guide.
import { h, btn, link, linkBtn, appbar, iconBtn, art } from '../ui/dom.js';
import { icon, mark } from '../ui/icons.js';
import { sheet, rememberTv } from '../ui/components.js';
import { errorMessage } from '../core/api.js';
import { defaultDeviceName } from '../core/platform.js';
import { safeArt, bytes } from '../core/format.js';
import { shortcutActions, SHORTCUT_NAME } from '../core/shortcut-steps.js';

const SHORTCUT_URL = /^https:\/\/www\.icloud\.com\/shortcuts\/[0-9a-f]{32}\/?$/;
const CODE_CHARS = '23456789ABCDEFGHJKMNPQRSTVWXYZ';

function brandBar(ctx, { help = true } = {}) {
  return h('header', { class: 'appbar' },
    h('div', { class: 'brand' }, mark({ size: 30 }), h('span', { text: 'Couchloom Cast' })),
    help ? link('/help', { class: 'icon-btn', 'aria-label': 'Help' }, icon('help', { size: 26 })) : null);
}

export function handoffNotice(ctx) {
  const err = ctx.startOpts && ctx.startOpts.handoffError;
  if (!err) return null;
  const text = {
    too_long: 'That shared link was too long to open. Paste it here instead.',
    no_link: 'The shared text did not contain a web link.',
    invalid: 'That code link is damaged or incomplete. On the TV, open Pair a phone and scan the new code.',
    version: 'That code comes from a newer version of Couchloom Cast. Update the TV or this page, then scan again.',
  }[err] || 'That link could not be used.';
  return h('div', { class: 'banner', role: 'alert' }, icon('info'), h('span', { class: 'grow', text }));
}

function standaloneNotice(ctx) {
  if (!ctx.state.platform.standalone || ctx.state.session) return null;
  return h('div', { class: 'panel note' }, icon('info'),
    h('p', { text: 'This Home Screen app keeps its own sign-in, separate from Safari. Pair it once more here; your TV will ask for approval again.' }));
}

function pendingNotice(ctx) {
  const p = ctx.state.pending;
  if (!p || !p.url) return null;
  return h('div', { class: 'panel note' }, icon('link'),
    h('p', null, 'Your shared link is waiting. It opens as a preview after this phone is paired; nothing plays until you choose.'));
}

// ---------------------------------------------------------------- P01
export function setupScreen(ctx) {
  const info = ctx.state.info;
  const tvName = info ? info.name : null;
  const p = ctx.state.platform;
  const apk = info && info.android_apk;
  const hero = safeArt(info && info.artwork)
    ? art(safeArt(info.artwork), { cls: 'hero' })
    : h('div', { class: 'art hero generated' }, mark({ size: 96 }));
  if (tvName) hero.append(h('span', { class: 'badge' }, icon('tv', { size: 18 }), tvName));

  const browserTarget = ctx.state.pairOffer ? '/pair' : '/connect';
  const s = h('div', { class: 'screen' },
    brandBar(ctx),
    handoffNotice(ctx),
    standaloneNotice(ctx),
    pendingNotice(ctx),
    hero,
    h('div', { class: 'stack', style: { marginTop: '26px' } },
      h('h1', { class: 'h-xl', id: 'screen-title', tabindex: '-1', text: 'Cast from your phone' }),
      h('p', { class: 'body', text: 'Share a link, show your photos or use your phone as the TV remote.' })),
    h('div', { class: 'panel option-card', style: { marginTop: '28px' } }, icon('phone', { size: 26 }),
      h('div', null, h('p', { class: 'h-s', text: 'Android & GrapheneOS' }), h('p', { class: 'sub', style: { marginTop: '4px' }, text: 'No Google Play services needed.' }))),
    h('div', { class: 'actions', style: { marginTop: '28px' } },
      btn('Download Android app', { ico: 'download', onClick: (e) => apkSheet(ctx, apk, e.currentTarget), attrs: { 'aria-haspopup': 'dialog' } }),
      p.android && apk && apk.package ? h('a', { class: 'btn secondary', href: androidIntent(apk.package) }, icon('external'), h('span', { text: 'Open the app' })) : null,
      linkBtn('Use this browser', browserTarget, { kind: 'secondary', ico: 'globe' })),
    h('div', { class: 'spacer' }),
    link('/setup/iphone', { class: 'text-btn center' }, icon('chevronRight', { cls: 'flip-rtl' }), h('span', { text: 'Set up an iPhone' })));
  if (!info) s.insertBefore(unreachable(ctx), s.children[1]);
  return s;
}

function androidIntent(pkg) {
  if (!/^[a-zA-Z][\w]*(\.[a-zA-Z][\w]*)+$/.test(pkg)) return '/setup';
  const fallback = encodeURIComponent(`${location.origin}/setup`);
  return `intent://${location.host}/setup#Intent;scheme=https;package=${pkg};S.browser_fallback_url=${fallback};end`;
}

function unreachable(ctx) {
  return h('div', { class: 'banner', role: 'alert' }, icon('wifiOff'),
    h('span', { class: 'grow', text: 'The TV is not answering at this address. Check that it is on and on the same network.' }),
    h('button', { class: 'text-btn', type: 'button', onclick: () => location.reload() }, 'Retry'));
}

function apkSheet(ctx, apk, opener) {
  const validUrl = apk && typeof apk.url === 'string' && /^\/downloads\/[\w.\-]+\.apk$/.test(apk.url);
  if (!apk || !validUrl) {
    sheet({ title: 'Android app', opener, body: [
      h('p', { class: 'body', text: 'This TV does not offer the Android app for download yet.' }),
      h('p', { class: 'sub', text: 'The TV’s owner can add the signed APK in the receiver settings. Until then, use this browser: it can send links, run the remote and show the queue.' }),
      linkBtn('Use this browser', ctx.state.pairOffer ? '/pair' : '/connect', { kind: 'primary', ico: 'globe' }),
    ] });
    return;
  }
  const row = (label, value, mono = false) => h('div', { class: 'stack-sm' },
    h('p', { class: 'meta', text: label }), h('p', { class: mono ? 'mono kbd-origin' : 'h-s', text: value }));
  const s = sheet({ title: 'Couchloom Cast for Android', opener, body: [
    h('div', { class: 'stack' },
      row('Version', `${apk.version}${apk.size ? ` · ${bytes(apk.size)}` : ''}`),
      apk.min_android ? row('Works on', `Android ${apk.min_android} and newer, including GrapheneOS without Google Play`) : null,
      apk.signer_sha256 ? row('Signing certificate (SHA-256)', groupHex(apk.signer_sha256), true) : null,
      apk.sha256 ? row('File checksum (SHA-256)', groupHex(apk.sha256), true) : null),
    h('ol', { class: 'steps' },
      h('li', null, h('strong', { text: 'Download' }), ' the file below. It comes straight from this TV.'),
      h('li', null, 'Open it. Android asks to ', h('strong', { text: 'allow installs from this browser' }), '; allow it for this install and turn it off afterwards.'),
      h('li', null, 'Before installing, compare the signing certificate above with the one on the TV under ', h('strong', { text: 'Settings › Connections' }), '. If they differ, do not install.'),
      h('li', null, 'Open Couchloom Cast and pick this TV, or scan the code on the TV.')),
    h('a', { class: 'btn primary', href: apk.url, download: '', onclick: () => setTimeout(() => s.close(), 300) }, icon('download'), h('span', { text: 'Download APK' })),
  ] });
}

function groupHex(hex) { return String(hex).replace(/[^0-9a-fA-F]/g, '').toUpperCase().match(/.{1,2}/g)?.join(':') || ''; }

// ---------------------------------------------------------------- P03
export function iphoneScreen(ctx) {
  const info = ctx.state.info || {};
  const shortcutUrl = SHORTCUT_URL.test(info.shortcut_url || '') ? info.shortcut_url : null;
  const signedIn = ctx.isDevice();
  const remoteHref = signedIn ? '/remote' : (ctx.state.pairOffer ? '/pair' : '/connect');

  const card = shortcutUrl
    ? h('div', { class: 'panel shortcut-card stack', style: { padding: '20px' } },
      h('div', { class: 'row' }, h('span', { class: 'app-ico' }, icon('layers')),
        h('div', { class: 'grow' }, h('p', { class: 'h-s', text: SHORTCUT_NAME }), h('p', { class: 'sub', text: 'Apple Shortcuts' }))),
      h('a', { class: 'btn primary', href: shortcutUrl, rel: 'noopener', target: '_blank' }, icon('plus'), h('span', { text: 'Add Shortcut' })),
      h('p', { class: 'meta center' }, 'Confirm in Shortcuts, then enter ', h('strong', { text: location.host }), ' as the TV address.'))
    : h('div', { class: 'panel shortcut-card stack', style: { padding: '20px' } },
      h('div', { class: 'row' }, h('span', { class: 'app-ico' }, icon('layers')),
        h('div', { class: 'grow' }, h('p', { class: 'h-s', text: SHORTCUT_NAME }), h('p', { class: 'sub', text: 'Apple Shortcuts' }))),
      h('p', { class: 'sub', text: 'This TV has not published a signed Shortcut yet. You can build the same Shortcut in a few minutes; the guide lists every action.' }),
      linkBtn('Build the Shortcut', '/setup/iphone/shortcut', { kind: 'secondary', ico: 'book' }));

  return h('div', { class: 'screen' },
    brandBar(ctx),
    handoffNotice(ctx),
    standaloneNotice(ctx),
    pendingNotice(ctx),
    h('div', { class: 'stack' },
      h('p', { class: 'eyebrow', text: 'iPhone setup' }),
      h('h1', { class: 'h-xl', id: 'screen-title', tabindex: '-1', text: 'Add Cast to Share' }),
      h('p', { class: 'body', text: 'Send links from YouTube, Safari and other apps using an Apple Shortcut.' })),
    card,
    h('section', { class: 'stack loose', 'aria-labelledby': 'remote-handy' },
      h('h2', { class: 'eyebrow muted', id: 'remote-handy', text: 'Keep the remote handy' }),
      h('div', { class: 'info-line', style: { color: 'var(--text)', fontSize: 'var(--fs-body)' } }, icon('share'),
        h('p', null, 'In Safari, tap Share, then ', h('strong', { text: 'Add to Home Screen' }), '.'))),
    linkBtn(signedIn ? 'Open web remote' : 'Open web remote', remoteHref, { kind: 'secondary', ico: 'globe' }),
    signedIn ? null : h('p', { class: 'meta center tight', text: 'Pairs this browser with the TV. Works without the Shortcut.' }),
    h('div', { class: 'spacer' }),
    link('/mirror', { class: 'text-btn center' }, icon('airplay'), h('span', { text: 'Use AirPlay or mirror' })));
}

// ---------------------------------------------------------------- Shortcut guide
export function shortcutGuideScreen(ctx) {
  const origin = location.origin;
  const copy = async (e) => {
    try { await navigator.clipboard.writeText(origin); ctx.toast('Address copied'); } catch { ctx.toast('Copy is not allowed here. Select the address and copy it.', { tone: 'warn' }); }
  };
  const steps = shortcutActions();
  return h('div', { class: 'screen' },
    appbar({ title: 'Build the Shortcut', back: () => ctx.back('/setup/iphone') }),
    h('p', { class: 'body', text: `Open the Shortcuts app, tap +, name it “${SHORTCUT_NAME}” and add these actions in order.` }),
    h('div', { class: 'stack-sm' }, h('p', { class: 'meta', text: 'Your TV address' }),
      h('div', { class: 'row' }, h('code', { class: 'kbd-origin grow', text: origin }), iconBtn('copy', 'Copy address', copy))),
    h('ol', { class: 'steps panel', style: { paddingInlineStart: '40px' } }, steps.map((s) => h('li', null, h('strong', { text: s.title }), s.detail ? ` — ${s.detail.replace('{origin}', origin)}` : ''))),
    h('div', { class: 'panel note' }, icon('shield'),
      h('p', { text: 'The Shortcut only holds your TV address. It never stores a password, code or sign-in: this browser keeps that, and the TV still asks before anything plays if your phone is set to ask.' })),
    linkBtn('Test it: open the sender', '/cast', { kind: 'secondary', ico: 'link' }));
}

// ---------------------------------------------------------------- P02 (browser)
export function connectScreen(ctx) {
  const info = ctx.state.info;
  const open = info && info.pairing === 'available';
  const thisTv = info
    ? h('ul', { class: 'panel-list' }, h('li', null,
      link('/connect/code', { class: 'panel-row selected' },
        h('span', { class: 'lead mint' }, icon('tv')),
        h('span', { class: 'main' }, h('strong', { text: info.name }), h('span', { text: open ? 'Ready to pair' : 'Pairing is closed. On the TV choose Pair a phone.' })),
        h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))))
    : unreachable(ctx);

  const scanSheet = (e) => sheet({ title: 'Scan the TV code', opener: e.currentTarget, body: [
    h('ol', { class: 'steps' },
      h('li', null, 'On the TV, open Couchloom Cast and choose ', h('strong', { text: 'Pair a phone' }), '.'),
      h('li', null, 'Open your phone’s ', h('strong', { text: 'Camera' }), ' app and point it at the code.'),
      h('li', null, 'Tap the link that appears. It opens this page with the TV’s details.')),
    h('p', { class: 'sub', text: 'Web pages cannot use the camera to pair, so the Camera app does the scanning.' }),
  ] });

  const addrSheet = (e) => {
    const input = h('input', { id: 'tv-addr', type: 'url', inputmode: 'url', autocomplete: 'off', autocapitalize: 'off', spellcheck: false, placeholder: 'cast.example.net', 'aria-describedby': 'tv-addr-help' });
    const err = h('p', { class: 'field-error', role: 'alert', hidden: true });
    const s = sheet({ title: 'Enter TV address', opener: e.currentTarget, body: [
      h('div', { class: 'field' }, h('label', { for: 'tv-addr', text: 'TV address' }), h('div', { class: 'input-wrap' }, icon('globe', { cls: 'lead' }), input),
        h('p', { class: 'field-help', id: 'tv-addr-help', text: 'The address the TV shows under Settings › Connections › Browser access. It must use a trusted certificate (https).' }), err),
      btn('Open', { onClick: () => {
        const v = input.value.trim();
        let u = null;
        try { u = new URL(/^https?:\/\//i.test(v) ? v : `https://${v}`); } catch { u = null; }
        if (!u || u.protocol !== 'https:' || u.username || u.password || !u.hostname.includes('.')) {
          err.hidden = false; err.textContent = 'Enter an https address such as cast.example.net.'; input.focus(); return;
        }
        s.close();
        location.href = `${u.origin}/setup`;
      } }),
    ] });
    input.focus();
  };

  return h('div', { class: 'screen' },
    appbar({ title: 'Find a TV', back: () => ctx.back('/setup'), actions: [link('/help', { class: 'icon-btn', 'aria-label': 'Help' }, icon('help', { size: 26 }))] }),
    h('div', { class: 'stack' },
      h('h2', { class: 'h-l', style: { marginTop: '28px' }, text: 'Choose your TV' }),
      h('p', { class: 'body', text: 'A browser cannot search your Wi-Fi for TVs. This page belongs to the TV below; you can also use a code or another TV’s address.' })),
    h('section', { class: 'stack', 'aria-labelledby': 'this-tv' },
      h('div', { class: 'section-head' }, h('h3', { class: 'eyebrow', id: 'this-tv', text: 'This address' }),
        iconBtn('refresh', 'Check again', () => location.reload(), { cls: 'mint' })),
      thisTv),
    h('section', { class: 'stack loose', 'aria-labelledby': 'other-ways' },
      h('h3', { class: 'eyebrow muted', id: 'other-ways', text: 'Other ways to connect' }),
      h('ul', { class: 'panel-list' },
        h('li', null, h('button', { class: 'panel-row', type: 'button', onclick: scanSheet, 'aria-haspopup': 'dialog' },
          h('span', { class: 'lead' }, icon('scan')), h('span', { class: 'main' }, h('strong', { text: 'Scan the TV code' })), h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))),
        h('li', null, link('/connect/code', { class: 'panel-row' },
          h('span', { class: 'lead' }, icon('hash')), h('span', { class: 'main' }, h('strong', { text: 'Enter pairing code' })), h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))),
        h('li', null, h('button', { class: 'panel-row', type: 'button', onclick: addrSheet, 'aria-haspopup': 'dialog' },
          h('span', { class: 'lead' }, icon('globe')), h('span', { class: 'main' }, h('strong', { text: 'Enter TV address' })), h('span', { class: 'trail' }, icon('chevronRight', { cls: 'flip-rtl' })))))),
    h('div', { class: 'spacer' }),
    h('p', { class: 'info-line' }, icon('info'), h('span', { text: 'On your TV, open Couchloom Cast and select Pair a phone.' })));
}

// ---------------------------------------------------------------- code entry and /pair
function deviceNameField(ctx) {
  const input = h('input', { id: 'dev-name', type: 'text', maxlength: '40', autocomplete: 'off', value: localStorage.getItem('couchloom.devname') || defaultDeviceName(ctx.state.platform), 'aria-describedby': 'dev-name-help' });
  return { input, el: h('div', { class: 'field' }, h('label', { for: 'dev-name', text: 'Name this phone' }),
    h('div', { class: 'input-wrap' }, icon('phone', { cls: 'lead' }), input),
    h('p', { class: 'field-help', id: 'dev-name-help', text: 'The TV shows this name when it asks for approval.' })) };
}

export function formatCode(raw) {
  const clean = String(raw || '').toUpperCase().replace(/[^0-9A-Z]/g, '').split('').filter((c) => CODE_CHARS.includes(c)).join('').slice(0, 8);
  return clean.length > 4 ? `${clean.slice(0, 4)}-${clean.slice(4)}` : clean;
}

export function codeScreen(ctx) {
  const info = ctx.state.info;
  const code = h('input', { id: 'pair-code', type: 'text', inputmode: 'text', autocomplete: 'one-time-code', autocapitalize: 'characters', spellcheck: false, maxlength: '9', placeholder: 'XXXX-XXXX', 'aria-describedby': 'pair-code-help' });
  code.addEventListener('input', () => { const pos = code.value.length; code.value = formatCode(code.value); code.setSelectionRange(pos + 1, pos + 1); });
  const name = deviceNameField(ctx);
  const err = h('p', { class: 'field-error', role: 'alert', hidden: true });
  const submit = btn('Pair', { onClick: go });
  async function go() {
    const v = code.value.replace('-', '');
    if (v.length !== 8) { err.hidden = false; err.textContent = 'The code has 8 letters and numbers, like 7KQ4-MXD2.'; code.focus(); return; }
    await startPairing(ctx, { code: formatCode(v) }, name.input.value, submit, err);
  }
  return h('div', { class: 'screen' },
    appbar({ title: 'Enter pairing code', back: () => ctx.back('/connect') }),
    h('p', { class: 'body' }, 'Pairing with ', h('strong', { text: info ? info.name : 'this TV' }), ` at ${location.host}. The code only works for this TV.`),
    h('div', { class: 'field' }, h('label', { for: 'pair-code', text: 'Code on the TV' }),
      h('div', { class: 'input-wrap code' }, icon('hash', { cls: 'lead' }), code),
      h('p', { class: 'field-help', id: 'pair-code-help', text: 'On the TV: Couchloom Cast › Pair a phone. A code lasts 5 minutes.' }), err),
    name.el,
    h('div', { class: 'bottom-actions' }, submit));
}

export function pairScreen(ctx) {
  const offer = ctx.state.pairOffer;
  const info = ctx.state.info;
  const err = ctx.startOpts && ctx.startOpts.handoffError;
  if (!offer || err) {
    return h('div', { class: 'screen' },
      appbar({ title: 'Pair a phone', close: () => ctx.nav('/setup', { replace: true }) }),
      h('div', { class: 'halo warn' }, icon('info', { size: 40 })),
      h('h2', { class: 'h-m center', text: 'Scan a fresh code' }),
      h('p', { class: 'body center', text: err ? 'That code link is damaged, expired or from a different version. On the TV, open Pair a phone and scan the new code.' : 'Open Pair a phone on the TV and scan its code, or type the code instead.' }),
      h('div', { class: 'bottom-actions' }, linkBtn('Enter pairing code', '/connect/code', { kind: 'primary', ico: 'hash' })));
  }
  if (info && (offer.tv_id !== String(info.tv_id).toLowerCase() || (offer.pin && info.pin && offer.pin !== info.pin))) {
    return h('div', { class: 'screen' },
      appbar({ title: 'Pair a phone', close: () => ctx.nav('/setup', { replace: true }) }),
      h('div', { class: 'halo warn' }, icon('info', { size: 40 })),
      h('h2', { class: 'h-m center', text: 'This code is for a different TV' }),
      h('p', { class: 'body center', text: `This address belongs to ${info.name}, but the code came from another TV or the TV’s identity changed. Nothing was sent. Open the address shown on the TV you want, or ask its owner to re-pair.` }));
  }
  const name = deviceNameField(ctx);
  const e = h('p', { class: 'field-error', role: 'alert', hidden: true });
  const submit = btn('Pair this browser', { onClick: () => startPairing(ctx, { offer: offer.offer }, name.input.value, submit, e) });
  return h('div', { class: 'screen' },
    appbar({ title: 'Pair a phone', close: () => ctx.back('/setup') }),
    pendingNotice(ctx),
    h('div', { class: 'halo', style: { marginTop: '28px' } }, icon('devices', { size: 40 })),
    h('p', { class: 'h-l center', text: info ? info.name : 'Your TV' }),
    h('p', { class: 'body center', text: 'Pair this browser to cast and use the remote. Someone at the TV approves it once.' }),
    name.el, e,
    h('div', { class: 'bottom-actions' }, submit));
}

let pairing = null; // { pairing_id, confirm_code, expires_at, device_name }

async function startPairing(ctx, input, deviceName, button, err) {
  const name = (deviceName || '').trim().slice(0, 40) || defaultDeviceName(ctx.state.platform);
  try { localStorage.setItem('couchloom.devname', name); } catch { /* */ }
  button.disabled = true;
  err.hidden = true;
  try {
    const nonce = crypto.randomUUID();
    const res = await ctx.api.post('/api/v1/pair/start', { device_name: name, platform: ctx.state.platform.pairPlatform, ...input, client_nonce: nonce }, { noSession: true });
    pairing = { ...res, device_name: name };
    ctx.state.pairOffer = null; // one use
    ctx.nav('/pair/wait');
  } catch (e) {
    err.hidden = false;
    err.textContent = e.code === 'rate_limited' ? 'Too many tries. Wait a minute, then show a new code on the TV.'
      : e.code === 'expired' || e.code === 'not_found' ? 'That code has expired or was already used. Show a new code on the TV.'
        : e.code === 'forbidden' || e.code === 'invalid_request' ? 'That code is not right for this TV. Check it and try again.'
          : errorMessage(e);
    button.disabled = false;
  }
}

// ---------------------------------------------------------------- P04
export function pairWaitScreen(ctx) {
  if (!pairing) { queueMicrotask(() => ctx.nav('/connect', { replace: true })); return h('div', { class: 'screen' }); }
  const p = pairing;
  const tv = ctx.tvName();
  const timer = h('span', { class: 'num' });
  const status = h('p', { class: 'body center', role: 'status', 'aria-live': 'polite' });
  status.append(`Approve ${p.device_name} on ${tv}. Make sure both screens show this code.`);
  const ctrl = new AbortController();
  let done = false;
  ctx.onCleanup(() => { ctrl.abort(); clearInterval(tick); });

  const exp = Date.parse(p.expires_at);
  const tick = setInterval(update, 1000);
  function update() {
    const left = Math.max(0, Math.round((exp - Date.now()) / 1000));
    timer.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
    if (left === 0) clearInterval(tick);
  }
  update();

  const cancel = btn('Cancel pairing', { kind: 'secondary', onClick: async () => {
    done = true; ctrl.abort();
    try { await ctx.api.post(`/api/v1/pair/${encodeURIComponent(p.pairing_id)}/cancel`, {}, { noSession: true }); } catch { /* expired anyway */ }
    pairing = null;
    ctx.toast('Pairing canceled');
    ctx.back('/setup');
  } });

  const codeEl = h('p', { class: 'code-box', 'aria-label': `Code ${p.confirm_code.split('').join(' ')}`, text: p.confirm_code });
  const screen = h('div', { class: 'screen' },
    appbar({ title: 'Pair a phone', close: () => cancel.click() }),
    h('div', { class: 'halo', style: { marginTop: '52px' } }, icon('devices', { size: 40 })),
    h('h2', { class: 'h-l center', text: 'Check your TV' }),
    status,
    codeEl,
    h('p', { class: 'center mint', style: { display: 'flex', gap: '8px', justifyContent: 'center', alignItems: 'center' } }, icon('clock', { size: 20 }), h('span', null, 'Expires in ', timer)),
    h('div', { class: 'bottom-actions' }, cancel));

  (async function poll() {
    while (!done) {
      let r;
      try {
        r = await ctx.api.get(`/api/v1/pair/${encodeURIComponent(p.pairing_id)}`, { timeout: 30000, signal: ctrl.signal });
      } catch (e) {
        if (e.code === 'aborted') return;
        if (e.code === 'not_found' || e.code === 'expired') r = { state: 'expired' };
        else { await new Promise((res) => setTimeout(res, 2000)); continue; }
      }
      if (!r || r.state === 'pending') continue;
      done = true;
      clearInterval(tick);
      pairing = null;
      if (r.state === 'approved') {
        await ctx.refreshSession().catch(() => null);
        rememberTv(ctx.state.info);
        ctx.announce(`Paired with ${tv}`);
        const pend = ctx.state.pending;
        ctx.nav(pend && pend.url ? '/preview' : '/', { replace: true });
        return;
      }
      const msg = { declined: `${tv} declined this phone. Nothing was paired.`, expired: 'The code expired before it was approved. Show a new code on the TV.', canceled: 'Pairing was canceled.' }[r.state] || 'Pairing did not finish.';
      screen.querySelector('.code-box').remove();
      status.textContent = msg;
      cancel.replaceWith(linkBtn('Try again', '/connect', { kind: 'primary', ico: 'refresh' }));
      return;
    }
  })();
  return screen;
}

// ---------------------------------------------------------------- help
export function helpScreen(ctx) {
  const q = (title, text) => h('details', { class: 'panel' }, h('summary', { class: 'h-s', style: { cursor: 'pointer', minHeight: '28px' }, text: title }), h('p', { class: 'sub', style: { marginTop: '10px' }, text }));
  return h('div', { class: 'screen' },
    appbar({ title: 'Help', back: () => ctx.back('/') }),
    q('Why do I pair this browser?', 'Pairing tells the TV it is you. Someone at the TV approves it once. The sign-in stays in this browser; it is never put in a link, a Shortcut or the clipboard.'),
    q('The Home Screen app asks me to pair again', 'On iPhone, an app added to the Home Screen keeps its own storage, separate from Safari. Pair it once; you can remove the old Safari pairing from the TV’s Phone permissions.'),
    q('Can this page find TVs on my network?', 'No. Browsers cannot search the local network. Use the code on the TV, scan it with the Camera app or type the TV’s address.'),
    q('Does it keep running in the background?', 'No. Casts keep playing on the TV when you lock your phone or close this page. The page reconnects when you come back.'),
    q('Is anything stored on this phone?', 'Only the app itself, so it opens without a connection, plus your list of TV addresses. Pictures, history and the queue always come fresh from the TV.'),
    q('Share from any app on iPhone', 'Install the Cast to Couchloom Shortcut. iPhone web apps cannot appear in the Share sheet by themselves.'),
    linkBtn('Phone setup & shortcuts', '/setup/iphone', { kind: 'secondary', ico: 'book' }));
}

export function notFoundScreen(ctx) {
  return h('div', { class: 'screen' },
    appbar({ title: 'Not found', back: () => ctx.back('/') }),
    h('p', { class: 'body', text: 'This page does not exist in Couchloom Cast.' }),
    linkBtn('Go home', '/', { kind: 'primary', ico: 'home' }));
}
