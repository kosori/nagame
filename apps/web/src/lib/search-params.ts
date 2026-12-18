import { z } from 'zod';

/**
 * Library search state lives in URL search params (Zod-validated), so a
 * search survives reloads and stays shareable within the Owner session.
 * Density and scroll offset are deliberately NOT here — they are local
 * view state and must never enter a query key (spec Frontend/UX).
 *
 * Params: q (keyword), tags (comma-separated), type, folder (Folder id;
 * scope mode `folderScope` direct|subtree, default subtree), after (ISO
 * date, Added-after/imported_at FILTER — jump-to-date is a separate
 * affordance over the same picked date, see lib/jump-to-date.ts), sort,
 * view (gallery|uncategorized|untagged Smart view, omitted when gallery), shape (landscape|portrait|
 * square), favorite (yes|no), ext (single file extension facet),
 * selectedItem (singular Item id for the in-place inspector; the plural
 * `selectedItems` alias is accepted on parse only — first valid id wins,
 * bulk multi-select stays local state and never enters the URL),
 * inspectorTab (properties|filter; presence signals an open inspector
 * sheet below 1280). Selection/tab are excluded from the Query AST, the
 * items query key, and active-filter checks.
 *
 * `smartFolder` is a RAW pass-through only: never part of the normalized
 * LibrarySearch, AST, query key, or filters — parsed from the raw search
 * and preserved through `toSearchParams` so shared URLs are not silently
 * stripped. It is not executed in v1 (notice chip in the gallery).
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

export const LIBRARY_VIEWS = ['gallery', 'uncategorized', 'untagged'] as const;
export type LibraryView = (typeof LIBRARY_VIEWS)[number];

export const LIBRARY_INSPECTOR_TABS = ['properties', 'filter'] as const;
export type LibraryInspectorTab = (typeof LIBRARY_INSPECTOR_TABS)[number];

/** ULID-ish Item id: the Folder-id pattern (trim, 1–64) + id characters. */
const itemIdSchema = z
	.string()
	.trim()
	.min(1)
	.max(64)
	.regex(/^[A-Za-z0-9_-]+$/u);

/** Per-field schemas: parsing is field-tolerant (one bad field drops alone). */
const fieldSchemas = {
	q: z.string().trim().max(512),
	tags: z.string().trim().max(1024),
	type: z.enum(LIBRARY_TYPES),
	folder: z.string().trim().min(1).max(64),
	folderScope: z.enum(LIBRARY_FOLDER_SCOPES),
	after: z.string().regex(/^\d{4}-\d{2}-\d{2}$/u),
	sort: z.enum(LIBRARY_SORTS),
	view: z.enum(LIBRARY_VIEWS),
	shape: z.enum(LIBRARY_SHAPES),
	favorite: z.enum(LIBRARY_FAVORITES),
	ext: z
		.string()
		.trim()
		.toLowerCase()
		.transform((value) => value.replace(/^\./u, ''))
		.pipe(z.string().regex(/^[a-z0-9]{1,16}$/u)),
	selectedItem: itemIdSchema,
	inspectorTab: z.enum(LIBRARY_INSPECTOR_TABS),
};

/** Parse one field with its schema; invalid input yields `undefined`. */
function parseField<T>(schema: z.ZodType<T>, value: unknown): T | undefined {
	const parsed = schema.safeParse(value);
	return parsed.success ? parsed.data : undefined;
}

/** Raw source object, or `{}` for non-object router search values. */
function searchSource(raw: Record<string, unknown>): Record<string, unknown> {
	return raw && typeof raw === 'object' ? raw : {};
}

/**
 * Resolve the singular `selectedItem` from raw params: the first valid
 * id from `selectedItem`, else from the legacy plural `selectedItems`
 * comma list (deduped, order-preserving).
 */
function resolveSelectedItem(raw: Record<string, unknown>): string | undefined {
	const seen = new Set<string>();
	const candidates: string[] = [];
	for (const key of ['selectedItem', 'selectedItems']) {
		const value = raw[key];
		const parts =
			typeof value === 'string'
				? value.split(',')
				: Array.isArray(value)
					? value.flatMap((entry) =>
							typeof entry === 'string' ? entry.split(',') : []
						)
					: [];
		for (const part of parts) {
			const candidate = part.trim();
			if (candidate && !seen.has(candidate)) {
				seen.add(candidate);
				candidates.push(candidate);
			}
		}
	}
	for (const candidate of candidates) {
		const valid = parseField(itemIdSchema, candidate);
		if (valid) {
			return valid;
		}
	}
	return undefined;
}

/**
 * Raw `smartFolder` pass-through value (trimmed non-empty string), or
 * `undefined`. Never validated into normalized search state.
 */
export function smartFolderFromRaw(
	raw: Record<string, unknown>
): string | undefined {
	const value = searchSource(raw).smartFolder;
	if (typeof value !== 'string') {
		return undefined;
	}
	const trimmed = value.trim();
	return trimmed || undefined;
}

/**
 * Raw URL shape (all optional) — the router's search type for `/`.
 * `selectedItems` is a parse-only alias (never serialized); `smartFolder`
 * is a raw pass-through (never normalized into `LibrarySearch`).
 */
export type RawLibrarySearch = {
	q?: string;
	tags?: string;
	type?: LibraryType;
	folder?: string;
	folderScope?: LibraryFolderScope;
	after?: string;
	sort?: LibrarySort;
	view?: LibraryView;
	shape?: LibraryShape;
	favorite?: LibraryFavorite;
	ext?: string;
	selectedItem?: string;
	selectedItems?: string;
	inspectorTab?: LibraryInspectorTab;
	smartFolder?: string;
};

export type LibrarySearch = {
	q: string;
	tags: string[];
	type?: LibraryType;
	folder?: string;
	folderScope: LibraryFolderScope;
	after?: string;
	sort: LibrarySort;
	view: LibraryView;
	shape?: LibraryShape;
	favorite?: boolean;
	ext?: string;
	/** Single in-place inspector selection (URL); bulk stays local. */
	selectedItem?: string;
	/** Inspector tab (URL); presence = sheet-open signal below 1280. */
	inspectorTab?: LibraryInspectorTab;
};

export const DEFAULT_LIBRARY_SEARCH: LibrarySearch = {
	q: '',
	tags: [],
	folderScope: 'subtree',
	sort: 'created_desc',
	view: 'gallery',
};

/**
 * Unfiltered library search: the shared base for library-scoped reads
 * (sidebar counts, the empty-inspector Items stat) and for the sidebar's
 * library links while on Trash.
 */
export const UNFILTERED_LIBRARY_SEARCH: LibrarySearch = DEFAULT_LIBRARY_SEARCH;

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
 * Field-tolerant: each field parses independently and an invalid value
 * falls back to its default alone, so a hand-typed bad param (e.g. a
 * bogus `selectedItem`) never wipes the valid filters around it.
 */
export function parseLibrarySearch(
	raw: Record<string, unknown>
): LibrarySearch {
	const source = searchSource(raw);
	const favorite = parseField(fieldSchemas.favorite, source.favorite);
	return {
		q: parseField(fieldSchemas.q, source.q) ?? '',
		tags: splitTags(parseField(fieldSchemas.tags, source.tags)),
		type: parseField(fieldSchemas.type, source.type),
		folder: parseField(fieldSchemas.folder, source.folder),
		folderScope:
			parseField(fieldSchemas.folderScope, source.folderScope) ?? 'subtree',
		after: parseField(fieldSchemas.after, source.after),
		sort: parseField(fieldSchemas.sort, source.sort) ?? 'created_desc',
		view: parseField(fieldSchemas.view, source.view) ?? 'gallery',
		shape: parseField(fieldSchemas.shape, source.shape),
		favorite: favorite ? favorite === 'yes' : undefined,
		ext: parseField(fieldSchemas.ext, source.ext),
		selectedItem: resolveSelectedItem(source),
		inspectorTab: parseField(fieldSchemas.inspectorTab, source.inspectorTab),
	};
}

/**
 * Validate raw router search into the raw URL shape (all optional).
 * Field-tolerant like `parseLibrarySearch`: invalid fields are omitted,
 * valid neighbours survive. `smartFolder` passes through raw and the
 * plural alias normalizes to singular `selectedItem`. Keeping the route
 * type all-optional lets links to `/` omit search entirely.
 */
export function rawLibrarySearch(
	raw: Record<string, unknown>
): RawLibrarySearch {
	const source = searchSource(raw);
	const parsed = parseLibrarySearch(source);
	const result: RawLibrarySearch = {
		q: parsed.q || undefined,
		tags: parsed.tags.length > 0 ? parsed.tags.join(',') : undefined,
		type: parsed.type,
		folder: parsed.folder,
		folderScope: parsed.folderScope === 'direct' ? 'direct' : undefined,
		after: parsed.after,
		sort: parsed.sort === 'created_desc' ? undefined : parsed.sort,
		view: parsed.view === 'gallery' ? undefined : parsed.view,
		shape: parsed.shape,
		favorite:
			parsed.favorite === undefined
				? undefined
				: parsed.favorite
					? 'yes'
					: 'no',
		ext: parsed.ext,
		selectedItem: parsed.selectedItem,
		inspectorTab: parsed.inspectorTab,
		smartFolder: smartFolderFromRaw(source),
	};
	for (const key of Object.keys(result) as (keyof RawLibrarySearch)[]) {
		if (result[key] === undefined) {
			delete result[key];
		}
	}
	return result;
}

export type QueryCond = { field: string; op: string; value: unknown };

export type QueryAST = {
	schema_version: 1;
	scope: { kind: 'library' } | { kind: 'subtree'; folder_id: string };
	all: QueryCond[];
	any: QueryCond[];
	none: QueryCond[];
};

/**
 * Library data the Smart-view conditions depend on: the known Folder ids
 * (Uncategorized = in no Folder) and the known tag names (Untagged = has
 * no tag). A missing list means the corresponding query has not succeeded
 * yet, so its condition is skipped rather than guessed.
 */
export type SmartViewContext = {
	folderIds?: readonly string[];
	tagNames?: readonly string[];
};

/**
 * Extra `all` conditions for the active Smart view (#57). Guards are
 * deliberate: the API rejects `folder not_in []` and `tags lacks []`, and
 * an empty registry means every Item is uncategorized/untagged, so no
 * condition is the honest query.
 */
export function smartViewConditions(
	view: LibraryView,
	context?: SmartViewContext
): QueryCond[] {
	if (view === 'uncategorized') {
		const ids = context?.folderIds;
		if (ids && ids.length > 0) {
			return [{ field: 'folder', op: 'not_in', value: [...ids].sort() }];
		}
		return [];
	}
	if (view === 'untagged') {
		const names = context?.tagNames;
		if (names && names.length > 0) {
			return [{ field: 'tags', op: 'lacks', value: [...names].sort() }];
		}
		return [];
	}
	return [];
}

/**
 * The query fields shared by the library and Trash: the one input the AST
 * builder compiles. `LibrarySearch` and `TrashSearch` both satisfy it, so
 * the AST stays single-sourced without either schema fabricating the other.
 */
export type QueryFieldValues = {
	q: string;
	tags: readonly string[];
	type?: LibraryType;
	shape?: LibraryShape;
	favorite?: boolean;
	ext?: string;
	folder?: string;
};

/** Library-only extras the AST understands: Folder scope, date, Smart view. */
export type QueryASTInput = QueryFieldValues & {
	folderScope?: LibraryFolderScope;
	after?: string;
	view?: LibraryView;
};

/** Build the canonical Query AST (#9) for a normalized library search. */
export function buildQueryAST(
	search: QueryASTInput,
	smart?: SmartViewContext
): QueryAST {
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
	all.push(...smartViewConditions(search.view ?? 'gallery', smart));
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
export function itemsQueryKey(
	search: LibrarySearch,
	smart?: SmartViewContext
): readonly unknown[] {
	return ['items.list', buildQueryAST(search, smart), search.sort] as const;
}

/** True when any facet/keyword constraint or Smart view narrows the library. */
export function hasActiveFilters(search: LibrarySearch): boolean {
	return Boolean(
		search.q ||
			search.tags.length > 0 ||
			search.type ||
			search.folder ||
			search.after ||
			search.shape ||
			search.favorite !== undefined ||
			search.ext ||
			search.view !== 'gallery'
	);
}

/**
 * Patch for toggling one Item in the effective selection: toggling off
 * the LAST selected Item drops `inspectorTab` too, so no empty inspector
 * sheet stays open below 1280; toggling on (or off with others left)
 * keeps/opens the tab.
 */
export function selectionTogglePatch(
	search: LibrarySearch,
	effectiveSelectedIds: ReadonlySet<string>,
	itemId: string
): Partial<LibrarySearch> {
	const remaining = new Set(effectiveSelectedIds);
	if (remaining.has(itemId)) {
		remaining.delete(itemId);
	} else {
		remaining.add(itemId);
	}
	if (remaining.size === 0) {
		return { selectedItem: undefined, inspectorTab: undefined };
	}
	return {
		selectedItem: remaining.has(itemId)
			? itemId
			: search.selectedItem === itemId
				? undefined
				: search.selectedItem,
		inspectorTab: search.inspectorTab ?? 'properties',
	};
}

/** Patch clearing the selection AND tab presence (no empty sheet). */
export function clearSelectionPatch(): Partial<LibrarySearch> {
	return { selectedItem: undefined, inspectorTab: undefined };
}

/**
 * Patch dropping every filter. Selection/tab are deliberately NOT in
 * the patch: selection is not a filter, so clearing filters retains
 * the selected Item (pinned by test).
 */
export function clearFiltersPatch(): Partial<LibrarySearch> {
	return {
		q: '',
		tags: [],
		type: undefined,
		folder: undefined,
		folderScope: 'subtree',
		after: undefined,
		shape: undefined,
		favorite: undefined,
		ext: undefined,
		view: 'gallery',
	};
}

/** Add a tag when absent, remove it when present, without mutating input. */
export function toggleTag(tags: readonly string[], tag: string): string[] {
	return tags.includes(tag) ? tags.filter((t) => t !== tag) : [...tags, tag];
}

/**
 * Serialize normalized state back to URL params, omitting defaults so
 * the bare library URL stays `/`. Typing uses replace+debounce (the
 * caller decides), facet/open changes push history.
 *
 * `smartFolder` is raw pass-through only: pass it explicitly (from
 * `smartFolderFromRaw`) or carry it on the search object; either way it
 * survives the round-trip without entering normalized state.
 */
export function toSearchParams(
	search: LibrarySearch,
	smartFolder?: string
): RawLibrarySearch {
	const carried =
		smartFolder ??
		(typeof (search as { smartFolder?: unknown }).smartFolder === 'string'
			? (search as { smartFolder?: string }).smartFolder?.trim() || undefined
			: undefined);
	return {
		q: search.q || undefined,
		tags: search.tags.length > 0 ? search.tags.join(',') : undefined,
		type: search.type,
		folder: search.folder,
		folderScope: search.folderScope === 'direct' ? 'direct' : undefined,
		after: search.after,
		sort: search.sort === 'created_desc' ? undefined : search.sort,
		view: search.view === 'gallery' ? undefined : search.view,
		shape: search.shape,
		favorite:
			search.favorite === undefined
				? undefined
				: search.favorite
					? 'yes'
					: 'no',
		ext: search.ext,
		selectedItem: search.selectedItem || undefined,
		inspectorTab: search.inspectorTab,
		smartFolder: carried,
	};
}

/** Gallery search carried into the detail page plus raw pass-through. */
export type CarriedGallerySearch = {
	search: LibrarySearch;
	smartFolder?: string;
};

/**
 * Parse the gallery search carried in router state from a tile click
 * (#37: the tile Link `state.gallerySearch`). Reload/deep-link without
 * state falls back to `parseLibrarySearch({})` defaults — facet counts
 * then honestly reflect the unfiltered library instead of pretending a
 * filter context exists. Gallery selection/tab are stripped: they are
 * gallery inspector state, not detail facets, and returning via a facet
 * must not reopen that inspector.
 */
export function gallerySearchFromState(state: unknown): CarriedGallerySearch {
	const source =
		state && typeof state === 'object'
			? searchSource(
					(state as { gallerySearch?: unknown }).gallerySearch as Record<
						string,
						unknown
					>
				)
			: {};
	const parsed = parseLibrarySearch(source);
	return {
		search: {
			...parsed,
			view: 'gallery',
			selectedItem: undefined,
			inspectorTab: undefined,
		},
		smartFolder: smartFolderFromRaw(source),
	};
}

/**
 * Navigate target for a detail facet apply (#37): serialize the carried
 * gallery search patched with one facet change for `/`. Touching a facet
 * on detail leaves to the filtered gallery (push); selection/tab never
 * ride back, and the raw `smartFolder` pass-through survives untouched.
 */
export function patchedGallerySearchParams(
	search: LibrarySearch,
	patch: Partial<LibrarySearch>,
	smartFolder?: string
): RawLibrarySearch {
	return toSearchParams(
		{
			...search,
			...patch,
			selectedItem: undefined,
			inspectorTab: undefined,
		},
		smartFolder
	);
}
