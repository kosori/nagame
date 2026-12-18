import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { SW_CACHE_VERSION } from '@/lib/sw-rules';

// Theme activation is CSS-only (issue #53): no inline script, no runtime
// class watcher. These pins read the shipped shell assets directly.
const tokensCss = readFileSync(
	new URL('./tokens.css', import.meta.url),
	'utf8'
);
const indexHtml = readFileSync(
	new URL('../../index.html', import.meta.url),
	'utf8'
);
const manifest = JSON.parse(
	readFileSync(
		new URL('../../public/manifest.webmanifest', import.meta.url),
		'utf8'
	)
) as { background_color: string; theme_color: string };
const mainTsx = readFileSync(new URL('../main.tsx', import.meta.url), 'utf8');
const rootTsx = readFileSync(
	new URL('../routes/__root.tsx', import.meta.url),
	'utf8'
);
const readme = readFileSync(
	new URL('../../README.md', import.meta.url),
	'utf8'
);

/** All `<meta name="theme-color" …>` tags in the document shell. */
function themeColorMetas(): string[] {
	return [...indexHtml.matchAll(/<meta\b[^>]*name="theme-color"[^>]*>/gu)].map(
		(match) => match[0]
	);
}

/** Custom-property declarations from the rule whose selector starts the block. */
function declarationsFor(
	source: string,
	selector: string
): Record<string, string> {
	const css = source.replace(/\/\*[\s\S]*?\*\//gu, '');
	const start = css.indexOf(`${selector} {`);
	if (start === -1) {
		throw new Error(`missing rule: ${selector}`);
	}
	const open = css.indexOf('{', start);
	let depth = 0;
	for (let index = open; index < css.length; index += 1) {
		if (css[index] === '{') {
			depth += 1;
		} else if (css[index] === '}') {
			depth -= 1;
			if (depth === 0) {
				const found: Record<string, string> = {};
				for (const [, name, value] of css
					.slice(open + 1, index)
					.matchAll(/(?<name>--[\w-]+)\s*:\s*(?<value>[^;]+);/gu)) {
					if (name && value) {
						found[name] = value.trim();
					}
				}
				return found;
			}
		}
	}
	throw new Error(`unterminated rule: ${selector}`);
}

describe('theme activation follows the OS with CSS only', () => {
	it('switches the dark palette from prefers-color-scheme', () => {
		const media = tokensCss.indexOf('@media (prefers-color-scheme: dark)');
		expect(media).toBeGreaterThan(-1);
		const after = tokensCss.slice(media);
		expect(after).toContain(':root:not(.light)');
		expect(after).toContain('color-scheme: dark');
	});

	it('keeps the .dark class as a future override hook, not a runtime toggle', () => {
		expect(tokensCss).toContain('.dark {');
		expect(tokensCss).not.toContain('documentElement');
		expect(mainTsx).not.toContain('classList');
		expect(rootTsx).not.toContain('classList');
		expect(mainTsx).not.toContain('matchMedia');
		expect(rootTsx).not.toContain('matchMedia');
	});

	it('keeps the .dark hook and the OS dark palette identical', () => {
		expect(declarationsFor(tokensCss, ':root:not(.light)')).toEqual(
			declarationsFor(tokensCss, '.dark')
		);
	});

	it('ships no inline theme script in the document shell', () => {
		const scripts = [...indexHtml.matchAll(/<script\b[^>]*>/gu)].map(
			(match) => match[0]
		);
		expect(scripts).toHaveLength(1);
		expect(scripts[0]).toContain('src=');
		expect(indexHtml).not.toContain('documentElement');
		expect(indexHtml).not.toContain('matchMedia');
	});
});

describe('browser chrome colour follows the active scheme', () => {
	it('declares one media-scoped theme-color per scheme', () => {
		const metas = themeColorMetas();
		expect(metas).toHaveLength(2);
		expect(
			metas.some(
				(meta) =>
					meta.includes('content="#FFFFFF"') &&
					meta.includes('media="(prefers-color-scheme: light)"')
			)
		).toBe(true);
		expect(
			metas.some(
				(meta) =>
					meta.includes('content="#020617"') &&
					meta.includes('media="(prefers-color-scheme: dark)"')
			)
		).toBe(true);
	});

	it('keeps the static manifest light-first and documents the limitation', () => {
		expect(manifest.background_color).toBe('#FFFFFF');
		expect(manifest.theme_color).toBe('#2563EB');
		expect(readme).toContain('manifest');
		expect(readme).toContain('cannot follow the OS');
	});
});

describe('service-worker shell cache follows the new assets', () => {
	it('bumps the shell cache version for the token/manifest changes', () => {
		expect(SW_CACHE_VERSION).toBe('nagame-shell-v3');
	});
});
