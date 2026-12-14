import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import {
	injectSwMarkers,
	precacheUrlsForFiles,
	SW_CACHE_VERSION,
	SW_DENIED_PREFIXES,
	shouldCacheNavigationResponse,
	swDecision,
} from './sw-rules';

describe('swDecision', () => {
	it('never caches API/media/auth traffic (explicit denylist)', () => {
		expect(swDecision('/api/items', 'cors')).toBe('bypass');
		expect(swDecision('/media/items/abc/thumb256', 'cors')).toBe('bypass');
		expect(swDecision('/auth/me', 'cors')).toBe('bypass');
		expect(swDecision('/auth/login', 'cors')).toBe('bypass');
		expect(swDecision('/search', 'cors')).toBe('bypass');
		expect(swDecision('/jobs/status', 'cors')).toBe('bypass');
		expect(swDecision('/imports/upload', 'cors')).toBe('bypass');
		expect(swDecision('/items/abc', 'cors')).toBe('bypass');
	});

	it('serves navigations network-first with the cached shell fallback', () => {
		expect(swDecision('/', 'navigate')).toBe('navigate');
		expect(swDecision('/items/abc', 'navigate')).toBe('navigate');
		expect(swDecision('/login', 'navigate')).toBe('navigate');
	});

	it('cache-first only same-origin static shell assets', () => {
		expect(swDecision('/assets/index-abc.js', 'cors')).toBe('static');
		expect(swDecision('/assets/index-abc.css', 'cors')).toBe('static');
		expect(swDecision('/manifest.webmanifest', 'cors')).toBe('static');
		expect(swDecision('/icons/icon-192.png', 'cors')).toBe('static');
		expect(swDecision('/sw.js', 'cors')).toBe('static');
	});

	it('bypasses cross-document opaque and unknown paths', () => {
		expect(swDecision('/some/unknown/path', 'cors')).toBe('other');
	});
});

describe('precacheUrlsForFiles', () => {
	it('precaches shell files only, never the SW itself', () => {
		const urls = precacheUrlsForFiles([
			'index.html',
			'sw.js',
			'manifest.webmanifest',
			'icons/icon-192.png',
			'assets/index-abc.js',
			'assets/index-def.css',
			'assets/chunk.js.map',
			'favicon.ico',
		]);
		expect(urls).toContain('/index.html');
		expect(urls).toContain('/manifest.webmanifest');
		expect(urls).toContain('/icons/icon-192.png');
		expect(urls).toContain('/assets/index-abc.js');
		expect(urls).not.toContain('/sw.js');
		expect(urls).not.toContain('/assets/chunk.js.map');
	});
});

describe('public/sw.js stays in sync with sw-rules', () => {
	const source = readFileSync(
		new URL('../../public/sw.js', import.meta.url),
		'utf8'
	);

	it('carries the same cache version and denylist literals', () => {
		expect(source).toContain(SW_CACHE_VERSION);
		for (const prefix of SW_DENIED_PREFIXES) {
			const quoted =
				source.includes(`'${prefix}'`) || source.includes(`"${prefix}"`);
			expect(quoted, `sw.js denylist missing ${prefix}`).toBe(true);
		}
	});

	it('only caches navigation responses with an HTML content type', () => {
		expect(shouldCacheNavigationResponse('text/html')).toBe(true);
		expect(shouldCacheNavigationResponse('text/html; charset=utf-8')).toBe(
			true
		);
		expect(shouldCacheNavigationResponse('application/json')).toBe(false);
		expect(shouldCacheNavigationResponse(null)).toBe(false);
		expect(shouldCacheNavigationResponse(undefined)).toBe(false);
		// sw.js handleNavigate applies the same content-type gate before put.
		expect(source).toContain("includes('text/html')");
	});

	it('injectSwMarkers rewrites precache + denied blocks', () => {
		const out = injectSwMarkers(
			source,
			['/index.html', '/assets/a.js'],
			['/api/']
		);
		expect(out).toContain('"/assets/a.js"');
		expect(out).not.toContain('__PRECACHE_INJECTED__');
	});
});
