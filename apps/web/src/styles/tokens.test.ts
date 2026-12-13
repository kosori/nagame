import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

// Independent source: Doop Hybrid++ frame literals from spec #1
// (tiles 3px / inner 4px / controls 5px / panels 6px / chips 12px,
// blue #2f6fed). Canvas tokens are NOT the source of truth.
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

describe('semantic token translation (Doop literals -> shadcn tokens)', () => {
	it('maps the radius scale to named theme tokens', () => {
		expect(tokensCss).toContain('--radius-tile: 3px');
		expect(tokensCss).toContain('--radius-inner: 4px');
		expect(tokensCss).toContain('--radius-control: 5px');
		expect(tokensCss).toContain('--radius-panel: 6px');
		expect(tokensCss).toContain('--radius-chip: 12px');
	});

	it('maps --primary from frame blue #2f6fed (oklch 0.574 0.202 262)', () => {
		expect(tokensCss).toContain('--primary: oklch(0.574 0.202 262)');
		expect(tokensCss).toContain('--ring: oklch(0.574 0.202 262)');
	});

	it('keeps an AA-passing --muted-foreground (frame greys fail AA)', () => {
		expect(tokensCss).toContain('--muted-foreground: oklch(0.44 0 0)');
	});

	it('provides the 11px meta text size token', () => {
		expect(globalsCss).toContain('--text-meta: 11px');
	});

	it('keeps vendored button/input focus rings at 2px (no ring-3)', () => {
		for (const source of [buttonTsx, inputTsx]) {
			expect(source).not.toContain('ring-3');
			expect(source).toContain('focus-visible:ring-2');
			expect(source).toContain('aria-invalid:ring-2');
		}
		expect(tokensCss).toContain('focus-visible:ring-2');
	});

	it('loads tokens.css from globals.css before utilities', () => {
		const importIndex = globalsCss.indexOf("@import './tokens.css'");
		const tailwindIndex = globalsCss.indexOf("@import 'tailwindcss'");
		expect(importIndex).toBeGreaterThan(-1);
		expect(importIndex).toBeLessThan(tailwindIndex);
	});
});
