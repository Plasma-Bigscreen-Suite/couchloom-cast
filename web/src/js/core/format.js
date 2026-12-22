// Display helpers. Wire values are seconds and UTC ISO 8601 instants.

export function clock(seconds) {
  if (seconds == null || !isFinite(seconds) || seconds < 0) return '';
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  const pad = (n) => String(n).padStart(2, '0');
  return h ? `${h}:${pad(m)}:${pad(r)}` : `${m}:${pad(r)}`;
}

/** Spoken form for screen readers: "12 minutes 14 seconds". */
export function spokenDuration(seconds) {
  if (seconds == null || !isFinite(seconds)) return 'unknown length';
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = s % 60;
  const parts = [];
  if (h) parts.push(`${h} hour${h === 1 ? '' : 's'}`);
  if (m) parts.push(`${m} minute${m === 1 ? '' : 's'}`);
  if (r || !parts.length) parts.push(`${r} second${r === 1 ? '' : 's'}`);
  return parts.join(' ');
}

/** Current position from position, position_at and rate (the receiver does not stream it). */
export function livePosition(np, nowMs = Date.now()) {
  if (!np || np.position == null) return null;
  const at = np.position_at ? Date.parse(np.position_at) : NaN;
  const rate = typeof np.rate === 'number' ? np.rate : 0;
  let p = np.position;
  // Only a playing item moves, even if a paused item still reports its last rate.
  if (isFinite(at) && rate && (np.status == null || np.status === 'playing')) p += ((nowMs - at) / 1000) * rate;
  if (np.duration) p = Math.min(p, np.duration);
  return Math.max(0, p);
}

export function bytes(n) {
  if (n == null || !isFinite(n)) return '';
  if (n < 1024) return `${n} B`;
  const units = ['KB', 'MB', 'GB'];
  let v = n / 1024, i = 0;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v >= 10 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

export function timeOfDay(iso, locale) {
  const d = new Date(iso);
  if (isNaN(d)) return '';
  return d.toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' });
}

/** "Today", "Yesterday" or a date, for grouping history. */
export function dayLabel(iso, nowMs = Date.now(), locale) {
  const d = new Date(iso);
  if (isNaN(d)) return '';
  const start = (t) => { const x = new Date(t); x.setHours(0, 0, 0, 0); return x.getTime(); };
  const diff = Math.round((start(nowMs) - start(d.getTime())) / 86400000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  return d.toLocaleDateString(locale, { weekday: 'long', month: 'short', day: 'numeric' });
}

export function relativeDay(iso, nowMs = Date.now()) {
  const l = dayLabel(iso, nowMs);
  return l === 'Today' ? timeOfDay(iso) : l;
}

/** Only receiver-served artwork paths are ever shown. */
export function safeArt(path) {
  return typeof path === 'string' && path.startsWith('/api/v1/art/') && !path.includes('..') ? path : null;
}

export function mediaKind(type) {
  if (!type) return 'other';
  if (type.startsWith('music_')) return 'music';
  if (type.startsWith('youtube_') || type === 'stream' || type === 'file') return 'video';
  if (type === 'movie' || type === 'series' || type === 'episode') return 'film';
  if (type.startsWith('immich_')) return 'photos';
  if (type === 'mirror') return 'mirror';
  return 'other';
}

export function firstName(name) {
  return (name || '').split(/\s+/)[0] || '';
}
