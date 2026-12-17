import type {
	FacetEntry,
	FacetsResponse,
	FolderResponse,
	TagResponse,
} from '@nagame/api-client';
import { en } from './en';
import type { InspectorMode } from './inspector';
import type { LibraryInspectorTab, LibrarySearch } from './search-params';

/**
 * Shell view state (three-pane app chrome): the pure pieces behind the
 * sidebar/topbar/inspector frame. Sidebar collapse, inspector collapse and
 * gallery captions are local view state persisted in local storage — never
 * URL search and never a query key (spec #53), so a layout choice cannot
 * change a request.
 */

export const SIDEBAR_COLLAPSED_KEY = 'nagame.sidebar-collapsed';
export const INSPECTOR_COLLAPSED_KEY = 'nagame.inspector-collapsed';
export const GALLERY_CAPTIONS_KEY = 'nagame.gallery-captions';

/** Initial gallery density (target row height in px). */
export const DEFAULT_DENSITY = 180;

/** Sidebar presentation: an off-canvas drawer below 768, a panel above it. */
export type SidebarMode = 'drawer' | 'panel';

/** 768 px is the CSS `md` breakpoint the shell's utilities use. */
export const SIDEBAR_DRAWER_BREAKPOINT = 768;

/**
 * Sidebar mode for a viewport width (#65): below 768 the sidebar is an
 * off-canvas drawer (never a rail), from 768 up it is the panel that the
 * persisted collapse flag turns into the 64 px rail.
 */
export function sidebarModeForWidth(width: number): SidebarMode {
	return width < SIDEBAR_DRAWER_BREAKPOINT ? 'drawer' : 'panel';
}

/** Stored boolean flag; a missing, unreadable or malformed value reads the fallback. */
export function readStoredFlag(key: string, fallback = false): boolean {
	if (typeof window === 'undefined') {
		return fallback;
	}
	try {
		const raw = window.localStorage.getItem(key);
		if (raw === null) {
			return fallback;
		}
		return raw === 'true';
	} catch {
		return fallback;
	}
}

/**
 * Persist a boolean flag. Best-effort: a storage failure (private mode,
 * quota) reports `false` so the caller keeps the layout session-only.
 */
export function writeStoredFlag(key: string, value: boolean): boolean {
	if (typeof window === 'undefined') {
		return false;
	}
	try {
		window.localStorage.setItem(key, value ? 'true' : 'false');
		return true;
	} catch {
		return false;
	}
}

/**
 * One visibility rule (#59): the inspector is open when a tab is present
 * and it is not collapsed. Docked always has a mounted Properties|Filter
 * pane, so only the sheet needs the URL tab as its explicit open signal;
 * a leftover docked collapse keeps a resized sheet shut until the user
 * opens it (which clears the collapse).
 */
export function inspectorOpen(input: {
	mode: InspectorMode;
	tab?: LibraryInspectorTab;
	collapsed: boolean;
}): boolean {
	if (input.collapsed) {
		return false;
	}
	return input.mode === 'docked' || Boolean(input.tab);
}

/**
 * Empty-Properties stats fetch gate (#59): only the visible docked
 * Properties pane with nothing selected needs the four cheap counts.
 */
export function inspectorStatsEnabled(input: {
	mode: InspectorMode;
	tab?: LibraryInspectorTab;
	collapsed: boolean;
	hasSelection: boolean;
}): boolean {
	return (
		input.mode === 'docked' &&
		!input.collapsed &&
		!input.hasSelection &&
		input.tab === 'properties'
	);
}

/**
 * Number of active filter constraints behind the topbar Filter badge: one
 * per keyword, tag, type, Folder, Added-after date, shape, Favorite and
 * extension constraint. Sort, Folder scope, the SmartFolder pass-through
 * and selection are not constraints, so they never inflate the badge.
 */
export function activeConstraintCount(search: LibrarySearch): number {
	return (
		(search.q ? 1 : 0) +
		search.tags.length +
		(search.type ? 1 : 0) +
		(search.folder ? 1 : 0) +
		(search.after ? 1 : 0) +
		(search.shape ? 1 : 0) +
		(search.favorite === undefined ? 0 : 1) +
		(search.ext ? 1 : 0)
	);
}

/** Topbar current-view label: Smart view name, else scoped Folder path, else All. */
export function libraryViewLabel(
	search: LibrarySearch,
	folders: readonly FolderResponse[]
): string {
	if (search.view === 'uncategorized') {
		return en.shell.uncategorized;
	}
	if (search.view === 'untagged') {
		return en.shell.untagged;
	}
	const scoped = search.folder
		? folders.find((candidate) => candidate.id === search.folder)
		: undefined;
	return scoped?.path ?? en.shell.allItems;
}

/** Library-scoped sidebar counts (#57): All, Untagged, per-Folder, per-tag. */
export type SidebarCounts = {
	all?: number;
	untagged?: number;
	folderById: ReadonlyMap<string, number>;
	tagByName: ReadonlyMap<string, number>;
};

type SidebarCountFacets = Pick<FacetsResponse, 'total' | 'folders' | 'tags'>;

/** String facet value for display/lookup purposes. */
function facetLabel(entry: FacetEntry): string {
	return typeof entry.value === 'string' ? entry.value : String(entry.value);
}

/**
 * Map the unfiltered library facets onto the sidebar (#57): Folder facet
 * values are paths, so they resolve to Folder ids through the folders
 * list; tag values are canonical names. `tags === undefined` means the
 * tag list has not succeeded, so the Untagged count stays unknown rather
 * than guessed; an empty tag registry means every Item is untagged.
 */
export function librarySidebarCounts(args: {
	facets?: SidebarCountFacets;
	folders: readonly FolderResponse[];
	tags: readonly TagResponse[] | undefined;
	untaggedCount?: number;
}): SidebarCounts {
	const folderByPath = new Map(
		args.folders.map((folder) => [folder.path, folder.id])
	);
	const folderById = new Map<string, number>();
	for (const entry of args.facets?.folders ?? []) {
		const id = folderByPath.get(facetLabel(entry));
		if (id) {
			folderById.set(id, entry.count);
		}
	}
	const tagByName = new Map<string, number>();
	for (const entry of args.facets?.tags ?? []) {
		tagByName.set(facetLabel(entry), entry.count);
	}
	const all = args.facets?.total;
	let untagged: number | undefined;
	if (args.tags !== undefined) {
		untagged = args.tags.length === 0 ? args.facets?.total : args.untaggedCount;
	}
	return { all, untagged, folderById, tagByName };
}
