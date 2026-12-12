import { describe, expect, it } from 'vitest';
import {
	buildQueryAST,
	hasActiveFilters,
	itemsQueryKey,
	parseLibrarySearch,
	rawLibrarySearch,
	toggleTag,
} from './search-params';

describe('parseLibrarySearch', () => {
	it('returns defaults for an empty search', () => {
		expect(parseLibrarySearch({})).toEqual({
			q: '',
			tags: [],
			sort: 'created_desc',
			view: 'gallery',
		});
	});

	it('parses q/tags/type/sort/view/folder/after and splits tags', () => {
		expect(
			parseLibrarySearch({
				q: ' cabin ',
				tags: 'lake, cabin ,lake',
				type: 'image',
				sort: 'title_asc',
				view: 'gallery',
				folder: '01J00000000000000000000000',
				after: '2026-01-31',
				bogus: 'ignored',
			})
		).toEqual({
			q: 'cabin',
			tags: ['lake', 'cabin'],
			type: 'image',
			sort: 'title_asc',
			view: 'gallery',
			folder: '01J00000000000000000000000',
			after: '2026-01-31',
		});
	});

	it('rawLibrarySearch keeps valid params and drops invalid ones to {}', () => {
		expect(rawLibrarySearch({ q: 'lake', type: 'image' })).toEqual({
			q: 'lake',
			type: 'image',
		});
		expect(rawLibrarySearch({ type: 'bogus' })).toEqual({});
	});

	it('drops the whole invalid search to defaults instead of crashing', () => {
		expect(parseLibrarySearch({ type: 'masonry-later', sort: 'nope' })).toEqual(
			{
				q: '',
				tags: [],
				sort: 'created_desc',
				view: 'gallery',
			}
		);
		expect(parseLibrarySearch({ after: '31/01/2026' }).after).toBeUndefined();
		expect(parseLibrarySearch({ view: 'masonry' }).view).toBe('gallery');
	});
});

describe('buildQueryAST', () => {
	it('builds a library-scope AST with keyword/tags/type/date conds', () => {
		const search = parseLibrarySearch({
			q: 'lake',
			tags: 'cabin,winter',
			type: 'video',
			after: '2026-02-01',
		});
		expect(buildQueryAST(search)).toEqual({
			schema_version: 1,
			scope: { kind: 'library' },
			all: [
				{ field: 'keyword', op: 'contains', value: 'lake' },
				{ field: 'tags', op: 'any', value: ['cabin', 'winter'] },
				{ field: 'type', op: 'is', value: 'video' },
				{ field: 'date_added', op: 'gte', value: '2026-02-01' },
			],
			any: [],
			none: [],
		});
	});

	it('uses subtree scope for a folder search with no other conds', () => {
		const search = parseLibrarySearch({ folder: '01J00000000000000000000000' });
		expect(buildQueryAST(search)).toEqual({
			schema_version: 1,
			scope: { kind: 'subtree', folder_id: '01J00000000000000000000000' },
			all: [],
			any: [],
			none: [],
		});
	});
});

describe('query keys and filters', () => {
	it('query key is stable under tag reordering (density never in key)', () => {
		const a = itemsQueryKey(parseLibrarySearch({ tags: 'a,b', q: 'x' }));
		const b = itemsQueryKey(parseLibrarySearch({ tags: 'b,a', q: 'x' }));
		expect(a).toEqual(b);
		expect(a).toContain('created_desc');
	});

	it('sort distinguishes keys but view does not change filters', () => {
		expect(hasActiveFilters(parseLibrarySearch({ sort: 'title_asc' }))).toBe(
			false
		);
		expect(hasActiveFilters(parseLibrarySearch({ q: 'x' }))).toBe(true);
		expect(hasActiveFilters(parseLibrarySearch({ tags: 'a' }))).toBe(true);
		expect(hasActiveFilters(parseLibrarySearch({ folder: 'f1' }))).toBe(true);
	});

	it('toggleTag adds and removes without mutating', () => {
		const base = ['a'];
		expect(toggleTag(base, 'b')).toEqual(['a', 'b']);
		expect(toggleTag(base, 'a')).toEqual([]);
		expect(base).toEqual(['a']);
	});
});
