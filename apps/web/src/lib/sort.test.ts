import { describe, expect, it } from 'vitest';
import { sortDirection, sortField, sortValue } from './sort';

describe('sortField / sortDirection', () => {
	it('splits the four library sorts into field and direction', () => {
		expect(sortField('created_desc')).toBe('date');
		expect(sortDirection('created_desc')).toBe('desc');
		expect(sortField('created_asc')).toBe('date');
		expect(sortDirection('created_asc')).toBe('asc');
		expect(sortField('title_asc')).toBe('name');
		expect(sortDirection('title_asc')).toBe('asc');
		expect(sortField('title_desc')).toBe('name');
		expect(sortDirection('title_desc')).toBe('desc');
	});
});

describe('sortValue', () => {
	it('maps every field + direction pair back to the library sort values', () => {
		expect(sortValue('date', 'desc')).toBe('created_desc');
		expect(sortValue('date', 'asc')).toBe('created_asc');
		expect(sortValue('name', 'asc')).toBe('title_asc');
		expect(sortValue('name', 'desc')).toBe('title_desc');
	});

	it('maps the date family to trashed sorts when asked', () => {
		expect(sortValue('date', 'desc', 'deleted')).toBe('deleted_desc');
		expect(sortValue('date', 'asc', 'deleted')).toBe('deleted_asc');
		expect(sortValue('name', 'asc', 'deleted')).toBe('title_asc');
		expect(sortValue('name', 'desc', 'deleted')).toBe('title_desc');
	});

	it('round-trips every library and trash sort', () => {
		for (const [sort, family] of [
			...(
				['created_desc', 'created_asc', 'title_asc', 'title_desc'] as const
			).map((sort) => [sort, 'created'] as const),
			...(
				['deleted_desc', 'deleted_asc', 'title_asc', 'title_desc'] as const
			).map((sort) => [sort, 'deleted'] as const),
		]) {
			expect(sortValue(sortField(sort), sortDirection(sort), family)).toBe(
				sort
			);
		}
	});
});
