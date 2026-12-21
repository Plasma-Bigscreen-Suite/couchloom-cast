import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseFragmentParams, interpretHandoff, captureHandoff, MAX_FRAGMENT_LENGTH } from '../../src/js/core/fragment.js';

const TV = '4f1c9a62-0d5e-4b8e-9a3c-7e2b1d6f0a91';
const PIN = 'q8Jm2bW7xK1nV4cR9tY6uP3sL0aZ5dF8gH2jE7kM1oQ';
const OFFER = 'Xy7Qp2Lm9Rt4Vb6N';

test('parse: empty, bounds, key shape and duplicates', () => {
  assert.deepEqual([...parseFragmentParams('#')], []);
  assert.equal(parseFragmentParams('#' + 'u='.padEnd(MAX_FRAGMENT_LENGTH + 4, 'a')), null);
  assert.equal(parseFragmentParams('#a=1&b=2&c=3&d=4&e=5&f=6&g=7&h=8&i=9'), null, 'more than 8 keys');
  assert.equal(parseFragmentParams('#U=1'), null, 'upper-case key');
  assert.equal(parseFragmentParams('#toolongkey=1'), null);
  assert.equal(parseFragmentParams('#u=1&u=2'), null, 'duplicate key');
  assert.equal(parseFragmentParams('#u=%E0%A4%A'), null, 'malformed escape');
  assert.equal(parseFragmentParams(42), null);
});

test('parse: "+" is not a space', () => {
  const p = parseFragmentParams('#u=https%3A%2F%2Fexample.com%2Fa%2Bb%3Fq%3Dx+y');
  assert.equal(p.get('u'), 'https://example.com/a+b?q=x+y');
});

test('cast: direct link, queue hint and timestamp kept', () => {
  const r = interpretHandoff('/cast', '#u=' + encodeURIComponent('https://youtu.be/ALPINELIGHT?t=734') + '&a=queue');
  assert.deepEqual(r, { kind: 'cast', url: 'https://youtu.be/ALPINELIGHT?t=734', action: 'queue' });
  assert.equal(interpretHandoff('/cast/', '#u=' + encodeURIComponent('https://a.example/x')).url, 'https://a.example/x');
  assert.equal(interpretHandoff('/cast', '#u=x&a=play').action, null, 'unknown action ignored');
});

test('cast: link inside shared text, several links, none, refused schemes', () => {
  const one = interpretHandoff('/cast', '#u=' + encodeURIComponent('Watch this (https://youtu.be/COAST)!'));
  assert.equal(one.url, 'https://youtu.be/COAST');
  const many = interpretHandoff('/cast', '#u=' + encodeURIComponent('https://a.example/1 and https://b.example/2'));
  assert.equal(many.url, null);
  assert.deepEqual(many.choices, ['https://a.example/1', 'https://b.example/2']);
  assert.equal(interpretHandoff('/cast', '#u=hello').error, 'no_link');
  assert.equal(interpretHandoff('/cast', '#u=' + encodeURIComponent('javascript:alert(1)')).url, null);
  assert.equal(interpretHandoff('/cast', '#u=' + encodeURIComponent('https://user:pw@example.com/')).url, null);
  assert.equal(interpretHandoff('/cast', '#u=' + 'a'.repeat(7000)).error, 'too_long');
  assert.deepEqual(interpretHandoff('/cast', ''), { kind: 'cast', url: null });
});

test('pair: validates version, tv id, pin and offer shapes', () => {
  const ok = interpretHandoff('/pair', `#v=1&tv=${TV.toUpperCase()}&pin=${PIN}&o=${OFFER}`);
  assert.deepEqual(ok, { kind: 'pair', offer: { tv_id: TV, pin: PIN, offer: OFFER } });
  assert.equal(interpretHandoff('/pair', `#v=2&tv=${TV}&o=${OFFER}`).error, 'version');
  assert.equal(interpretHandoff('/pair', `#v=1&tv=nope&o=${OFFER}`).error, 'invalid');
  assert.equal(interpretHandoff('/pair', `#v=1&tv=${TV}&o=short`).error, 'invalid');
  assert.equal(interpretHandoff('/pair', `#v=1&tv=${TV}&pin=tooShort&o=${OFFER}`).error, 'invalid');
  assert.equal(interpretHandoff('/pair', `#v=1&tv=${TV}&o=${OFFER}`).offer.pin, null);
});

test('guest: invite token shape', () => {
  assert.deepEqual(interpretHandoff('/g', '#i=Inv1te_Token-0123'), { kind: 'guest', invite: 'Inv1te_Token-0123' });
  assert.equal(interpretHandoff('/g', '#i=bad!token').error, 'invalid');
  assert.equal(interpretHandoff('/g', '#x=1').error, 'invalid');
  assert.deepEqual(interpretHandoff('/queue', '#u=x'), { kind: 'none' });
});

test('capture: fragment is stripped with replaceState before anything else', () => {
  const calls = [];
  const loc = { pathname: '/cast', search: '?src=sc', hash: '#u=' + encodeURIComponent('https://youtu.be/ALPINELIGHT') };
  const hist = { state: { k: 1 }, replaceState: (...a) => calls.push(a) };
  const r = captureHandoff(loc, hist);
  assert.deepEqual(calls, [[{ k: 1 }, '', '/cast?src=sc']]);
  assert.equal(r.url, 'https://youtu.be/ALPINELIGHT');
  const none = [];
  captureHandoff({ pathname: '/', search: '', hash: '' }, { replaceState: (...a) => none.push(a) });
  assert.equal(none.length, 0, 'no history write without a fragment');
});

test('capture: a malformed fragment is still removed', () => {
  const calls = [];
  const r = captureHandoff({ pathname: '/g', search: '', hash: '#i=%%%' }, { state: null, replaceState: (...a) => calls.push(a) });
  assert.equal(calls.length, 1);
  assert.equal(r.error, 'invalid');
});
