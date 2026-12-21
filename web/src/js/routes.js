// Route table. `tab` shows the bottom bar with that destination active; focused tasks have none.
// `auth`: 'device' needs a paired browser, 'signed' a device or a guest, absent means public.
import * as setup from './screens/setup.js';
import * as cast from './screens/cast.js';
import * as control from './screens/control.js';
import * as more from './screens/more.js';
import * as photos from './screens/photos.js';
import * as guest from './screens/guest.js';

const r = (path, id, screen, extra = {}) => ({ pattern: new RegExp(`^${path}$`), id, screen, ...extra });

export const routes = [
  r('/', 'home', cast.homeScreen, { tab: 'home', title: 'Home', auth: 'device' }),
  r('/setup', 'setup', setup.setupScreen, { title: 'Set up' }),
  r('/setup/iphone', 'iphone', setup.iphoneScreen, { title: 'iPhone setup' }),
  r('/setup/iphone/shortcut', 'shortcut-guide', setup.shortcutGuideScreen, { title: 'Build the Shortcut' }),
  r('/connect', 'connect', setup.connectScreen, { title: 'Find a TV' }),
  r('/connect/code', 'code', setup.codeScreen, { title: 'Enter pairing code' }),
  r('/pair', 'pair', setup.pairScreen, { title: 'Pair a phone' }),
  r('/pair/wait', 'pair-wait', setup.pairWaitScreen, { title: 'Check your TV' }),
  r('/help', 'help', setup.helpScreen, { title: 'Help' }),
  r('/cast', 'cast', cast.castScreen, { title: 'Send a link', auth: 'device' }),
  r('/preview', 'preview', cast.previewScreen, { title: 'Preview', auth: 'signed' }),
  r('/open-with', 'open-with', cast.openWithScreen, { title: 'Open with', auth: 'device' }),
  r('/sent/(?<id>[0-9a-fA-F-]{36})', 'sent', cast.sentScreen, { title: 'Your cast', auth: 'device' }),
  r('/offline', 'offline', cast.offlineScreen, { title: 'Connection lost', auth: 'signed' }),
  r('/remote', 'remote', control.remoteScreen, { tab: 'remote', title: 'Remote', auth: 'device' }),
  r('/now', 'now', control.nowScreen, { title: 'Now playing', auth: 'device' }),
  r('/queue', 'queue', control.queueScreen, { tab: 'queue', title: 'Shared queue', auth: 'device' }),
  r('/more', 'more', more.moreScreen, { tab: 'more', title: 'More', auth: 'device' }),
  r('/history', 'history', more.historyScreen, { title: 'Cast history', auth: 'device' }),
  r('/tvs', 'tvs', more.tvsScreen, { title: 'Your TVs', auth: 'device' }),
  r('/tvs/players', 'players', more.playersScreen, { title: 'Default players', auth: 'device' }),
  r('/mirror', 'mirror', more.mirrorScreen, { title: 'Mirror screen' }),
  r('/photos', 'albums', photos.albumsScreen, { title: 'Immich albums', auth: 'device' }),
  r('/photos/now', 'photo-controls', photos.photoControlsScreen, { title: 'Photos on TV', auth: 'device' }),
  r('/photos/(?<album>[A-Za-z0-9_.~-]{1,128})', 'picker', photos.pickerScreen, { title: 'Choose photos', auth: 'device' }),
  r('/file', 'file', photos.fileScreen, { title: 'Send a file', auth: 'device' }),
  r('/g', 'guest', guest.guestScreen, { title: 'Guest' }),
  r('/g/request/(?<id>[0-9a-fA-F-]{36})', 'guest-request', guest.guestRequestScreen, { title: 'Your request', auth: 'signed' }),
  { pattern: /^$/, id: 'notfound', screen: setup.notFoundScreen, title: 'Not found' },
];

/** Paths the receiver must answer with index.html (single-page app fallback). */
export const APP_PATHS = ['/', '/setup', '/setup/iphone', '/setup/iphone/shortcut', '/connect', '/connect/code', '/pair', '/pair/wait', '/help',
  '/cast', '/preview', '/open-with', '/sent/*', '/offline', '/remote', '/now', '/queue', '/more', '/history', '/tvs', '/tvs/players',
  '/mirror', '/photos', '/photos/*', '/file', '/g', '/g/request/*'];
