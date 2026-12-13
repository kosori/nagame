import { describe, expect, it } from 'vitest';
import {
	buildQueryAST,
	firstItemAtOrAfter,
	hasActiveFilters,
	itemsQueryKey,
	parseLibrarySearch,
	rawLibrarySearch,
	toggleTag,
	toSearchParams,
} from './search-params';

describe('parseLibrarySearch', () => {
	it('returns defaults for an empty search', () => {
		expect(parseLibrarySearch({})).toEqual({
			q: '',
			tags: [],
			folderScope: 'subtree',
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
			folderScope: 'subtree',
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
				folderScope: 'subtree',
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

	it('parses shape/favorite/ext facet params (ext normalized)', () => {
		const search = parseLibrarySearch({
			shape: 'landscape',
			favorite: 'yes',
			ext: '.JPG',
		});
		expect(search.shape).toBe('landscape');
		expect(search.favorite).toBe(true);
		expect(search.ext).toBe('jpg');
		expect(parseLibrarySearch({ favorite: 'no' }).favorite).toBe(false);
		expect(hasActiveFilters(search)).toBe(true);
		expect(hasActiveFilters(parseLibrarySearch({ favorite: 'no' }))).toBe(true);
	});

	it('builds shape/favorite/ext conds wired to the #9 AST fields', () => {
		const search = parseLibrarySearch({
			shape: 'portrait',
			favorite: 'no',
			ext: 'webp',
		});
		expect(buildQueryAST(search).all).toEqual([
			{ field: 'shape', op: 'is', value: 'portrait' },
			{ field: 'favorite', op: 'is', value: false },
			{ field: 'ext', op: 'is', value: 'webp' },
		]);
		expect(toSearchParams(search)).toMatchObject({
			shape: 'portrait',
			favorite: 'no',
			ext: 'webp',
		});
	});

	it('uses folder in-cond for direct-only scope (P4)', () => {
		const search = parseLibrarySearch({
			folder: '01J00000000000000000000000',
			folderScope: 'direct',
		});
		expect(buildQueryAST(search)).toEqual({
			schema_version: 1,
			scope: { kind: 'library' },
			all: [
				{
					field: 'folder',
					op: 'in',
					value: ['01J00000000000000000000000'],
				},
			],
			any: [],
			none: [],
		});
		expect(toSearchParams(search).folderScope).toBe('direct');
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

describe('firstItemAtOrAfter (jump-to-date, P4)', () => {
	it('returns the chronologically first loaded item at/after the date', () => {
		const items = [
			{ id: 'newest', created_at: '2026-03-01T00:00:00Z' },
			{ id: 'before', created_at: '2026-01-15T00:00:00Z' },
			{ id: 'first-after', created_at: '2026-02-01T09:00:00Z' },
			{ id: 'later-after', created_at: '2026-02-20T00:00:00Z' },
		];
		expect(firstItemAtOrAfter(items, '2026-02-01')?.id).toBe('first-after');
		expect(firstItemAtOrAfter(items, '2027-01-01')).toBeNull();
		expect(firstItemAtOrAfter([], '2026-02-01')).toBeNull();
	});
});
