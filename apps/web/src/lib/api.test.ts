// @vitest-environment jsdom
import type { JobsStatusResponse } from '@nagame/api-client';
import { afterEach, describe, expect, it } from 'vitest';
import {
	facetsQueryOptions,
	jobsStatusQueryOptions,
	libraryCountQueryOptions,
	thumbTierForSize,
	trashFacetsQueryOptions,
	trashSearchQueryOptions,
	untaggedCountQueryOptions,
} from './api';
import type { QueryAST } from './search-params';
import { parseLibrarySearch } from './search-params';
import { parseTrashSearch, trashQueryAST } from './trash-search';

type FakeQuery = {
	state: { data: JobsStatusResponse | undefined; dataUpdatedAt: number };
};

/** Payload with one lane at the given counts. */
function payload(counts: Record<string, number>): JobsStatusResponse {
	return { lanes: [{ lane: 'light', paused: false, counts }] };
}

/** One stable fake Query (identity matters: the tracker keys on it). */
function fakeQuery(): FakeQuery {
	return { state: { data: undefined, dataUpdatedAt: 0 } };
}

/** The option's refetchInterval callback, widened to the fake Query shape. */
function intervalFn(): (query: FakeQuery) => number | false {
	const options = jobsStatusQueryOptions();
	return options.refetchInterval as unknown as (
		query: FakeQuery
	) => number | false;
}

/** Point the fake query at a poll result and ask for the next interval. */
function poll(
	query: FakeQuery,
	fn: (query: FakeQuery) => number | false,
	data: JobsStatusResponse,
	dataUpdatedAt: number
): number | false {
	query.state = { data, dataUpdatedAt };
	return fn(query);
}

/** Stub document.visibilityState for the hidden-tab guard. */
function setVisibility(state: string): void {
	Object.defineProperty(document, 'visibilityState', {
		configurable: true,
		get: () => state,
	});
}

afterEach(() => {
	setVisibility('visible');
});

describe('jobsStatusQueryOptions polling (#38)', () => {
	it('never polls in background by default', () => {
		expect(jobsStatusQueryOptions().refetchIntervalInBackground).toBe(false);
	});

	it('backs off 2s→4s→8s→15s on stagnant polls and resets on change', () => {
		const query = fakeQuery();
		const fn = intervalFn();
		const active = payload({ queued: 1, done: 0 });
		expect(poll(query, fn, active, 1000)).toBe(2000);
		// Recomputing for the same data must not double-count the poll.
		expect(fn(query)).toBe(2000);
		expect(poll(query, fn, active, 2000)).toBe(4000);
		expect(poll(query, fn, active, 3000)).toBe(8000);
		expect(poll(query, fn, active, 4000)).toBe(15_000);
		expect(poll(query, fn, active, 5000)).toBe(15_000);
		// Counts changed → straight back to 2s.
		expect(poll(query, fn, payload({ queued: 0, running: 1 }), 6000)).toBe(
			2000
		);
	});

	it('rests when no lane is active', () => {
		const query = fakeQuery();
		const fn = intervalFn();
		expect(poll(query, fn, payload({ done: 3 }), 1000)).toBe(false);
		expect(poll(query, fn, payload({}), 2000)).toBe(false);
	});

	it('explicitly pauses while the tab is hidden', () => {
		const query = fakeQuery();
		const fn = intervalFn();
		setVisibility('hidden');
		expect(poll(query, fn, payload({ running: 1 }), 1000)).toBe(false);
		setVisibility('visible');
		expect(poll(query, fn, payload({ running: 1 }), 2000)).toBe(2000);
	});
});

describe('smart-view query options (#57)', () => {
	it('facets key carries the Smart view conditions and the gate', () => {
		const options = facetsQueryOptions(
			parseLibrarySearch({ view: 'untagged' }),
			{ tagNames: ['sun'] },
			false
		);
		const ast = options.queryKey[1] as QueryAST;
		expect(ast.all).toEqual([{ field: 'tags', op: 'lacks', value: ['sun'] }]);
		expect(options.enabled).toBe(false);
		expect(
			facetsQueryOptions(parseLibrarySearch({ view: 'untagged' }), {
				tagNames: ['sun'],
			}).queryKey
		).not.toEqual(facetsQueryOptions(parseLibrarySearch({})).queryKey);
	});

	it('Untagged count is enabled only once tag names exist', () => {
		expect(untaggedCountQueryOptions([]).enabled).toBe(false);
		const options = untaggedCountQueryOptions(['sun', 'cabin']);
		expect(options.enabled).toBe(true);
		const ast = options.queryKey[2] as QueryAST;
		expect(ast.all).toEqual([
			{ field: 'tags', op: 'lacks', value: ['cabin', 'sun'] },
		]);
	});
});

describe('empty-inspector stats counts (#59)', () => {
	it('keys every count under the items-list prefix for invalidation', () => {
		expect(libraryCountQueryOptions(parseLibrarySearch({})).queryKey[0]).toBe(
			'items.list'
		);
		expect(untaggedCountQueryOptions(['sun']).queryKey[0]).toBe('items.list');
	});

	it('Items counts the unfiltered library with an empty AST', () => {
		const options = libraryCountQueryOptions(parseLibrarySearch({}));
		expect((options.queryKey[2] as QueryAST).all).toEqual([]);
	});

	it('Favorites counts favorite-is-true with its own query', () => {
		const items = libraryCountQueryOptions(parseLibrarySearch({}));
		const favorites = libraryCountQueryOptions(
			parseLibrarySearch({ favorite: 'yes' })
		);
		expect((favorites.queryKey[2] as QueryAST).all).toEqual([
			{ field: 'favorite', op: 'is', value: true },
		]);
		expect(favorites.queryKey).not.toEqual(items.queryKey);
	});
});

describe('trash query options (#63)', () => {
	it('keys pages under the trash-list prefix with AST, sort, limit and offset', () => {
		const search = parseTrashSearch({ q: 'lake', sort: 'title_asc' });
		const options = trashSearchQueryOptions(search, 50, 100);
		expect(options.queryKey).toEqual([
			'trash.list',
			'page',
			trashQueryAST(search),
			'title_asc',
			50,
			100,
		]);
		expect(
			trashSearchQueryOptions(parseTrashSearch({ q: 'lake' }), 50, 100).queryKey
		).not.toEqual(
			trashSearchQueryOptions(parseTrashSearch({}), 50, 100).queryKey
		);
	});

	it('keys facets under the trash-list prefix so empty/restore refresh them', () => {
		const search = parseTrashSearch({ type: 'image' });
		const options = trashFacetsQueryOptions(search);
		expect(options.queryKey).toEqual([
			'trash.list',
			'facets',
			trashQueryAST(search),
		]);
		expect(options.queryKey).not.toEqual(
			trashSearchQueryOptions(search, 50, 0).queryKey
		);
	});
});

describe('thumbTierForSize (#47)', () => {
	it('picks the smallest long-edge tier covering the tile box at 1x', () => {
		// Square/portrait tiles at density 180 render ~180px long edge:
		// thumb256 suffices (the old height-only rule served thumb512).
		expect(thumbTierForSize(180, 180, 1)).toBe('thumb256');
		expect(thumbTierForSize(102, 180, 1)).toBe('thumb256');
		// Landscape at density 180 renders ~320px wide.
		expect(thumbTierForSize(320, 180, 1)).toBe('thumb512');
		// Square at density 320 renders 320px: thumb512, not thumb1024.
		expect(thumbTierForSize(320, 320, 1)).toBe('thumb512');
		// Landscape at density 320 renders ~570px wide: thumb1024.
		expect(thumbTierForSize(570, 320, 1)).toBe('thumb1024');
	});

	it('scales by devicePixelRatio clamped to 2x', () => {
		expect(thumbTierForSize(180, 180, 2)).toBe('thumb512');
		expect(thumbTierForSize(320, 180, 2)).toBe('thumb1024');
		// DPR above the 2x cap does not escalate further.
		expect(thumbTierForSize(180, 180, 3)).toBe('thumb512');
	});

	it('boundaries are inclusive of the tier long edge', () => {
		expect(thumbTierForSize(128, 128, 1)).toBe('thumb128');
		expect(thumbTierForSize(129, 100, 1)).toBe('thumb256');
		expect(thumbTierForSize(256, 256, 1)).toBe('thumb256');
		expect(thumbTierForSize(257, 100, 1)).toBe('thumb512');
		expect(thumbTierForSize(512, 512, 1)).toBe('thumb512');
		expect(thumbTierForSize(513, 100, 1)).toBe('thumb1024');
		expect(thumbTierForSize(50, 50, 1)).toBe('thumb128');
	});
});
