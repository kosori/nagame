/**
 * Service-worker cache rules (#15) — single source of truth.
 *
 * The hand-rolled SW (`public/sw.js`) is a static file Vite copies
 * verbatim, so the build plugin injects `SW_DENIED_PREFIXES` and the
 * precache list into its marker blocks (see vite.config.ts). The unit
 * test pins the shipped literals to these constants, so the two can
 * never drift. Rule: shell only — API/media/auth traffic is NEVER
 * cached or intercepted, so `swDecision` is the whole policy.
 */

/** Shell cache name; bump to invalidate every cached shell asset. */
export const SW_CACHE_VERSION = 'nagame-shell-v2';

/**
 * Path prefixes the SW must never cache or intercept (non-navigations).
 * `'/api/'` is kept (#19) though no API route uses an `/api` prefix:
 * bypass-by-default is harmless there, and dropping it gains nothing.
 */
export const SW_DENIED_PREFIXES: readonly string[] = [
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
];

/**
 * True when a navigation response may be cached as the shell: only
 * HTML documents. A denied-prefix SPA route (e.g. /items/<id>) still
 * qualifies — Caddy serves the HTML shell there — while JSON/API
 * responses never poison the INDEX_URL cache entry.
 */
export function shouldCacheNavigationResponse(
	contentType: string | null | undefined
): boolean {
	return (contentType ?? '').includes('text/html');
}

/** What the SW does with one same-origin GET request. */
export type SwDecision = 'bypass' | 'navigate' | 'static' | 'other';

/** True when the pathname is on the never-cache denylist. */
export function isSwDeniedPath(pathname: string): boolean {
	return SW_DENIED_PREFIXES.some((prefix) => pathname.startsWith(prefix));
}

const STATIC_PREFIXES = ['/assets/'];
const STATIC_SUFFIXES = [
	'.js',
	'.css',
	'.webmanifest',
	'.png',
	'.svg',
	'.ico',
	'.woff2',
];

/** True for same-origin app-shell assets (hashed bundles, icons, manifest). */
export function isStaticAssetPath(pathname: string): boolean {
	if (pathname === '/sw.js' || pathname === '/index.html' || pathname === '/') {
		return true;
	}
	if (STATIC_PREFIXES.some((prefix) => pathname.startsWith(prefix))) {
		return true;
	}
	return STATIC_SUFFIXES.some((suffix) => pathname.endsWith(suffix));
}

/**
 * SW fetch policy for one request: navigations are network-first with
 * the cached shell as offline fallback; static shell assets are
 * cache-first; denied API/media/auth paths bypass interception entirely
 * (the browser network stack handles them, nothing is ever stored).
 */
export function swDecision(pathname: string, mode: string): SwDecision {
	if (mode === 'navigate') {
		return 'navigate';
	}
	if (isSwDeniedPath(pathname)) {
		return 'bypass';
	}
	if (isStaticAssetPath(pathname)) {
		return 'static';
	}
	return 'other';
}

const PRECACHE_SUFFIXES = [
	'.js',
	'.css',
	'.html',
	'.webmanifest',
	'.png',
	'.svg',
	'.ico',
];

/** Build-time precache list from dist filenames: shell files only, never sw.js. */
export function precacheUrlsForFiles(files: readonly string[]): string[] {
	const urls = new Set<string>(['/index.html']);
	for (const file of files) {
		const normalized = file.replace(/\\/gu, '/').replace(/^\.\//u, '');
		if (normalized === 'sw.js' || normalized.endsWith('.map')) {
			continue;
		}
		if (!PRECACHE_SUFFIXES.some((suffix) => normalized.endsWith(suffix))) {
			continue;
		}
		urls.add(`/${normalized.replace(/^\//u, '')}`);
	}
	return [...urls].sort();
}

const PRECACHE_MARKER =
	/(?<start>\/\*__PRECACHE_START__\*\/)[\s\S]*?(?<end>\/\*__PRECACHE_END__\*\/)/u;
const DENIED_MARKER =
	/(?<start>\/\*__DENIED_START__\*\/)[\s\S]*?(?<end>\/\*__DENIED_END__\*\/)/u;

/** Inject precache URLs + denied prefixes into the sw.js marker blocks. */
export function injectSwMarkers(
	source: string,
	precacheUrls: readonly string[],
	deniedPrefixes: readonly string[]
): string {
	const precache = JSON.stringify(precacheUrls);
	const denied = JSON.stringify(deniedPrefixes);
	return source
		.replace(PRECACHE_MARKER, `$1 const PRECACHE_URLS = ${precache}; $2`)
		.replace(DENIED_MARKER, `$1 const DENIED_PREFIXES = ${denied}; $2`);
}
