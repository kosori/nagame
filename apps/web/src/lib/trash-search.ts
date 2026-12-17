import { z } from 'zod';
import type {
	LibrarySearch,
	LibraryShape,
	LibraryType,
	QueryAST,
} from './search-params';
import { buildQueryAST, parseLibrarySearch } from './search-params';

/**
 * Trash search state (#63) lives in its own URL schema — never the library
 * one — because Trash has its own sort enum, no Added-after date, no Smart
 * view and no Folder scope control. Offset and selection stay local view
 * state, so a deep link cannot point at a page or a trashed Item that no
 * longer exists. Shared fields are parsed by the library schema (one
 * field-tolerant parser) and compiled by the one AST builder.
 */

export const TRASH_SORTS = [
	'deleted_desc',
	'deleted_asc',
	'title_asc',
	'title_desc',
] as const;
export type TrashSort = (typeof TRASH_SORTS)[number];

export type RawTrashSearch = {
	q?: string;
	tags?: string;
	type?: LibraryType;
	ext?: string;
	shape?: LibraryShape;
	favorite?: 'yes' | 'no';
	folder?: string;
	sort?: TrashSort;
};

export type TrashSearch = {
	q: string;
	tags: string[];
	sort: TrashSort;
	type?: LibraryType;
	ext?: string;
	shape?: LibraryShape;
	favorite?: boolean;
	folder?: string;
};

export const DEFAULT_TRASH_SEARCH: TrashSearch = {
	q: '',
	tags: [],
	sort: 'deleted_desc',
};

const sortSchema = z.enum(TRASH_SORTS);

/** Parse one field with its schema; invalid input yields `undefined`. */
function parseField<T>(schema: z.ZodType<T>, value: unknown): T | undefined {
	const parsed = schema.safeParse(value);
	return parsed.success ? parsed.data : undefined;
}

/**
 * Validate raw URL params into normalized trash search state. Shared
 * fields delegate to `parseLibrarySearch`, so one bad value drops alone
 * and a `folder` is still an Item Folder, never an AST trash scope.
 */
export function parseTrashSearch(raw: Record<string, unknown>): TrashSearch {
	const source = raw && typeof raw === 'object' ? raw : {};
	const shared = parseLibrarySearch(source);
	return {
		q: shared.q,
		tags: shared.tags,
		sort: parseField(sortSchema, source.sort) ?? DEFAULT_TRASH_SEARCH.sort,
		type: shared.type,
		ext: shared.ext,
		shape: shared.shape,
		favorite: shared.favorite,
		folder: shared.folder,
	};
}

/**
 * Serialize normalized trash search back to URL params, omitting defaults
 * so the bare Trash URL stays `/trash`. Typing uses replace+debounce;
 * facet and sort changes push history (the caller decides).
 */
export function toTrashSearchParams(search: TrashSearch): RawTrashSearch {
	const result: RawTrashSearch = {
		q: search.q || undefined,
		tags: search.tags.length > 0 ? search.tags.join(',') : undefined,
		type: search.type,
		ext: search.ext,
		shape: search.shape,
		favorite:
			search.favorite === undefined
				? undefined
				: search.favorite
					? 'yes'
					: 'no',
		folder: search.folder,
		sort: search.sort === DEFAULT_TRASH_SEARCH.sort ? undefined : search.sort,
	};
	for (const key of Object.keys(result) as (keyof RawTrashSearch)[]) {
		if (result[key] === undefined) {
			delete result[key];
		}
	}
	return result;
}

/** Validate raw router search into the raw URL shape (all optional). */
export function rawTrashSearch(raw: Record<string, unknown>): RawTrashSearch {
	return toTrashSearchParams(parseTrashSearch(raw));
}

/** The one canonical AST for a trash query: shared fields, shared builder. */
export function trashQueryAST(search: TrashSearch): QueryAST {
	const library: LibrarySearch = {
		...parseLibrarySearch({}),
		q: search.q,
		tags: search.tags,
		type: search.type,
		ext: search.ext,
		shape: search.shape,
		favorite: search.favorite,
		folder: search.folder,
	};
	return buildQueryAST(library);
}

/** True when any facet/keyword constraint narrows the trashed set. */
export function hasActiveTrashFilters(search: TrashSearch): boolean {
	return Boolean(
		search.q ||
			search.tags.length > 0 ||
			search.type ||
			search.folder ||
			search.shape ||
			search.favorite !== undefined ||
			search.ext
	);
}

/** Number of active constraints behind the topbar Filter badge. */
export function activeTrashConstraintCount(search: TrashSearch): number {
	return (
		(search.q ? 1 : 0) +
		search.tags.length +
		(search.type ? 1 : 0) +
		(search.folder ? 1 : 0) +
		(search.shape ? 1 : 0) +
		(search.favorite === undefined ? 0 : 1) +
		(search.ext ? 1 : 0)
	);
}

/** Patch dropping every trash filter; the sort is a view, not a filter. */
export function clearTrashFiltersPatch(): Partial<TrashSearch> {
	return {
		q: '',
		tags: [],
		type: undefined,
		folder: undefined,
		shape: undefined,
		favorite: undefined,
		ext: undefined,
	};
}
