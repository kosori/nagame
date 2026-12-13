import { z } from 'zod';

/**
 * Library search state lives in URL search params (Zod-validated), so a
 * search survives reloads and stays shareable within the Owner session.
 * Density and scroll offset are deliberately NOT here — they are local
 * view state and must never enter a query key (spec Frontend/UX).
 *
 * Params: q (keyword), tags (comma-separated), type, folder (Folder id;
 * scope mode `folderScope` direct|subtree, default subtree), after (ISO
 * date, jump-to-date filter), sort, view, shape (landscape|portrait|
 * square), favorite (yes|no), ext (single file extension facet).
 */

export const LIBRARY_TYPES = ['image', 'video', 'audio', 'pdf'] as const;
export type LibraryType = (typeof LIBRARY_TYPES)[number];

export const LIBRARY_FOLDER_SCOPES = ['subtree', 'direct'] as const;
export type LibraryFolderScope = (typeof LIBRARY_FOLDER_SCOPES)[number];

export const LIBRARY_SHAPES = ['landscape', 'portrait', 'square'] as const;
export type LibraryShape = (typeof LIBRARY_SHAPES)[number];

export const LIBRARY_FAVORITES = ['yes', 'no'] as const;
export type LibraryFavorite = (typeof LIBRARY_FAVORITES)[number];

export const LIBRARY_SORTS = [
	'created_desc',
	'created_asc',
	'title_asc',
	'title_desc',
] as const;
export type LibrarySort = (typeof LIBRARY_SORTS)[number];

const rawSearchSchema = z.object({
	q: z.string().trim().max(512).optional(),
	tags: z.string().trim().max(1024).optional(),
	type: z.enum(LIBRARY_TYPES).optional(),
	folder: z.string().trim().min(1).max(64).optional(),
	folderScope: z.enum(LIBRARY_FOLDER_SCOPES).optional(),
	after: z
		.string()
		.regex(/^\d{4}-\d{2}-\d{2}$/u)
		.optional(),
	sort: z.enum(LIBRARY_SORTS).optional(),
	view: z.literal('gallery').optional(),
	shape: z.enum(LIBRARY_SHAPES).optional(),
	favorite: z.enum(LIBRARY_FAVORITES).optional(),
	ext: z
		.string()
		.trim()
		.toLowerCase()
		.transform((value) => value.replace(/^\./u, ''))
		.pipe(z.string().regex(/^[a-z0-9]{1,16}$/u))
		.optional(),
});

/** Raw URL shape (all optional) — the router's search type for `/`. */
export type RawLibrarySearch = {
	q?: string;
	tags?: string;
	type?: LibraryType;
	folder?: string;
	folderScope?: LibraryFolderScope;
	after?: string;
	sort?: LibrarySort;
	view?: 'gallery';
	shape?: LibraryShape;
	favorite?: LibraryFavorite;
	ext?: string;
};

export type LibrarySearch = {
	q: string;
	tags: string[];
	type?: LibraryType;
	folder?: string;
	folderScope: LibraryFolderScope;
	after?: string;
	sort: LibrarySort;
	view: 'gallery';
	shape?: LibraryShape;
	favorite?: boolean;
	ext?: string;
};

export const DEFAULT_LIBRARY_SEARCH: LibrarySearch = {
	q: '',
	tags: [],
	folderScope: 'subtree',
	sort: 'created_desc',
	view: 'gallery',
};

/** Split a comma-separated tags param into trimmed, deduped tag names. */
function splitTags(raw: string | undefined): string[] {
	if (!raw) {
		return [];
	}
	const seen = new Set<string>();
	for (const part of raw.split(',')) {
		const tag = part.trim();
		if (tag) {
			seen.add(tag);
		}
	}
	return [...seen];
}

/**
 * Validate raw URL search params into normalized library search state.
 * Any schema failure drops to defaults rather than crashing the route:
 * a hand-typed bad param must never brick the gallery.
 */
export function parseLibrarySearch(
	raw: Record<string, unknown>
): LibrarySearch {
	const parsed = rawSearchSchema.safeParse(raw);
	if (!parsed.success) {
		return { ...DEFAULT_LIBRARY_SEARCH, tags: [] };
	}
	const value = parsed.data;
	return {
		q: value.q ?? '',
		tags: splitTags(value.tags),
		type: value.type,
		folder: value.folder,
		folderScope: value.folderScope ?? 'subtree',
		after: value.after,
		sort: value.sort ?? 'created_desc',
		view: 'gallery',
		shape: value.shape,
		favorite: value.favorite ? value.favorite === 'yes' : undefined,
		ext: value.ext,
	};
}

/**
 * Validate raw router search into the raw URL shape (all optional).
 * Invalid input drops to `{}`; `parseLibrarySearch` then applies
 * defaults. Keeping the route type all-optional lets links to `/`
 * omit search entirely.
 */
export function rawLibrarySearch(
	raw: Record<string, unknown>
): RawLibrarySearch {
	const parsed = rawSearchSchema.safeParse(raw);
	return parsed.success ? { ...parsed.data } : {};
}

export type QueryCond = { field: string; op: string; value: unknown };

export type QueryAST = {
	schema_version: 1;
	scope: { kind: 'library' } | { kind: 'subtree'; folder_id: string };
	all: QueryCond[];
	any: QueryCond[];
	none: QueryCond[];
};

/** Build the canonical Query AST (#9) for a normalized library search. */
export function buildQueryAST(search: LibrarySearch): QueryAST {
	const all: QueryCond[] = [];
	if (search.q) {
		all.push({ field: 'keyword', op: 'contains', value: search.q });
	}
	if (search.tags.length > 0) {
		all.push({ field: 'tags', op: 'any', value: [...search.tags].sort() });
	}
	if (search.type) {
		all.push({ field: 'type', op: 'is', value: search.type });
	}
	if (search.shape) {
		all.push({ field: 'shape', op: 'is', value: search.shape });
	}
	if (search.favorite !== undefined) {
		all.push({ field: 'favorite', op: 'is', value: search.favorite });
	}
	if (search.ext) {
		all.push({ field: 'ext', op: 'is', value: search.ext });
	}
	if (search.after) {
		all.push({ field: 'date_added', op: 'gte', value: search.after });
	}
	// Folder scoping (P4): subtree = scope subtree (membership anywhere in
	// the tree); direct = library scope + folder `in` cond (direct members
	// only). The AST also supports `in_subtree` as a cond equivalent.
	if (search.folder && search.folderScope === 'direct') {
		all.push({ field: 'folder', op: 'in', value: [search.folder] });
	}
	return {
		schema_version: 1,
		scope:
			search.folder && search.folderScope !== 'direct'
				? { kind: 'subtree', folder_id: search.folder }
				: { kind: 'library' },
		all,
		any: [],
		none: [],
	};
}

/**
 * Query-key factory for item lists: normalized AST + sort only.
 * Density/view are view state and never part of the key, so changing
 * density re-renders from cache instead of refetching.
 */
export function itemsQueryKey(search: LibrarySearch): readonly unknown[] {
	return ['items.list', buildQueryAST(search), search.sort] as const;
}

/** True when any facet/keyword constraint narrows the library. */
export function hasActiveFilters(search: LibrarySearch): boolean {
	return Boolean(
		search.q ||
			search.tags.length > 0 ||
			search.type ||
			search.folder ||
			search.after ||
			search.shape ||
			search.favorite !== undefined ||
			search.ext
	);
}

/** Add a tag when absent, remove it when present, without mutating input. */
export function toggleTag(tags: readonly string[], tag: string): string[] {
	return tags.includes(tag) ? tags.filter((t) => t !== tag) : [...tags, tag];
}

/**
 * Serialize normalized state back to URL params, omitting defaults so
 * the bare library URL stays `/`. Typing uses replace+debounce (the
 * caller decides), facet/open changes push history.
 */
export function toSearchParams(search: LibrarySearch): RawLibrarySearch {
	return {
		q: search.q || undefined,
		tags: search.tags.length > 0 ? search.tags.join(',') : undefined,
		type: search.type,
		folder: search.folder,
		folderScope: search.folderScope === 'direct' ? 'direct' : undefined,
		after: search.after,
		sort: search.sort === 'created_desc' ? undefined : search.sort,
		view: undefined,
		shape: search.shape,
		favorite:
			search.favorite === undefined
				? undefined
				: search.favorite
					? 'yes'
					: 'no',
		ext: search.ext,
	};
}

/**
 * Jump-to-date target (P4): the chronologically first Item at/after the
 * date within the LOADED items (smallest `created_at` whose UTC date is
 * >= `after`). Best-effort limitation: items beyond the loaded pages are
 * not fetched for the jump — the gallery scrolls to this target only
 * when it is already loaded; otherwise there is no scroll.
 */
export function firstItemAtOrAfter<
	T extends { id: string; created_at: string },
>(items: readonly T[], after: string): T | null {
	let best: T | null = null;
	for (const item of items) {
		if (item.created_at.slice(0, 10) < after) {
			continue;
		}
		if (best === null || item.created_at < best.created_at) {
			best = item;
		}
	}
	return best;
}
