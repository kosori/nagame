import { describe, expect, it } from 'vitest';
import type { QueryAST } from './search-params';
import {
	buildQueryAST,
	clearFiltersPatch,
	clearSelectionPatch,
	gallerySearchFromState,
	hasActiveFilters,
	itemsQueryKey,
	parseLibrarySearch,
	patchedGallerySearchParams,
	rawLibrarySearch,
	selectionTogglePatch,
	smartFolderFromRaw,
	toggleTag,
	toSearchParams,
} from './search-params';

const ITEM_A = '01J0000000000000000000000A';
const ITEM_B = '01J0000000000000000000000B';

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
		// Field-tolerant: one bad field never drops the valid neighbours.
		expect(rawLibrarySearch({ q: 'lake', type: 'bogus' })).toEqual({
			q: 'lake',
		});
	});

	it('field-tolerant parse: one bad param keeps q/tags/filters', () => {
		const badId = 'x'.repeat(65);
		const search = parseLibrarySearch({
			q: 'lake',
			tags: 'cabin',
			type: 'bogus',
			sort: 'title_asc',
			selectedItem: badId,
			inspectorTab: 'nope',
		});
		expect(search.q).toBe('lake');
		expect(search.tags).toEqual(['cabin']);
		expect(search.type).toBeUndefined();
		expect(search.sort).toBe('title_asc');
		expect(search.selectedItem).toBeUndefined();
		expect(search.inspectorTab).toBeUndefined();
	});

	it('singular selectedItem + inspectorTab round-trip through URL params', () => {
		const search = parseLibrarySearch({
			selectedItem: ITEM_A,
			inspectorTab: 'filter',
		});
		expect(search.selectedItem).toBe(ITEM_A);
		expect(search.inspectorTab).toBe('filter');
		expect(toSearchParams(search)).toMatchObject({
			selectedItem: ITEM_A,
			inspectorTab: 'filter',
		});
		expect(parseLibrarySearch(toSearchParams(search)).selectedItem).toBe(
			ITEM_A
		);
		expect(parseLibrarySearch(toSearchParams(search)).inspectorTab).toBe(
			'filter'
		);
		// Canonical serialization is SINGULAR only — never the plural alias.
		expect(toSearchParams(search).selectedItems).toBeUndefined();
	});

	it('plural selectedItems alias parses to first valid id (deduped)', () => {
		expect(
			parseLibrarySearch({ selectedItems: `${ITEM_A},${ITEM_B},${ITEM_A}` })
				.selectedItem
		).toBe(ITEM_A);
		expect(
			parseLibrarySearch({ selectedItems: `bad id!, ${ITEM_B}` }).selectedItem
		).toBe(ITEM_B);
		// Singular canonical wins over the alias when both are present.
		expect(
			parseLibrarySearch({
				selectedItem: ITEM_B,
				selectedItems: ITEM_A,
			}).selectedItem
		).toBe(ITEM_B);
		// Invalid singular falls back to the first valid alias entry.
		expect(
			parseLibrarySearch({
				selectedItem: 'x'.repeat(65),
				selectedItems: ITEM_A,
			}).selectedItem
		).toBe(ITEM_A);
		// Raw (router) shape also normalizes the alias to singular.
		expect(rawLibrarySearch({ selectedItems: `${ITEM_A},${ITEM_B}` })).toEqual({
			selectedItem: ITEM_A,
		});
	});

	it('selectedItem/inspectorTab excluded from AST, query key, active filters', () => {
		const bare = parseLibrarySearch({ q: 'lake' });
		const dressed = parseLibrarySearch({
			q: 'lake',
			selectedItem: ITEM_A,
			inspectorTab: 'filter',
		});
		expect(buildQueryAST(dressed)).toEqual(buildQueryAST(bare));
		expect(itemsQueryKey(dressed)).toEqual(itemsQueryKey(bare));
		expect(
			hasActiveFilters(
				parseLibrarySearch({
					selectedItem: ITEM_A,
					inspectorTab: 'properties',
				})
			)
		).toBe(false);
	});

	it('smartFolder is raw pass-through only, preserved round-trip, never in AST', () => {
		expect(smartFolderFromRaw({ smartFolder: ' sf-1 ' })).toBe('sf-1');
		expect(smartFolderFromRaw({ smartFolder: 42 })).toBeUndefined();
		expect(smartFolderFromRaw({})).toBeUndefined();
		expect(rawLibrarySearch({ q: 'lake', smartFolder: 'sf-1' })).toEqual({
			q: 'lake',
			smartFolder: 'sf-1',
		});
		const search = parseLibrarySearch({ q: 'lake', smartFolder: 'sf-1' });
		// Never on the normalized search / AST / key / filters.
		expect('smartFolder' in search).toBe(false);
		expect(buildQueryAST(search)).toEqual(
			buildQueryAST(parseLibrarySearch({ q: 'lake' }))
		);
		expect(hasActiveFilters(parseLibrarySearch({ smartFolder: 'sf-1' }))).toBe(
			false
		);
		// Preserved through toSearchParams when the raw value is threaded.
		expect(toSearchParams(search, 'sf-1').smartFolder).toBe('sf-1');
		expect(
			toSearchParams({
				...search,
				...({ smartFolder: 'sf-1' } as Record<string, unknown>),
			} as never).smartFolder
		).toBe('sf-1');
		expect(toSearchParams(search).smartFolder).toBeUndefined();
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

// Detail Filter tab (#37): gallery search rides router state from the
// tile click; touching a facet navigates back to the patched gallery.
describe('detail carried gallery search (#37)', () => {
	it('parses carried raw search, stripping gallery selection/tab', () => {
		const carried = gallerySearchFromState({
			gallerySearch: {
				q: 'lake',
				tags: 'cabin,winter',
				type: 'image',
				selectedItem: ITEM_A,
				inspectorTab: 'filter',
				smartFolder: 'sf-1',
			},
		});
		expect(carried.search.q).toBe('lake');
		expect(carried.search.tags).toEqual(['cabin', 'winter']);
		expect(carried.search.type).toBe('image');
		expect(carried.search.selectedItem).toBeUndefined();
		expect(carried.search.inspectorTab).toBeUndefined();
		expect(carried.smartFolder).toBe('sf-1');
	});

	it('reload/deep-link without state falls back to unfiltered defaults', () => {
		for (const state of [
			null,
			undefined,
			'nope',
			42,
			{},
			{ gallerySearch: 'x' },
		]) {
			const carried = gallerySearchFromState(state);
			expect(carried.search).toEqual(parseLibrarySearch({}));
			expect(carried.smartFolder).toBeUndefined();
		}
	});

	it('field-tolerant: one bad carried field drops alone', () => {
		const carried = gallerySearchFromState({
			gallerySearch: { q: 'lake', type: 'bogus', tags: 42 },
		});
		expect(carried.search.q).toBe('lake');
		expect(carried.search.type).toBeUndefined();
		expect(carried.search.tags).toEqual([]);
	});

	it('patched target serializes carried search + patch, no selection/tab', () => {
		const { search, smartFolder } = gallerySearchFromState({
			gallerySearch: { q: 'lake', tags: 'cabin', smartFolder: 'sf-1' },
		});
		const target = patchedGallerySearchParams(
			{ ...search, selectedItem: ITEM_A, inspectorTab: 'filter' },
			{ tags: toggleTag(search.tags, 'winter'), ext: 'jpg' },
			smartFolder
		);
		expect(target).toEqual({
			q: 'lake',
			tags: 'cabin,winter',
			ext: 'jpg',
			smartFolder: 'sf-1',
		});
		// Clearing a facet on detail targets the unfiltered-by-it gallery.
		expect(
			patchedGallerySearchParams(search, { q: '', tags: [] }).q
		).toBeUndefined();
		expect(patchedGallerySearchParams(search, { q: '' }).tags).toBe('cabin');
	});
});

describe('smart view URL state (#57)', () => {
	it('parses gallery, uncategorized and untagged; defaults to gallery', () => {
		expect(parseLibrarySearch({}).view).toBe('gallery');
		expect(parseLibrarySearch({ view: 'gallery' }).view).toBe('gallery');
		expect(parseLibrarySearch({ view: 'uncategorized' }).view).toBe(
			'uncategorized'
		);
		expect(parseLibrarySearch({ view: 'untagged' }).view).toBe('untagged');
		expect(parseLibrarySearch({ view: 'masonry' }).view).toBe('gallery');
	});

	it('raw search copies a non-gallery view and omits gallery', () => {
		expect(rawLibrarySearch({ view: 'uncategorized', q: 'lake' })).toEqual({
			q: 'lake',
			view: 'uncategorized',
		});
		expect(rawLibrarySearch({ view: 'gallery' })).toEqual({});
	});

	it('serializes smart views and omits gallery', () => {
		expect(toSearchParams(parseLibrarySearch({ view: 'untagged' }))).toEqual({
			view: 'untagged',
		});
		expect(toSearchParams(parseLibrarySearch({ view: 'gallery' }))).toEqual({});
	});

	it('survives a sort, filter or selection action', () => {
		const search = parseLibrarySearch({ view: 'untagged', q: 'lake' });
		expect(toSearchParams({ ...search, sort: 'title_asc' }).view).toBe(
			'untagged'
		);
		expect(toSearchParams({ ...search, tags: ['sun'] }).view).toBe('untagged');
		expect(
			toSearchParams({
				...search,
				...selectionTogglePatch(search, new Set(), ITEM_A),
			}).view
		).toBe('untagged');
	});

	it('is stripped from the detail-route carried search', () => {
		const carried = gallerySearchFromState({
			gallerySearch: { view: 'uncategorized', q: 'lake' },
		});
		expect(carried.search.view).toBe('gallery');
		expect(carried.search.q).toBe('lake');
		expect(toSearchParams(carried.search).view).toBeUndefined();
	});
});

describe('smart view AST guards (#57)', () => {
	it('Uncategorized adds folder not_in for the known Folder ids', () => {
		const search = parseLibrarySearch({ view: 'uncategorized' });
		expect(buildQueryAST(search, { folderIds: ['f2', 'f1'] })).toEqual({
			schema_version: 1,
			scope: { kind: 'library' },
			all: [{ field: 'folder', op: 'not_in', value: ['f1', 'f2'] }],
			any: [],
			none: [],
		});
	});

	it('Uncategorized skips the condition when the Folder list is empty or unknown', () => {
		const search = parseLibrarySearch({ view: 'uncategorized' });
		const bare = buildQueryAST(parseLibrarySearch({}));
		expect(buildQueryAST(search, { folderIds: [] })).toEqual(bare);
		expect(buildQueryAST(search, {})).toEqual(bare);
	});

	it('Untagged adds tags lacks for the known tag names', () => {
		const search = parseLibrarySearch({ view: 'untagged' });
		expect(buildQueryAST(search, { tagNames: ['winter', 'cabin'] })).toEqual({
			schema_version: 1,
			scope: { kind: 'library' },
			all: [{ field: 'tags', op: 'lacks', value: ['cabin', 'winter'] }],
			any: [],
			none: [],
		});
	});

	it('Untagged skips the condition when the tag list is empty or not yet loaded', () => {
		const search = parseLibrarySearch({ view: 'untagged' });
		const bare = buildQueryAST(parseLibrarySearch({}));
		expect(buildQueryAST(search, { tagNames: [] })).toEqual(bare);
		expect(buildQueryAST(search, {})).toEqual(bare);
	});

	it('appends smart conditions to the items key alongside the other conds', () => {
		const search = parseLibrarySearch({ view: 'untagged', q: 'lake' });
		const smart = itemsQueryKey(search, { tagNames: ['sun'] });
		const plain = itemsQueryKey(parseLibrarySearch({ q: 'lake' }));
		expect(smart).not.toEqual(plain);
		const ast = smart[1] as QueryAST;
		expect(ast.all).toEqual([
			{ field: 'keyword', op: 'contains', value: 'lake' },
			{ field: 'tags', op: 'lacks', value: ['sun'] },
		]);
	});

	it('a non-gallery view counts as an active filter; gallery does not', () => {
		expect(hasActiveFilters(parseLibrarySearch({ view: 'untagged' }))).toBe(
			true
		);
		expect(
			hasActiveFilters(parseLibrarySearch({ view: 'uncategorized' }))
		).toBe(true);
		expect(hasActiveFilters(parseLibrarySearch({ view: 'gallery' }))).toBe(
			false
		);
	});

	it('clearing every filter returns to the gallery view', () => {
		expect(clearFiltersPatch().view).toBe('gallery');
	});
});

describe('selection patches (sheet-open quirks)', () => {
	it('toggling off the last selected item drops the tab (no empty sheet)', () => {
		const search = parseLibrarySearch({
			selectedItem: ITEM_A,
			inspectorTab: 'properties',
		});
		const patch = selectionTogglePatch(search, new Set([ITEM_A]), ITEM_A);
		expect(patch.selectedItem).toBeUndefined();
		expect(patch.inspectorTab).toBeUndefined();
	});

	it('toggling off one of several keeps the tab and the URL selection', () => {
		const search = parseLibrarySearch({
			selectedItem: ITEM_A,
			inspectorTab: 'filter',
		});
		const patch = selectionTogglePatch(
			search,
			new Set([ITEM_A, ITEM_B]),
			ITEM_B
		);
		expect(patch.selectedItem).toBe(ITEM_A);
		expect(patch.inspectorTab).toBe('filter');
	});

	it('toggling on selects it and opens the tab', () => {
		const search = parseLibrarySearch({});
		const patch = selectionTogglePatch(search, new Set(), ITEM_A);
		expect(patch.selectedItem).toBe(ITEM_A);
		expect(patch.inspectorTab).toBe('properties');
	});

	it('clearSelection clears tab presence too', () => {
		expect(clearSelectionPatch()).toEqual({
			selectedItem: undefined,
			inspectorTab: undefined,
		});
	});

	it('clearFilters retains selectedItem (selection is not a filter)', () => {
		const search = parseLibrarySearch({
			q: 'lake',
			tags: 'cabin',
			selectedItem: ITEM_A,
			inspectorTab: 'properties',
		});
		const params = toSearchParams({ ...search, ...clearFiltersPatch() });
		expect(params.q).toBeUndefined();
		expect(params.tags).toBeUndefined();
		expect(params.selectedItem).toBe(ITEM_A);
		expect(params.inspectorTab).toBe('properties');
	});
});
