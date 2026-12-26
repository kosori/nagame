/**
 * Justified gallery row-packing over a 1-D row virtualizer (ticket #11).
 *
 * This is deliberately NOT masonry: Items are packed greedily into rows
 * whose height scales so each full row spans the container width exactly
 * (aspect ratios -> row heights from container width). The last row keeps
 * the target height and stays left-aligned instead of stretching.
 *
 * Anchor strategy (resize / density): before a repack, capture
 * `anchorAt(rows, scrollTop)` — the first Item of the row at the viewport
 * top plus the pixel offset inside that row. After repacking at the new
 * width/density, restore `scrollTopForAnchor(newRows, anchor)`. The
 * anchor is an Item id, never a row index or a raw pixel offset, so the
 * same Item stays at the viewport top across layout changes.
 */

export type SizedItem = { id: string; aspectRatio: number };

/**
 * Fixed gallery caption band height in px (#58). Row packing adds it to
 * every packed row, so the virtualizer estimate, the anchor math and the
 * loading skeleton all measure the same band.
 */
export const CAPTION_BAND = 38;

/** Caption meta line: "1920 × 1080 · JPG" when both dimensions exist. */
export function captionMeta(item: {
	width?: number | null;
	height?: number | null;
	ext?: string | null;
}): string | null {
	if (
		typeof item.width !== 'number' ||
		typeof item.height !== 'number' ||
		item.width <= 0 ||
		item.height <= 0
	) {
		return null;
	}
	const dims = `${item.width} × ${item.height}`;
	return item.ext ? `${dims} · ${item.ext.toUpperCase()}` : dims;
}

export type PackedTile = { id: string; width: number; height: number };

export type PackedRow = {
	tiles: PackedTile[];
	/** Packed media height. */
	height: number;
	/** Fixed band appended below the media (caption), zero when off. */
	extra: number;
	y: number;
	startIndex: number;
};

export type PackOptions = {
	containerWidth: number;
	targetRowHeight: number;
	gap: number;
	/** Fixed band added below every row's media (gallery captions). */
	rowExtra?: number;
};

export type ScrollAnchor = { itemId: string; offsetWithinRow: number };

/** Aspect ratio (width/height) for an Item; square fallback for missing dims. */
export function aspectRatioOf(
	width: number | null | undefined,
	height: number | null | undefined
): number {
	if (
		typeof width !== 'number' ||
		typeof height !== 'number' ||
		!Number.isFinite(width) ||
		!Number.isFinite(height) ||
		width <= 0 ||
		height <= 0
	) {
		return 1;
	}
	return width / height;
}

/** A usable aspect ratio for packing (bad input degrades to square). */
function saneAspect(value: number): number {
	return Number.isFinite(value) && value > 0 ? value : 1;
}

/**
 * Pack Items into justified rows. Full rows span the container width
 * exactly; the final row keeps `targetRowHeight`. Pure: same input
 * always yields the same rows, so resize/density repacks are stable.
 * `rowExtra` is a fixed band under every row's media (captions #58):
 * rows advance by media + band + gap.
 */
export function packRows(
	items: readonly SizedItem[],
	options: PackOptions
): PackedRow[] {
	const containerWidth = Math.max(0, options.containerWidth);
	const targetRowHeight = Math.max(1, options.targetRowHeight);
	const gap = Math.max(0, options.gap);
	const rowExtra = Math.max(0, options.rowExtra ?? 0);
	const rows: PackedRow[] = [];
	let y = 0;
	let index = 0;

	while (index < items.length) {
		const startIndex = index;
		let aspectSum = 0;
		// Greedily take items at target height until they cover the width.
		while (index < items.length) {
			const item = items[index] as SizedItem;
			aspectSum += saneAspect(item.aspectRatio);
			index += 1;
			const count = index - startIndex;
			if (aspectSum * targetRowHeight + gap * (count - 1) >= containerWidth) {
				break;
			}
		}
		const tilesInRow = items.slice(startIndex, index);
		// A row that filled the width scales to span it exactly (even when it
		// happens to end on the final item); a partial last row keeps target.
		const filled =
			aspectSum * targetRowHeight + gap * (tilesInRow.length - 1) >=
			containerWidth;
		const height = filled
			? Math.max(
					1,
					(containerWidth - gap * (tilesInRow.length - 1)) / aspectSum
				)
			: targetRowHeight;
		const tiles = tilesInRow.map((item) => {
			const width = saneAspect(item.aspectRatio) * height;
			return { id: item.id, width, height };
		});
		rows.push({ tiles, height, extra: rowExtra, y, startIndex });
		y += height + rowExtra + gap;
	}
	return rows;
}

/** Rendered height of a row: packed media plus the fixed band. */
export function bandHeight(row: PackedRow): number {
	return row.height + row.extra;
}

/** First Item of the row under `scrollTop`, plus offset inside that band. */
export function anchorAt(
	rows: readonly PackedRow[],
	scrollTop: number
): ScrollAnchor | null {
	if (rows.length === 0) {
		return null;
	}
	const clamped = Math.max(0, scrollTop);
	for (const row of rows) {
		const band = bandHeight(row);
		if (clamped < row.y + band || row === rows.at(-1)) {
			const [first] = row.tiles;
			if (!first) {
				return null;
			}
			return {
				itemId: first.id,
				offsetWithinRow: Math.min(Math.max(0, clamped - row.y), band),
			};
		}
	}
	return null;
}

/** Scroll offset that puts the anchor Item back at the viewport top. */
export function scrollTopForAnchor(
	rows: readonly PackedRow[],
	anchor: ScrollAnchor | null
): number | null {
	if (!anchor) {
		return null;
	}
	for (const row of rows) {
		if (row.tiles.some((tile) => tile.id === anchor.itemId)) {
			return row.y + Math.min(anchor.offsetWithinRow, bandHeight(row));
		}
	}
	return null;
}

export type FocusKey =
	| 'ArrowLeft'
	| 'ArrowRight'
	| 'ArrowUp'
	| 'ArrowDown'
	| 'Home'
	| 'End'
	| 'PageUp'
	| 'PageDown';

/** Row index containing a flat item index, or -1 when out of range. */
function rowIndexOf(rows: readonly PackedRow[], flatIndex: number): number {
	for (const [rowIndex, row] of rows.entries()) {
		if (
			flatIndex >= row.startIndex &&
			flatIndex < row.startIndex + row.tiles.length
		) {
			return rowIndex;
		}
	}
	return -1;
}

/** Same-column index in another row, clamped to that row's last tile. */
function columnIndex(
	rows: readonly PackedRow[],
	toRow: number,
	column: number
): number {
	const target = rows[toRow];
	if (!target || target.tiles.length === 0) {
		return -1;
	}
	return target.startIndex + Math.min(column, target.tiles.length - 1);
}

/** Next roving-focus index for a grid navigation key (clamped, no wrap). */
export function moveFocus(
	currentIndex: number,
	key: FocusKey,
	rows: readonly PackedRow[]
): number {
	const total = rows.reduce((sum, row) => sum + row.tiles.length, 0);
	if (total === 0) {
		return currentIndex;
	}
	const clamped = Math.min(Math.max(0, currentIndex), total - 1);
	const rowIndex = rowIndexOf(rows, clamped);
	if (rowIndex === -1) {
		return clamped;
	}
	const row = rows[rowIndex] as PackedRow;
	const column = clamped - row.startIndex;
	const lastInRow = row.startIndex + row.tiles.length - 1;

	switch (key) {
		case 'ArrowLeft':
			return Math.max(0, clamped - 1);
		case 'ArrowRight':
			return Math.min(total - 1, clamped + 1);
		case 'Home':
			return row.startIndex;
		case 'End':
			return lastInRow;
		case 'ArrowUp': {
			const target = columnIndex(rows, rowIndex - 1, column);
			return target === -1 ? clamped : target;
		}
		case 'ArrowDown': {
			const target = columnIndex(rows, rowIndex + 1, column);
			return target === -1 ? clamped : target;
		}
		case 'PageUp': {
			const target = columnIndex(rows, Math.max(0, rowIndex - 3), column);
			return target === -1 ? clamped : target;
		}
		case 'PageDown': {
			const target = columnIndex(
				rows,
				Math.min(rows.length - 1, rowIndex + 3),
				column
			);
			return target === -1 ? clamped : target;
		}
		default:
			return clamped;
	}
}
