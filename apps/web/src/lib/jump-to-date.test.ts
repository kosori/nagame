import { describe, expect, it, vi } from 'vitest';
import {
	isCreatedSort,
	JUMP_MAX_PAGES,
	localDateUtcBounds,
	pageUntilJumpTarget,
	planJumpResolve,
	resolveJumpTarget,
} from './jump-to-date';
import type { LibrarySearch, QueryAST } from './search-params';
import { parseLibrarySearch } from './search-params';

describe('localDateUtcBounds', () => {
	it('converts a picked local date in UTC-6 (owner) to UTC bounds without off-by-one', () => {
		// America/Mexico_City is UTC-6 year-round since DST abolition;
		// getTimezoneOffset() semantics: minutes to ADD to local to get UTC.
		const bounds = localDateUtcBounds('2026-02-01', () => 360);
		expect(bounds).toEqual({
			startIso: '2026-02-01T06:00:00.000Z',
			endExclusiveIso: '2026-02-02T06:00:00.000Z',
		});
	});

	it('converts a picked local date east of UTC (UTC+10) to the previous UTC day', () => {
		const bounds = localDateUtcBounds('2026-02-01', () => -600);
		expect(bounds).toEqual({
			startIso: '2026-01-31T14:00:00.000Z',
			endExclusiveIso: '2026-02-01T14:00:00.000Z',
		});
	});

	it('keeps UTC as-is and rolls month/year boundaries forward', () => {
		expect(localDateUtcBounds('2026-12-31', () => 0)).toEqual({
			startIso: '2026-12-31T00:00:00.000Z',
			endExclusiveIso: '2027-01-01T00:00:00.000Z',
		});
	});

	it('returns null for malformed or impossible local dates', () => {
		expect(localDateUtcBounds('2026-2-1', () => 360)).toBeNull();
		expect(localDateUtcBounds('2026-02-31', () => 360)).toBeNull();
		expect(localDateUtcBounds('not-a-date', () => 360)).toBeNull();
		expect(localDateUtcBounds('', () => 360)).toBeNull();
	});
});

describe('planJumpResolve / resolveJumpTarget', () => {
	it('isCreatedSort accepts created sorts and rejects title sorts', () => {
		expect(isCreatedSort('created_asc')).toBe(true);
		expect(isCreatedSort('created_desc')).toBe(true);
		expect(isCreatedSort('title_asc')).toBe(false);
		expect(isCreatedSort('title_desc')).toBe(false);
	});

	it('plan keeps active filters, adds the UTC-bound date_added cond, sorts created_asc', () => {
		const search = parseLibrarySearch({
			q: 'lake',
			tags: 'cabin',
			type: 'image',
			sort: 'created_desc',
			after: '2026-02-01',
		});
		const result = planJumpResolve(search, '2026-02-01', () => 360);
		expect(result.ok).toBe(true);
		if (!result.ok) {
			throw new Error('unreachable');
		}
		expect(result.plan.sort).toBe('created_asc');
		expect(result.plan.limit).toBe(1);
		expect(result.plan.query.all).toContainEqual({
			field: 'keyword',
			op: 'contains',
			value: 'lake',
		});
		expect(result.plan.query.all).toContainEqual({
			field: 'tags',
			op: 'any',
			value: ['cabin'],
		});
		expect(result.plan.query.all).toContainEqual({
			field: 'type',
			op: 'is',
			value: 'image',
		});
		// The after FILTER (date-only, server 00:00Z) is EXCLUDED from the
		// resolve AST: only the jump bound (picked local date as a UTC
		// instant) applies — east of UTC its 00:00Z bound would filter
		// out items that are on the picked local date.
		expect(result.plan.query.all).not.toContainEqual({
			field: 'date_added',
			op: 'gte',
			value: '2026-02-01',
		});
		expect(result.plan.query.all).toContainEqual({
			field: 'date_added',
			op: 'gte',
			value: '2026-02-01T06:00:00.000Z',
		});
	});

	it('UTC+14: resolve bound is local midnight, not the after 00:00Z bound', () => {
		const search = parseLibrarySearch({
			sort: 'created_asc',
			after: '2026-02-01',
		});
		const result = planJumpResolve(search, '2026-02-01', () => -840);
		expect(result.ok).toBe(true);
		if (!result.ok) {
			throw new Error('unreachable');
		}
		const bounds = result.plan.query.all.filter(
			(cond) => cond.field === 'date_added'
		);
		expect(bounds).toEqual([
			{ field: 'date_added', op: 'gte', value: '2026-01-31T10:00:00.000Z' },
		]);
	});

	it('plan preserves folder subtree scope from the active search', () => {
		const search = parseLibrarySearch({
			folder: '01J00000000000000000000000',
		});
		const result = planJumpResolve(search, '2026-02-01', () => 0);
		expect(result.ok).toBe(true);
		if (!result.ok) {
			throw new Error('unreachable');
		}
		expect(result.plan.query.scope).toEqual({
			kind: 'subtree',
			folder_id: '01J00000000000000000000000',
		});
	});

	it('plan carries the active Smart view conditions (#57)', () => {
		const uncategorized = planJumpResolve(
			parseLibrarySearch({ view: 'uncategorized', sort: 'created_asc' }),
			'2026-02-01',
			() => 0,
			{ folderIds: ['f2', 'f1'] }
		);
		expect(uncategorized.ok).toBe(true);
		if (!uncategorized.ok) {
			throw new Error('unreachable');
		}
		expect(uncategorized.plan.query.all).toContainEqual({
			field: 'folder',
			op: 'not_in',
			value: ['f1', 'f2'],
		});

		const untagged = planJumpResolve(
			parseLibrarySearch({ view: 'untagged', sort: 'created_asc' }),
			'2026-02-01',
			() => 0,
			{ tagNames: ['sun'] }
		);
		expect(untagged.ok).toBe(true);
		if (!untagged.ok) {
			throw new Error('unreachable');
		}
		expect(untagged.plan.query.all).toContainEqual({
			field: 'tags',
			op: 'lacks',
			value: ['sun'],
		});
	});

	it('resolve fetches with the same Smart view conditions as the gallery', async () => {
		const fetchFirstItemId = vi.fn(
			async (_query: QueryAST, _sort: string): Promise<string | null> =>
				'target-1'
		);
		await resolveJumpTarget({
			search: parseLibrarySearch({ sort: 'created_desc', view: 'untagged' }),
			localDate: '2026-02-01',
			timezoneOffsetMinutes: () => 360,
			smart: { tagNames: ['sun'] },
			fetchFirstItemId,
		});
		const [query] = fetchFirstItemId.mock.calls[0] as [QueryAST, string];
		expect(query.all).toContainEqual({
			field: 'tags',
			op: 'lacks',
			value: ['sun'],
		});
	});

	it('title sorts plan no resolve (notice no-op at the UI layer)', () => {
		for (const sort of ['title_asc', 'title_desc'] as const) {
			const search = parseLibrarySearch({ sort });
			expect(planJumpResolve(search, '2026-02-01', () => 360)).toEqual({
				ok: false,
				reason: 'title-sort',
			});
		}
	});

	it('invalid picked date plans no resolve', () => {
		const search = parseLibrarySearch({});
		expect(planJumpResolve(search, '2026-02-31', () => 360)).toEqual({
			ok: false,
			reason: 'invalid-date',
		});
	});

	it('resolve returns the first item id for both created sorts, fetching once', async () => {
		await Promise.all(
			(['created_asc', 'created_desc'] as const).map(async (sort) => {
				const fetchFirstItemId = vi.fn(
					async (_query: QueryAST, _sort: string): Promise<string | null> =>
						'target-1'
				);
				const search: LibrarySearch = parseLibrarySearch({ sort });
				const result = await resolveJumpTarget({
					search,
					localDate: '2026-02-01',
					timezoneOffsetMinutes: () => 360,
					fetchFirstItemId,
				});
				expect(result).toEqual({ kind: 'found', targetId: 'target-1' });
				expect(fetchFirstItemId).toHaveBeenCalledTimes(1);
				const [query, usedSort] = fetchFirstItemId.mock.calls[0] as [
					QueryAST,
					string,
				];
				expect(usedSort).toBe('created_asc');
				expect(query.all).toContainEqual({
					field: 'date_added',
					op: 'gte',
					value: '2026-02-01T06:00:00.000Z',
				});
			})
		);
	});

	it('resolve does not fetch under title sorts', async () => {
		const fetchFirstItemId = vi.fn(async (): Promise<string | null> => 'x');
		const search = parseLibrarySearch({ sort: 'title_asc' });
		await expect(
			resolveJumpTarget({
				search,
				localDate: '2026-02-01',
				fetchFirstItemId,
			})
		).resolves.toEqual({ kind: 'title-sort' });
		expect(fetchFirstItemId).not.toHaveBeenCalled();
	});

	it('resolve reports no-target when nothing is at/after the picked date', async () => {
		const fetchFirstItemId = vi.fn(async (): Promise<string | null> => null);
		const search = parseLibrarySearch({ sort: 'created_desc' });
		await expect(
			resolveJumpTarget({
				search,
				localDate: '2026-02-01',
				timezoneOffsetMinutes: () => 360,
				fetchFirstItemId,
			})
		).resolves.toEqual({ kind: 'no-target' });
	});
});

describe('pageUntilJumpTarget', () => {
	it('caps the jump loop at 200 pages by default', () => {
		expect(JUMP_MAX_PAGES).toBe(200);
	});

	it('found immediately when the target is already loaded (no fetch)', async () => {
		const fetchNextPage = vi.fn(async () => ({
			hasNextPage: true,
			itemIds: ['a'],
		}));
		await expect(
			pageUntilJumpTarget({
				targetId: 'a',
				initialItemIds: ['a', 'b'],
				fetchNextPage,
				isCancelled: () => false,
			})
		).resolves.toBe('found');
		expect(fetchNextPage).not.toHaveBeenCalled();
	});

	it('found after sequential fetches bring the target into the loaded items', async () => {
		const pages = [
			{ hasNextPage: true, itemIds: ['a', 'b'] },
			{ hasNextPage: true, itemIds: ['a', 'b', 'target'] },
		];
		const fetchNextPage = vi.fn(
			async () => pages.shift() as (typeof pages)[number]
		);
		await expect(
			pageUntilJumpTarget({
				targetId: 'target',
				initialItemIds: ['a'],
				fetchNextPage,
				isCancelled: () => false,
			})
		).resolves.toBe('found');
		expect(fetchNextPage).toHaveBeenCalledTimes(2);
	});

	it('exhausted when pages run out before the target appears', async () => {
		const fetchNextPage = vi.fn(async () => ({
			hasNextPage: false,
			itemIds: ['a', 'b'],
		}));
		await expect(
			pageUntilJumpTarget({
				targetId: 'missing',
				initialItemIds: ['a'],
				fetchNextPage,
				isCancelled: () => false,
			})
		).resolves.toBe('exhausted');
		expect(fetchNextPage).toHaveBeenCalledTimes(1);
	});

	it('cancelled before the first fetch when already cancelled', async () => {
		const fetchNextPage = vi.fn(async () => ({
			hasNextPage: true,
			itemIds: ['target'],
		}));
		await expect(
			pageUntilJumpTarget({
				targetId: 'target',
				initialItemIds: ['a'],
				fetchNextPage,
				isCancelled: () => true,
			})
		).resolves.toBe('cancelled');
		expect(fetchNextPage).not.toHaveBeenCalled();
	});

	it('cancelled when cancellation lands between fetches', async () => {
		let cancelled = false;
		const fetchNextPage = vi.fn(() => {
			cancelled = true;
			return Promise.resolve({ hasNextPage: true, itemIds: ['a', 'b'] });
		});
		await expect(
			pageUntilJumpTarget({
				targetId: 'target',
				initialItemIds: ['a'],
				fetchNextPage,
				isCancelled: () => cancelled,
			})
		).resolves.toBe('cancelled');
		expect(fetchNextPage).toHaveBeenCalledTimes(1);
	});

	it('exhausted (not cap) when the last allowed page has no next page', async () => {
		const pages = [
			{ hasNextPage: true, itemIds: ['a'] },
			{ hasNextPage: false, itemIds: ['b'] },
		];
		const fetchNextPage = vi.fn(
			async () => pages.shift() as (typeof pages)[number]
		);
		await expect(
			pageUntilJumpTarget({
				targetId: 'target',
				fetchNextPage,
				isCancelled: () => false,
				maxPages: 2,
			})
		).resolves.toBe('exhausted');
	});

	it('cap when maxPages fetches pass without finding the target', async () => {
		const fetchNextPage = vi.fn(async () => ({
			hasNextPage: true,
			itemIds: ['a', 'b', 'c'],
		}));
		await expect(
			pageUntilJumpTarget({
				targetId: 'target',
				initialItemIds: ['a'],
				fetchNextPage,
				isCancelled: () => false,
				maxPages: 3,
			})
		).resolves.toBe('cap');
		expect(fetchNextPage).toHaveBeenCalledTimes(3);
	});
});
