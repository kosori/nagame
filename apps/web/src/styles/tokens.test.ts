import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// Independent source: the approved light/dark palette tables from the v1.1
// redesign (issue #53 §2.1/§2.2), not the token file itself.
const tokensCss = readFileSync(
	new URL('./tokens.css', import.meta.url),
	'utf8'
);
const globalsCss = readFileSync(
	new URL('./globals.css', import.meta.url),
	'utf8'
);
const buttonTsx = readFileSync(
	new URL('../components/ui/button.tsx', import.meta.url),
	'utf8'
);
const inputTsx = readFileSync(
	new URL('../components/ui/input.tsx', import.meta.url),
	'utf8'
);

/** Strip CSS comments so commented-out literals never satisfy a pin. */
function stripComments(source: string): string {
	return source.replace(/\/\*[\s\S]*?\*\//gu, '');
}

/** Body of the rule whose selector starts the block, brace-matched. */
function ruleBody(source: string, selector: string): string {
	const css = stripComments(source);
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
				return css.slice(open + 1, index);
			}
		}
	}
	throw new Error(`unterminated rule: ${selector}`);
}

/** Custom-property declarations from one rule body. */
function declarations(body: string): Record<string, string> {
	const found: Record<string, string> = {};
	for (const [, name, value] of body.matchAll(
		/(?<name>--[\w-]+)\s*:\s*(?<value>[^;]+);/gu
	)) {
		if (name && value) {
			found[name] = value.trim();
		}
	}
	return found;
}

const light = declarations(ruleBody(tokensCss, ':root'));
const dark = declarations(ruleBody(tokensCss, '.dark'));

const LIGHT_PALETTE: Record<string, string> = {
	'--background': '#FFFFFF',
	'--foreground': '#0F172A',
	'--card': '#FFFFFF',
	'--card-foreground': '#0F172A',
	'--popover': '#FFFFFF',
	'--popover-foreground': '#0F172A',
	'--primary': '#2563EB',
	'--primary-foreground': '#FFFFFF',
	'--secondary': '#F8FAFC',
	'--secondary-foreground': '#0F172A',
	'--muted': '#F8FAFC',
	'--muted-strong': '#F1F5F9',
	'--muted-foreground': '#64748B',
	'--accent': '#EFF6FF',
	'--accent-foreground': '#1E40AF',
	'--body': '#334155',
	'--destructive': '#DC2626',
	'--success': '#16A34A',
	'--warning': '#D97706',
	'--border': '#E2E8F0',
	'--input': '#E2E8F0',
	'--ring': '#2563EB',
	'--stage': '#F1F5F9',
	'--scrim': 'rgba(15, 23, 42, 0.4)',
	'--badge-scrim': 'rgba(255, 255, 255, 0.78)',
	'--logo-back': '#60A5FA',
};

const DARK_PALETTE: Record<string, string> = {
	'--background': '#020617',
	'--foreground': '#F1F5F9',
	'--card': '#0F172A',
	'--card-foreground': '#F1F5F9',
	'--popover': '#0F172A',
	'--popover-foreground': '#F1F5F9',
	'--primary': '#60A5FA',
	'--primary-foreground': '#0F172A',
	'--secondary': '#0F172A',
	'--secondary-foreground': '#F1F5F9',
	'--muted': '#0F172A',
	'--muted-strong': '#1E293B',
	'--muted-foreground': '#94A3B8',
	'--accent': '#172554',
	'--accent-foreground': '#BFDBFE',
	'--body': '#CBD5E1',
	'--destructive': '#EF4444',
	'--success': '#16A34A',
	'--warning': '#D97706',
	'--border': '#1E293B',
	'--input': '#1E293B',
	'--ring': '#60A5FA',
	'--stage': '#020617',
	'--scrim': 'rgba(2, 6, 23, 0.72)',
	'--badge-scrim': 'rgba(2, 6, 23, 0.62)',
	'--logo-back': '#BFDBFE',
};

/** sRGB channel -> WCAG 2.1 linear light. */
function linearChannel(channel: number): number {
	return channel <= 0.040_45
		? channel / 12.92
		: ((channel + 0.055) / 1.055) ** 2.4;
}

/** Relative luminance of a #RRGGBB colour. */
function luminance(hex: string): number {
	const channels = [1, 3, 5].map((offset) =>
		linearChannel(Number.parseInt(hex.slice(offset, offset + 2), 16) / 255)
	);
	return (
		0.2126 * (channels[0] ?? 0) +
		0.7152 * (channels[1] ?? 0) +
		0.0722 * (channels[2] ?? 0)
	);
}

/** WCAG 2.1 contrast ratio between two #RRGGBB colours. */
function contrast(foreground: string, background: string): number {
	const [lighter = 0, darker = 0] = [
		luminance(foreground),
		luminance(background),
	].sort((a, b) => b - a);
	return (lighter + 0.05) / (darker + 0.05);
}

describe('semantic token translation (light + dark, v1.1 palette)', () => {
	it('pins the light palette on :root', () => {
		for (const [token, value] of Object.entries(LIGHT_PALETTE)) {
			expect(light[token]?.toUpperCase(), `light ${token}`).toBe(
				value.toUpperCase()
			);
		}
	});

	it('pins the dark palette on .dark', () => {
		for (const [token, value] of Object.entries(DARK_PALETTE)) {
			expect(dark[token]?.toUpperCase(), `dark ${token}`).toBe(
				value.toUpperCase()
			);
		}
	});

	it('declares both palettes with the same token names', () => {
		const colourNames = (palette: Record<string, string>) =>
			Object.keys(palette).sort();
		expect(
			colourNames(light).filter((name) => !name.startsWith('--radius'))
		).toEqual(colourNames(dark));
	});

	it('maps the 10/8/12/pill radius scale to named theme tokens', () => {
		expect(light['--radius-tile']).toBe('10px');
		expect(light['--radius-inner']).toBe('8px');
		expect(light['--radius-control']).toBe('8px');
		expect(light['--radius-panel']).toBe('12px');
		expect(light['--radius-chip']).toBe('9999px');
		expect(light['--radius']).toBe('var(--radius-control)');
	});

	it('declares color-scheme in CSS for both palettes', () => {
		expect(ruleBody(tokensCss, ':root')).toContain('color-scheme: light');
		expect(ruleBody(tokensCss, '.dark')).toContain('color-scheme: dark');
		const darkMedia = ruleBody(tokensCss, ':root:not(.light)');
		expect(darkMedia).toContain('color-scheme: dark');
	});

	it('maps every custom property in tokens.css to a theme utility', () => {
		for (const name of Object.keys(light)) {
			if (name === '--radius') {
				continue;
			}
			const utility = name.startsWith('--radius-')
				? `${name}: var(${name});`
				: `--color-${name.slice(2)}: var(${name});`;
			expect(globalsCss, `missing mapping for ${name}`).toContain(utility);
		}
	});

	it('keeps 11px as the minimum text size token', () => {
		expect(globalsCss).toContain('--text-meta: 11px');
	});

	it('keeps vendored button/input on tokens (no dark: duplicates, 2px rings)', () => {
		for (const source of [buttonTsx, inputTsx]) {
			expect(source).not.toMatch(/\bdark:/u);
			expect(source).toContain('focus-visible:ring-2');
			expect(source).toContain('aria-invalid:ring-2');
		}
	});

	it('loads tokens.css from globals.css before utilities', () => {
		const importIndex = globalsCss.indexOf("@import './tokens.css'");
		const tailwindIndex = globalsCss.indexOf("@import 'tailwindcss'");
		expect(importIndex).toBeGreaterThan(-1);
		expect(importIndex).toBeLessThan(tailwindIndex);
	});
});

describe('documented contrast pairs pass WCAG AA (4.5:1)', () => {
	const pairs: [string, string, string, string][] = [
		['light foreground', '--foreground', '--background', 'light'],
		['light body', '--body', '--background', 'light'],
		['light meta', '--muted-foreground', '--background', 'light'],
		['light meta on muted', '--muted-foreground', '--muted', 'light'],
		['light body on muted-strong', '--body', '--muted-strong', 'light'],
		['light primary', '--primary', '--background', 'light'],
		['light primary-foreground', '--primary-foreground', '--primary', 'light'],
		['light accent', '--accent-foreground', '--accent', 'light'],
		['light destructive', '--destructive', '--background', 'light'],
		['dark foreground', '--foreground', '--background', 'dark'],
		['dark body', '--body', '--background', 'dark'],
		['dark meta', '--muted-foreground', '--card', 'dark'],
		['dark body on card', '--body', '--card', 'dark'],
		['dark primary', '--primary', '--background', 'dark'],
		['dark primary-foreground', '--primary-foreground', '--primary', 'dark'],
		['dark accent', '--accent-foreground', '--accent', 'dark'],
		['dark destructive', '--destructive', '--card', 'dark'],
	];

	for (const [name, foreground, background, theme] of pairs) {
		const palette = theme === 'dark' ? DARK_PALETTE : LIGHT_PALETTE;
		it(`${name} (${foreground} on ${background})`, () => {
			const fg = palette[foreground] ?? '';
			const bg = palette[background] ?? '';
			expect(fg.startsWith('#') && bg.startsWith('#')).toBe(true);
			expect(contrast(fg, bg)).toBeGreaterThanOrEqual(4.5);
		});
	}
});
