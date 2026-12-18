import { describe, expect, it } from 'vitest';
import {
	anchorAt,
	aspectRatioOf,
	moveFocus,
	packRows,
	scrollTopForAnchor,
} from './justified';

const square = (id: string) => ({ id, aspectRatio: 1 });

describe('aspectRatioOf', () => {
	it('uses width/height when both dims present', () => {
		expect(aspectRatioOf(400, 200)).toBe(2);
		expect(aspectRatioOf(100, 400)).toBe(0.25);
	});

	it('falls back to square for missing or non-positive dims', () => {
		expect(aspectRatioOf(null, 200)).toBe(1);
		expect(aspectRatioOf(400, null)).toBe(1);
		expect(aspectRatioOf(0, 200)).toBe(1);
		expect(aspectRatioOf(undefined, undefined)).toBe(1);
	});
});

describe('packRows', () => {
	it('fills a row to the container width and scales its height down', () => {
		// 5 squares at target 200 + 4 gaps of 10 = 1040 >= 1000 closes the row;
		// height = (1000 - 40) / 5 = 192, each tile 192 wide.
		const rows = packRows(['a', 'b', 'c', 'd', 'e', 'f'].map(square), {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
		});
		expect(rows).toHaveLength(2);
		expect(rows[0]?.height).toBe(192);
		expect(rows[0]?.tiles.map((t) => t.id)).toEqual(['a', 'b', 'c', 'd', 'e']);
		expect(rows[0]?.tiles.every((t) => t.width === 192)).toBe(true);
	});

	it('leaves the last row at target height, left-aligned, not stretched', () => {
		const rows = packRows(['a', 'b', 'c', 'd', 'e', 'f'].map(square), {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
		});
		expect(rows[1]?.height).toBe(200);
		expect(rows[1]?.tiles).toEqual([{ id: 'f', width: 200, height: 200 }]);
		expect(rows[1]?.y).toBe(202); // 192 + gap 10
	});

	it('shrinks a single very wide item to container width', () => {
		const rows = packRows([{ id: 'wide', aspectRatio: 10 }], {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
		});
		expect(rows).toHaveLength(1);
		expect(rows[0]?.height).toBe(100);
		expect(rows[0]?.tiles[0]?.width).toBe(1000);
	});

	it('mixed aspects sum across the row: height from total aspect', () => {
		// aspects 2 + 1 at target 200: 600 + 10 >= 610 closes; height=(610-10)/3=200.
		const rows = packRows(
			[
				{ id: 'a', aspectRatio: 2 },
				{ id: 'b', aspectRatio: 1 },
				{ id: 'c', aspectRatio: 1 },
			],
			{ containerWidth: 610, targetRowHeight: 200, gap: 10 }
		);
		expect(rows[0]?.height).toBe(200);
		expect(rows[0]?.tiles.map((t) => t.width)).toEqual([400, 200]);
		expect(rows[1]?.tiles.map((t) => t.id)).toEqual(['c']);
	});

	it('returns no rows for no items and treats bad aspects as square', () => {
		expect(
			packRows([], { containerWidth: 800, targetRowHeight: 200, gap: 8 })
		).toEqual([]);
		const rows = packRows([{ id: 'x', aspectRatio: Number.NaN }], {
			containerWidth: 800,
			targetRowHeight: 200,
			gap: 8,
		});
		expect(rows[0]?.tiles[0]?.width).toBe(200);
	});

	it('rows tile the full item order with monotonically increasing y', () => {
		const items = Array.from({ length: 23 }, (_, i) => ({
			id: `item-${i}`,
			aspectRatio: [1.5, 0.8, 1, 2][i % 4] ?? 1,
		}));
		const rows = packRows(items, {
			containerWidth: 1200,
			targetRowHeight: 180,
			gap: 8,
		});
		expect(rows.flatMap((r) => r.tiles.map((t) => t.id))).toEqual(
			items.map((i) => i.id)
		);
		for (const [index, row] of rows.entries()) {
			if (index === 0) {
				expect(row.y).toBe(0);
			} else {
				expect(row.y).toBeGreaterThan(rows[index - 1]?.y ?? 0);
			}
			expect(row.startIndex).toBe(
				rows.slice(0, index).reduce((n, r) => n + r.tiles.length, 0)
			);
		}
	});
});

describe('anchor compensation', () => {
	const items = ['a', 'b', 'c', 'd', 'e', 'f', 'g', 'h'].map(square);

	it('anchors on the first tile of the row under the scroll top', () => {
		const rows = packRows(items, {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
		});
		// Row 0: a-e at y 0 h 192; row 1: f-h at y 202 h 200.
		expect(anchorAt(rows, 0)).toEqual({ itemId: 'a', offsetWithinRow: 0 });
		expect(anchorAt(rows, 250)).toEqual({ itemId: 'f', offsetWithinRow: 48 });
		// Past the end clamps to the last row's bottom edge.
		expect(anchorAt(rows, 9999)).toEqual({ itemId: 'f', offsetWithinRow: 200 });
	});

	it('restores the same Item id after a density change repacks rows', () => {
		const before = packRows(items, {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
		});
		const anchor = anchorAt(before, 250);
		expect(anchor?.itemId).toBe('f');
		// Density halves target height: f lands in a later row.
		const after = packRows(items, {
			containerWidth: 1000,
			targetRowHeight: 100,
			gap: 10,
		});
		const restored = scrollTopForAnchor(after, anchor ?? null);
		const rowOfF = after.find((r) => r.tiles.some((t) => t.id === 'f'));
		expect(restored).toBe((rowOfF?.y ?? 0) + 48);
		expect(
			scrollTopForAnchor(after, { itemId: 'missing', offsetWithinRow: 0 })
		).toBeNull();
		expect(anchorAt([], 100)).toBeNull();
	});
});

describe('packRows caption band (#58)', () => {
	it('advances y by the media height plus the caption band and gap', () => {
		// 5 squares at target 200 + 4 gaps of 10 fill a 1000px row at 192;
		// the band adds a fixed 38 to every row, so f starts at 192+38+10=240.
		const rows = packRows(['a', 'b', 'c', 'd', 'e', 'f'].map(square), {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
			rowExtra: 38,
		});
		expect(rows[0]?.extra).toBe(38);
		expect(rows[1]?.y).toBe(240);
	});

	it('defaults the band to zero, so an absent band packs as v1 rows', () => {
		const rows = packRows(['a', 'b', 'c', 'd', 'e', 'f'].map(square), {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
		});
		expect(rows[0]?.extra).toBe(0);
		expect(rows[1]?.y).toBe(202);
	});
});

describe('anchor compensation across the caption band (#58)', () => {
	const items = ['a', 'b', 'c', 'd', 'e', 'f'].map(square);
	const withBand = (extra: number) =>
		packRows(items, {
			containerWidth: 1000,
			targetRowHeight: 200,
			gap: 10,
			rowExtra: extra,
		});

	it('anchors on a scroll offset inside the caption, not the next row', () => {
		const rows = withBand(38);
		// Row 0 band = 192 + 38 = 230; row 1 starts at 240.
		expect(anchorAt(rows, 229)).toEqual({ itemId: 'a', offsetWithinRow: 229 });
		expect(anchorAt(rows, 240)).toEqual({ itemId: 'f', offsetWithinRow: 0 });
		expect(anchorAt(rows, 9999)).toEqual({ itemId: 'f', offsetWithinRow: 238 });
	});

	it('restores the same Item at the top when captions toggle', () => {
		const anchor = anchorAt(withBand(38), 250);
		expect(anchor?.itemId).toBe('f');
		expect(anchor?.offsetWithinRow).toBe(10);
		// Captions off: f's row starts at 202, and the 10px offset survives.
		expect(scrollTopForAnchor(withBand(0), anchor ?? null)).toBe(212);
	});

	it('clamps a caption-deep offset to the shorter band', () => {
		// 210px into row 0 sits inside its 38px caption; without a caption
		// the row is only 192 tall, so the restore clamps to its bottom.
		expect(
			scrollTopForAnchor(withBand(0), { itemId: 'a', offsetWithinRow: 210 })
		).toBe(192);
	});
});

describe('moveFocus (roving)', () => {
	const rows = packRows(['a', 'b', 'c', 'd', 'e', 'f'].map(square), {
		containerWidth: 1000,
		targetRowHeight: 200,
		gap: 10,
	});
	// Row 0: a b c d e (indices 0-4); row 1: f (index 5).

	it('moves left/right by one, clamped at row order ends', () => {
		expect(moveFocus(0, 'ArrowRight', rows)).toBe(1);
		expect(moveFocus(5, 'ArrowRight', rows)).toBe(5);
		expect(moveFocus(0, 'ArrowLeft', rows)).toBe(0);
	});

	it('moves up/down by column, clamping to the shorter row', () => {
		expect(moveFocus(1, 'ArrowDown', rows)).toBe(5);
		expect(moveFocus(5, 'ArrowUp', rows)).toBe(0); // f is column 0 of row 1 -> a
	});

	it('Home/End jump within the current row', () => {
		expect(moveFocus(2, 'Home', rows)).toBe(0);
		expect(moveFocus(2, 'End', rows)).toBe(4);
		expect(moveFocus(5, 'End', rows)).toBe(5);
	});
});

describe('justified packing total height (#58)', () => {
	// 23 mixed-aspect Items: several rows plus a partial last row.
	const items = Array.from({ length: 23 }, (_, i) => ({
		id: `item-${i}`,
		aspectRatio: [1.5, 0.8, 1, 2][i % 4] ?? 1,
	}));
	const gap = 8;

	for (const rowExtra of [0, 38]) {
		it(`total height equals the summed bands plus gaps (extra ${rowExtra})`, () => {
			const rows = packRows(items, {
				containerWidth: 1200,
				targetRowHeight: 180,
				gap,
				rowExtra,
			});
			expect(rows.length).toBeGreaterThan(1);
			const summed =
				rows.reduce((sum, row) => sum + row.height + row.extra, 0) +
				gap * (rows.length - 1);
			const last = rows.at(-1);
			expect(last).toBeDefined();
			// The last row's bottom is the total the virtualizer reports.
			expect((last?.y ?? 0) + (last ? last.height + last.extra : 0)).toBe(
				summed
			);
			// Every row advances by its band plus one gap, with no drift.
			for (const [index, row] of rows.entries()) {
				if (index === 0) {
					continue;
				}
				const previous = rows[index - 1];
				expect(row.y).toBe(
					(previous?.y ?? 0) +
						(previous ? previous.height + previous.extra : 0) +
						gap
				);
			}
		});
	}
});
