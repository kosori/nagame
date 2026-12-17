import type {
	LibrarySearch,
	LibrarySort,
	QueryAST,
	SmartViewContext,
} from './search-params';
import { buildQueryAST } from './search-params';

/** Hard cap on sequential fetchNextPage calls for one jump (#36). */
export const JUMP_MAX_PAGES = 200;

/** `Date.getTimezoneOffset` semantics: minutes to add to local time to get UTC. */
export type TimezoneOffsetMinutes = (atMs: number) => number;

const LOCAL_DATE_RE = /^(?<year>\d{4})-(?<month>\d{2})-(?<day>\d{2})$/u;

/**
 * UTC bounds of one picked LOCAL calendar date: `[localMidnight,
 * nextLocalMidnight)` as ISO instants. The offset is sampled at each bound
 * (refined once), so a DST flip inside the day still lands on local
 * midnights. Mexico (UTC-6) picked 2026-02-01 -> 2026-02-01T06:00Z, never
 * the UTC-midnight instant (which is still Jan 31 locally) — that is the
 * off-by-one this guards. Returns null for malformed/impossible dates
 * (e.g. 2026-02-31, caught by the UTC round-trip below).
 */
export function localDateUtcBounds(
	localDate: string,
	timezoneOffsetMinutes: TimezoneOffsetMinutes = (atMs) =>
		new Date(atMs).getTimezoneOffset()
): { startIso: string; endExclusiveIso: string } | null {
	const match = LOCAL_DATE_RE.exec(localDate);
	if (!match) {
		return null;
	}
	const year = Number(match.groups?.year);
	const month = Number(match.groups?.month);
	const day = Number(match.groups?.day);
	const utcMidnight = Date.UTC(year, month - 1, day);
	const roundTrip = new Date(utcMidnight);
	if (
		roundTrip.getUTCFullYear() !== year ||
		roundTrip.getUTCMonth() !== month - 1 ||
		roundTrip.getUTCDate() !== day
	) {
		return null;
	}
	/** Local midnight (as a UTC instant) for a UTC-midnight approximation. */
	const localMidnight = (approxUtcMidnight: number): number => {
		const firstPass =
			approxUtcMidnight + timezoneOffsetMinutes(approxUtcMidnight) * 60_000;
		return approxUtcMidnight + timezoneOffsetMinutes(firstPass) * 60_000;
	};
	return {
		startIso: new Date(localMidnight(utcMidnight)).toISOString(),
		endExclusiveIso: new Date(
			localMidnight(Date.UTC(year, month - 1, day + 1))
		).toISOString(),
	};
}

/** True for the created_* sorts jump-to-date is meaningful under (#36). */
export function isCreatedSort(sort: LibrarySort): boolean {
	return sort === 'created_asc' || sort === 'created_desc';
}

export type JumpResolvePlan = {
	query: QueryAST;
	sort: 'created_asc';
	limit: 1;
};

export type JumpPlanResult =
	| { ok: true; plan: JumpResolvePlan }
	| { ok: false; reason: 'title-sort' | 'invalid-date' };

export type JumpResolveResult =
	| { kind: 'found'; targetId: string }
	| { kind: 'title-sort' }
	| { kind: 'invalid-date' }
	| { kind: 'no-target' };

/**
 * Plan the one-off resolve query for a jump: the CURRENT search AST
 * (active filters, Smart view conditions and folder scope, EXCLUDING the
 * `after` filter) plus a `date_added gte <UTC start of the picked local
 * date>` cond, sorted `created_asc` limit 1 — so the server itself returns
 * the first Item at/after the picked date under the active filters, no
 * paging needed to resolve. The `after` filter is excluded correct-by-construction:
 * its date-only value is interpreted server-side as 00:00Z, which east
 * of UTC is AFTER local midnight and would filter out Items that fall
 * on the picked local date; the local-midnight bound alone is the
 * jump's intent.
 *
 * Created/imported coincidence (documented assumption, #36): the jump
 * targets the `created_at` sort column, but the only date field the
 * search API exposes for filtering is `date_added`, which the server
 * maps to `imported_at`. Ingest sets `created_at = imported_at = now`
 * for every Item (ingest.py), so bound-filtering on `imported_at` and
 * then sorting/first-picking by `created_at` coincide in practice. If a
 * future backfill ever separates the two columns, this resolve needs a
 * dedicated created_at date field on the server instead.
 *
 * Title sorts have no chronological position for the picked date, so
 * they plan nothing (the caller shows the notice no-op).
 */
export function planJumpResolve(
	search: LibrarySearch,
	localDate: string,
	timezoneOffsetMinutes?: TimezoneOffsetMinutes,
	smart?: SmartViewContext
): JumpPlanResult {
	if (!isCreatedSort(search.sort)) {
		return { ok: false, reason: 'title-sort' };
	}
	const bounds = localDateUtcBounds(localDate, timezoneOffsetMinutes);
	if (!bounds) {
		return { ok: false, reason: 'invalid-date' };
	}
	const ast = buildQueryAST({ ...search, after: undefined }, smart);
	return {
		ok: true,
		plan: {
			query: {
				...ast,
				all: [
					...ast.all,
					{ field: 'date_added', op: 'gte', value: bounds.startIso },
				],
			},
			sort: 'created_asc',
			limit: 1,
		},
	};
}

/**
 * Resolve the jump target id with one fetch (injected so the seam tests
 * without network). Title sorts and invalid dates never fetch.
 */
export async function resolveJumpTarget(args: {
	search: LibrarySearch;
	localDate: string;
	timezoneOffsetMinutes?: TimezoneOffsetMinutes;
	smart?: SmartViewContext;
	fetchFirstItemId: (
		query: QueryAST,
		sort: LibrarySort
	) => Promise<string | null>;
}): Promise<JumpResolveResult> {
	const planned = planJumpResolve(
		args.search,
		args.localDate,
		args.timezoneOffsetMinutes,
		args.smart
	);
	if (!planned.ok) {
		return { kind: planned.reason };
	}
	const targetId = await args.fetchFirstItemId(
		planned.plan.query,
		planned.plan.sort
	);
	return targetId ? { kind: 'found', targetId } : { kind: 'no-target' };
}

export type JumpLoopOutcome = 'found' | 'exhausted' | 'cancelled' | 'cap';

export type JumpPage = {
	hasNextPage: boolean;
	itemIds: readonly string[];
};

/**
 * Sequentially fetch next pages until the resolved target is among the
 * loaded items (the gallery only scrolls once it is). Cancellation is
 * polled through `isCancelled` (generation counter in the caller)
 * before the first fetch and after every fetch, so a superseded jump
 * stops promptly and never scrolls. Bounded by `maxPages` fetches:
 * breaching surfaces 'cap' (the caller shows a notice, never silent).
 */
export async function pageUntilJumpTarget(args: {
	targetId: string;
	initialItemIds?: readonly string[];
	fetchNextPage: () => Promise<JumpPage>;
	isCancelled: () => boolean;
	maxPages?: number;
}): Promise<JumpLoopOutcome> {
	if (args.initialItemIds?.includes(args.targetId)) {
		return 'found';
	}
	const maxPages = args.maxPages ?? JUMP_MAX_PAGES;
	let fetched = 0;
	let lastHasNextPage: boolean | null = null;
	while (fetched < maxPages) {
		fetched += 1;
		if (args.isCancelled()) {
			return 'cancelled';
		}
		// biome-ignore lint/performance/noAwaitInLoops: cursor pages are sequential by design (each page's cursor comes from the previous)
		const page = await args.fetchNextPage();
		if (args.isCancelled()) {
			return 'cancelled';
		}
		if (page.itemIds.includes(args.targetId)) {
			return 'found';
		}
		lastHasNextPage = page.hasNextPage;
		if (!page.hasNextPage) {
			return 'exhausted';
		}
	}
	if (args.isCancelled()) {
		return 'cancelled';
	}
	// Cap only when another page existed at the cap; a final page with
	// no next page already returned 'exhausted' inside the loop.
	return lastHasNextPage === false ? 'exhausted' : 'cap';
}
