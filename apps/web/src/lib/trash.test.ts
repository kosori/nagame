import { describe, expect, it } from 'vitest';
import { canEmptyTrash, trashDaysLabel } from './trash';

describe('trashDaysLabel', () => {
	it('labels due-for-purge at zero days remaining', () => {
		expect(trashDaysLabel(0)).toBe('Due for purge');
	});

	it('singularizes one day and pluralizes many', () => {
		expect(trashDaysLabel(1)).toBe('1 day left before purge');
		expect(trashDaysLabel(30)).toBe('30 days left before purge');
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
