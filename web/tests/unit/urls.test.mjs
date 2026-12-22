import { test } from 'node:test';
import assert from 'node:assert/strict';
import { normalizeUrl, extractUrls, displayUrl, MAX_URLS, MAX_URL_LENGTH } from '../../src/js/core/urls.js';

test('normalizeUrl accepts http(s) and bare www, keeps query and fragment', () => {
  assert.equal(normalizeUrl('  https://youtu.be/ALPINELIGHT?t=734 '), 'https://youtu.be/ALPINELIGHT?t=734');
  assert.equal(normalizeUrl('www.example.com/a?start=90#x'), 'https://www.example.com/a?start=90#x');
  assert.equal(normalizeUrl('http://nas.local:8096/web'), 'http://nas.local:8096/web');
  assert.equal(normalizeUrl('http://[::1]/'), 'http://[::1]/');
});

test('normalizeUrl refuses other schemes, credentials, dotless hosts and oversize', () => {
  for (const bad of ['javascript:alert(1)', 'data:text/html,x', 'file:///etc/passwd', 'ftp://a.example/', 'https://u:p@a.example/', 'https://youtube', '', 'not a link', null, 42]) {
    assert.equal(normalizeUrl(bad), null, String(bad));
  }
  assert.equal(normalizeUrl('https://a.example/' + 'x'.repeat(MAX_URL_LENGTH)), null);
});

test('extractUrls trims punctuation, keeps balanced parentheses, dedupes, bounds', () => {
  assert.deepEqual(extractUrls('See https://a.example/x. And (https://b.example/y)!'), ['https://a.example/x', 'https://b.example/y']);
  assert.deepEqual(extractUrls('https://en.wikipedia.org/wiki/Fog_(film), ok'), ['https://en.wikipedia.org/wiki/Fog_(film)']);
  assert.deepEqual(extractUrls('https://a.example/1 https://a.example/1 www.b.example'), ['https://a.example/1', 'https://www.b.example/']);
  assert.deepEqual(extractUrls('“https://a.example/q”'), ['https://a.example/q']);
  const many = Array.from({ length: 30 }, (_, i) => `https://h${i}.example/`).join(' ');
  assert.equal(extractUrls(many).length, MAX_URLS);
  assert.deepEqual(extractUrls(null), []);
});

test('displayUrl shortens long links and keeps the timestamp hint', () => {
  assert.equal(displayUrl('https://youtu.be/ALPINELIGHT?t=734'), 'youtu.be/ALPINELIGHT?t=734');
  assert.equal(displayUrl('https://www.youtube.com/watch?v=AAAAAAAAAAAAAAAAAAAA&t=734'), 'youtube.com/…?t=734');
});
