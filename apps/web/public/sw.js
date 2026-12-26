/*
 * nagame service worker (#15) — hand-rolled on purpose.
 *
 * vite-plugin-pwa/workbox would pull a build-time generator just to
 * precache hashed bundles; the shell-only policy here is ~80 auditable
 * lines with one explicit rule: NEVER cache or intercept API/media/
 * auth traffic. The Vite plugin injects the precache list + denylist
 * into the marker blocks below from src/lib/sw-rules.ts (single
 * source of truth, pinned by unit tests).
 *
 * Update flow: a new SW installs to `waiting` and stays there — the
 * app prompts the user and only then posts SKIP_WAITING (never
 * auto-reload, and never while an import is in flight; see pwa.ts).
 */

/*__PRECACHE_START__*/ const PRECACHE_URLS = [
	'/index.html',
]; /*__PRECACHE_END__*/
/*__DENIED_START__*/ const DENIED_PREFIXES = [
	'/api/',
	'/media/',
	'/auth/',
	'/search',
	'/jobs',
	'/imports',
	'/trash',
	'/smart-folders',
	'/folders',
	'/tags',
	'/items/',
	'/healthz',
	'/readyz',
	'/diskz',
	'/s/',
]; /*__DENIED_END__*/

const CACHE_NAME = 'nagame-shell-v3';
const INDEX_URL = '/index.html';

self.addEventListener('install', (event) => {
	event.waitUntil(
		caches
			.open(CACHE_NAME)
			.then((cache) => cache.addAll(PRECACHE_URLS))
			// A failed precache must not kill the SW; runtime caching
			// still fills the shell on first load.
			.catch(() => undefined)
	);
});

self.addEventListener('activate', (event) => {
	event.waitUntil(
		caches
			.keys()
			.then((keys) =>
				Promise.all(
					keys
						.filter((key) => key !== CACHE_NAME)
						.map((key) => caches.delete(key))
				)
			)
			.then(() => self.clients.claim())
	);
});

self.addEventListener('message', (event) => {
	if (event.data && event.data.type === 'SKIP_WAITING') {
		self.skipWaiting();
	}
});

function isDenied(pathname) {
	return DENIED_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

function isStaticAsset(pathname) {
	if (pathname === '/sw.js' || pathname === INDEX_URL || pathname === '/') {
		return true;
	}
	if (pathname.startsWith('/assets/')) {
		return true;
	}
	return ['.js', '.css', '.webmanifest', '.png', '.svg', '.ico', '.woff2'].some(
		(suffix) => pathname.endsWith(suffix)
	);
}

/** Navigation handler: network-first, `/index.html` cache offline. */
async function handleNavigate(event) {
	try {
		const response = await fetch(event.request);
		// Cache only HTML shells: a non-HTML document response (or an
		// API JSON body) must never poison the INDEX_URL cache entry.
		if (
			response.ok &&
			(response.headers.get('content-type') || '').includes('text/html')
		) {
			const cache = await caches.open(CACHE_NAME);
			event.waitUntil(cache.put(INDEX_URL, response.clone()));
		}
		return response;
	} catch {
		return caches.match(INDEX_URL);
	}
}

/** Static handler: cache-first, network revalidates in the background. */
async function handleStatic(event) {
	const cached = await caches.match(event.request);
	const network = (async () => {
		try {
			const response = await fetch(event.request);
			if (response.ok) {
				const cache = await caches.open(CACHE_NAME);
				event.waitUntil(cache.put(event.request, response.clone()));
			}
			return response;
		} catch {
			return cached;
		}
	})();
	return cached || network;
}

self.addEventListener('fetch', (event) => {
	const { request } = event;
	if (request.method !== 'GET') {
		return;
	}
	const url = new URL(request.url);
	if (url.origin !== self.location.origin) {
		return;
	}

	// Navigations: network-first, cached shell (`/index.html`) offline.
	if (request.mode === 'navigate') {
		event.respondWith(handleNavigate(event));
		return;
	}

	// Denylist: API/media/auth and every other data prefix bypass the
	// SW entirely — never intercepted, never written to any cache.
	if (isDenied(url.pathname)) {
		return;
	}

	// Static shell assets: cache-first with background revalidation.
	if (isStaticAsset(url.pathname)) {
		event.respondWith(handleStatic(event));
	}
});
