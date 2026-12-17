import type { FolderResponse } from '@nagame/api-client';
import { en } from './en';
import type { LibrarySearch } from './search-params';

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

/** Topbar current-view label: the scoped Folder path, else All items. */
export function libraryViewLabel(
	search: LibrarySearch,
	folders: readonly FolderResponse[]
): string {
	const scoped = search.folder
		? folders.find((candidate) => candidate.id === search.folder)
		: undefined;
	return scoped?.path ?? en.shell.allItems;
}
