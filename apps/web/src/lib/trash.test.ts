import { describe, expect, it } from 'vitest';
import { canEmptyTrash, trashDaysLabel, trashPreviewCounts } from './trash';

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
