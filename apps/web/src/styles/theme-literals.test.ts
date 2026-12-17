import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

/**
 * Theme-literal guard (#66): UI source reads semantic tokens only. A raw
 * colour literal or a hardcoded Tailwind palette class is theme drift —
 * it cannot flip with the OS palette and silently breaks dark mode.
 *
 * Scope is `src/**\/*.{ts,tsx,css}` minus tests and `tokens.css` (the
 * palette source of truth). The one allow-listed file is `thumbhash.ts`:
 * its `rgb()` is the decoded average colour of an artifact, not a design
 * choice, so it is data rather than palette drift.
 */

const SRC_ROOT = path.resolve(
	path.dirname(fileURLToPath(import.meta.url)),
	'..'
);

/** Files that may contain colour literals, with the documented reason. */
const ALLOW_LIST: Record<string, string> = {
	'src/lib/thumbhash.ts':
		'decoded ThumbHash average colour (artifact data, not a palette choice)',
};

/** Tailwind palette families; `white`/`black` included on purpose. */
const PALETTE_FAMILIES =
	'white|black|slate|gray|neutral|zinc|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose';

/** Utilities that accept a palette colour (and its opacity modifier). */
const PALETTE_UTILITY = `(?:bg|text|border|ring|fill|stroke|from|via|to|divide|outline|placeholder|shadow|decoration|accent|caret)-(?:${PALETTE_FAMILIES})(?:-\\d{2,3})?(?:\\/\\d{1,3})?`;

/** Raw colour functions and hex literals. */
const RAW_COLOUR = /(?:\b(?:rgba?|hsla?)\s*\(|#[0-9a-fA-F]{3,8}\b)/u;

/** Hardcoded palette utility classes with a word boundary on both sides. */
const PALETTE_CLASS = new RegExp(`\\b${PALETTE_UTILITY}\\b`, 'u');

/** One colour violation found in a source string. */
type Violation = { column: number; line: number; match: string };

/** Strip TS/TSX comments so commented-out literals never satisfy the guard. */
function stripComments(source: string): string {
	return source
		.replace(/\/\*[\s\S]*?\*\//gu, '')
		.replace(/(?<prefix>^|[^:])\/\/.*$/gmu, '$<prefix>');
}

/** Offsets of every line start, for line/column reporting. */
function lineStarts(source: string): number[] {
	const starts = [0];
	for (let index = 0; index < source.length; index += 1) {
		if (source[index] === '\n') {
			starts.push(index + 1);
		}
	}
	return starts;
}

/** Line/column of a byte offset. */
function positionOf(
	starts: readonly number[],
	offset: number
): [number, number] {
	let line = 0;
	while (line + 1 < starts.length && (starts[line + 1] ?? 0) <= offset) {
		line += 1;
	}
	return [line + 1, offset - (starts[line] ?? 0) + 1];
}

/** All raw colour and palette-class violations in one source string. */
function findViolations(source: string): Violation[] {
	const code = stripComments(source);
	const starts = lineStarts(code);
	const found: Violation[] = [];
	for (const match of code.matchAll(
		new RegExp(`${RAW_COLOUR.source}|${PALETTE_CLASS.source}`, 'gu')
	)) {
		const offset = match.index ?? 0;
		const [line, column] = positionOf(starts, offset);
		found.push({ column, line, match: match[0] });
	}
	return found;
}

/** Recursively collect UI source files under a root. */
function sourceFiles(root: string): string[] {
	const files: string[] = [];
	const walk = (directory: string): void => {
		for (const entry of readdirSync(directory)) {
			const absolute = path.join(directory, entry);
			if (statSync(absolute).isDirectory()) {
				walk(absolute);
				continue;
			}
			if (
				!(
					entry.endsWith('.ts') ||
					entry.endsWith('.tsx') ||
					entry.endsWith('.css')
				)
			) {
				continue;
			}
			if (entry.includes('.test.')) {
				continue;
			}
			files.push(absolute);
		}
	};
	walk(root);
	return files.sort();
}

describe('UI source reads semantic tokens only', () => {
	it('flags the literals the guard exists to stop', () => {
		const samples = [
			'className="bg-white text-black"',
			'className="border-slate-200 shadow-black"',
			'style={{ color: "#fff" }}',
			'style={{ color: "rgb(0, 0, 0)" }}',
			'className="bg-neutral-900/80"',
			'className="ring-zinc-400"',
		];
		for (const sample of samples) {
			expect(findViolations(sample), sample).not.toEqual([]);
		}
	});

	it('leaves semantic tokens and non-palette utilities alone', () => {
		const samples = [
			'className="bg-background text-foreground border-border"',
			'className="bg-muted-strong text-body ring-ring"',
			'className="shadow-lg rounded-panel"',
			'className="bg-accent text-accent-foreground"',
			'// bg-white was removed in the redesign',
			'/* #ffffff lives in tokens.css */',
		];
		for (const sample of samples) {
			expect(findViolations(sample), sample).toEqual([]);
		}
	});

	it('has no raw colours or palette classes in UI source', () => {
		const offenders = sourceFiles(SRC_ROOT)
			.filter((absolute) => path.basename(absolute) !== 'tokens.css')
			.map((absolute) => ({
				absolute,
				relative: path.relative(path.dirname(SRC_ROOT), absolute),
			}))
			.filter(({ relative }) => !(relative in ALLOW_LIST))
			.flatMap(({ absolute, relative }) =>
				findViolations(readFileSync(absolute, 'utf8')).map(
					({ column, line, match }) => `${relative}:${line}:${column} ${match}`
				)
			);
		expect(offenders).toEqual([]);
	});

	it('keeps the allow-list entries real and minimal', () => {
		for (const relative of Object.keys(ALLOW_LIST)) {
			const absolute = path.join(path.dirname(SRC_ROOT), relative);
			expect(statSync(absolute).isFile()).toBe(true);
			expect(
				findViolations(readFileSync(absolute, 'utf8')).length
			).toBeGreaterThan(0);
		}
		expect(Object.keys(ALLOW_LIST)).toEqual(['src/lib/thumbhash.ts']);
	});
});
