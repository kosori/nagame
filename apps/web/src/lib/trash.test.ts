import { describe, expect, it } from 'vitest';
import {
	canEmptyTrash,
	clampTrashOffset,
	trashDate,
	trashDaysLabel,
	trashPageBounds,
	trashPreviewCounts,
} from './trash';

describe('trashDaysLabel', () => {
	it('labels due-for-purge at zero days remaining', () => {
		expect(trashDaysLabel(0)).toBe('Due for purge');
	});

	it('singularizes one day and pluralizes many', () => {
		expect(trashDaysLabel(1)).toBe('1 day left before purge');
		expect(trashDaysLabel(30)).toBe('30 days left before purge');
	});

	it('reads malformed days remaining as due for purge', () => {
		expect(trashDaysLabel(Number.NaN)).toBe('Due for purge');
		expect(trashDaysLabel(undefined as unknown as number)).toBe(
			'Due for purge'
		);
	});
});

describe('trashPreviewCounts', () => {
	it('passes finite preview counts through', () => {
		expect(
			trashPreviewCounts({
				trashed_count: 7,
				trashed_bytes: 2048,
				eligible_count: 2,
			})
		).toEqual({ trashedCount: 7, trashedBytes: 2048, eligibleCount: 2 });
	});

	it('reads missing/malformed preview fields as zero', () => {
		const zero = { trashedCount: 0, trashedBytes: 0, eligibleCount: 0 };
		expect(trashPreviewCounts(undefined)).toEqual(zero);
		expect(trashPreviewCounts(null)).toEqual(zero);
		expect(trashPreviewCounts({})).toEqual(zero);
		expect(
			trashPreviewCounts({
				trashed_count: undefined,
				trashed_bytes: Number.NaN,
				eligible_count: 'two',
			})
		).toEqual(zero);
	});
});

describe('canEmptyTrash', () => {
	it('requires the exact typed confirmation', () => {
		expect(canEmptyTrash('empty', 3)).toBe(true);
		expect(canEmptyTrash('EMPTY', 3)).toBe(false);
		expect(canEmptyTrash(' empty', 3)).toBe(false);
		expect(canEmptyTrash('', 3)).toBe(false);
	});

	it('requires a non-empty trash', () => {
		expect(canEmptyTrash('empty', 0)).toBe(false);
	});
});

describe('trashPageBounds', () => {
	it('reports a 1-based window over the 50-item page', () => {
		expect(trashPageBounds(0, 120, 50)).toEqual({ start: 1, end: 50 });
		expect(trashPageBounds(50, 120, 50)).toEqual({ start: 51, end: 100 });
	});

	it('truncates the last partial page at the total', () => {
		expect(trashPageBounds(100, 120, 50)).toEqual({ start: 101, end: 120 });
		expect(trashPageBounds(0, 2, 50)).toEqual({ start: 1, end: 2 });
	});

	it('reads an empty trash as an empty window', () => {
		expect(trashPageBounds(0, 0, 50)).toEqual({ start: 0, end: 0 });
		expect(trashPageBounds(100, 0, 50)).toEqual({ start: 0, end: 0 });
	});
});

describe('clampTrashOffset', () => {
	it('keeps an in-range offset', () => {
		expect(clampTrashOffset(0, 120, 50)).toBe(0);
		expect(clampTrashOffset(50, 120, 50)).toBe(50);
	});

	it('falls back to the last page when the total shrinks', () => {
		expect(clampTrashOffset(100, 60, 50)).toBe(50);
		expect(clampTrashOffset(100, 51, 50)).toBe(50);
		expect(clampTrashOffset(50, 50, 50)).toBe(0);
	});

	it('resets to the first page when the trash empties', () => {
		expect(clampTrashOffset(100, 0, 50)).toBe(0);
	});
});

describe('trashDate', () => {
	it('reads a missing or invalid date as a dash', () => {
		expect(trashDate(null)).toBe('—');
		expect(trashDate(undefined)).toBe('—');
		expect(trashDate('not-a-date')).toBe('—');
	});

	it('formats a valid ISO date', () => {
		expect(trashDate('2026-01-03T00:00:00Z')).not.toBe('—');
		expect(trashDate('2026-01-03T00:00:00Z')).not.toContain('2026-01-03');
	});
});
