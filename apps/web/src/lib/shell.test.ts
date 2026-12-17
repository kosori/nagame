// @vitest-environment jsdom
import type { FolderResponse } from '@nagame/api-client';
import { afterEach, describe, expect, it } from 'vitest';
import { DEFAULT_LIBRARY_SEARCH, parseLibrarySearch } from './search-params';
import {
	activeConstraintCount,
	INSPECTOR_COLLAPSED_KEY,
	librarySidebarCounts,
	libraryViewLabel,
	readStoredFlag,
	SIDEBAR_COLLAPSED_KEY,
	sidebarModeForWidth,
	writeStoredFlag,
} from './shell';

function folder(id: string, path: string): FolderResponse {
	return { id, name: path.split('/').at(-1) ?? path, path } as FolderResponse;
}

afterEach(() => {
	window.localStorage.clear();
});

describe('activeConstraintCount (topbar Filter badge)', () => {
	it('is zero for the bare library', () => {
		expect(activeConstraintCount(DEFAULT_LIBRARY_SEARCH)).toBe(0);
	});

	it('counts filters, and never selection or folder scope', () => {
		const search = parseLibrarySearch({
			q: 'beach',
			tags: 'sun,sand',
			type: 'image',
			folder: 'f1',
			after: '2026-01-01',
			shape: 'landscape',
			favorite: 'yes',
			ext: 'jpg',
			selectedItem: 'i1',
			inspectorTab: 'filter',
		});
		expect(activeConstraintCount(search)).toBe(9);
	});

	it('ignores sorting and the raw SmartFolder pass-through', () => {
		const search = parseLibrarySearch({
			sort: 'title_asc',
			folderScope: 'direct',
			smartFolder: 'sf1',
		});
		expect(activeConstraintCount(search)).toBe(0);
	});
});

describe('libraryViewLabel (topbar current view)', () => {
	const folders = [folder('f1', 'Trips'), folder('f2', 'Trips/2026')];

	it('reads All items for the unfiltered library', () => {
		expect(libraryViewLabel(DEFAULT_LIBRARY_SEARCH, folders)).toBe('All items');
	});

	it('names the scoped Folder by path', () => {
		const search = parseLibrarySearch({ folder: 'f2' });
		expect(libraryViewLabel(search, folders)).toBe('Trips/2026');
	});

	it('falls back to All items when the Folder is unknown', () => {
		const search = parseLibrarySearch({ folder: 'gone' });
		expect(libraryViewLabel(search, folders)).toBe('All items');
	});

	it('names the active Smart view', () => {
		expect(
			libraryViewLabel(parseLibrarySearch({ view: 'uncategorized' }), folders)
		).toBe('Uncategorized');
		expect(
			libraryViewLabel(parseLibrarySearch({ view: 'untagged' }), folders)
		).toBe('Untagged');
	});
});

describe('librarySidebarCounts (#57)', () => {
	const folders = [
		folder('f1', 'Trips'),
		folder('f2', 'Trips/2026'),
		folder('gone', 'Elsewhere'),
	];
	const facets = {
		total: 42,
		folders: [
			{ value: 'Trips', count: 10 },
			{ value: 'Trips/2026', count: 4 },
		],
		tags: [
			{ value: 'sun', count: 7 },
			{ value: 'winter', count: 3 },
		],
	};

	it('maps library-scoped facet counts onto Folder ids and tag names', () => {
		const counts = librarySidebarCounts({
			facets,
			folders,
			tags: [{ id: 't1', name: 'sun', aliases: [] }],
			untaggedCount: 5,
		});
		expect(counts.all).toBe(42);
		expect(counts.folderById).toEqual(
			new Map([
				['f1', 10],
				['f2', 4],
			])
		);
		expect(counts.tagByName).toEqual(
			new Map([
				['sun', 7],
				['winter', 3],
			])
		);
		expect(counts.untagged).toBe(5);
	});

	it('Untagged falls back to the library total when no tags exist', () => {
		const counts = librarySidebarCounts({
			facets: { ...facets, tags: [] },
			folders,
			tags: [],
		});
		expect(counts.untagged).toBe(42);
	});

	it('leaves Untagged unknown until the tag list has loaded', () => {
		const counts = librarySidebarCounts({
			facets,
			folders,
			tags: undefined,
			untaggedCount: 5,
		});
		expect(counts.untagged).toBeUndefined();
	});

	it('renders nothing (undefined) before the library facets arrive', () => {
		const counts = librarySidebarCounts({
			facets: undefined,
			folders,
			tags: [],
		});
		expect(counts.all).toBeUndefined();
		expect(counts.untagged).toBeUndefined();
		expect(counts.folderById.size).toBe(0);
		expect(counts.tagByName.size).toBe(0);
	});
});

describe('sidebarModeForWidth (mobile drawer, #65)', () => {
	it('is an off-canvas drawer below 768', () => {
		expect(sidebarModeForWidth(390)).toBe('drawer');
		expect(sidebarModeForWidth(767)).toBe('drawer');
	});

	it('is the panel (rail or full) from 768 up', () => {
		expect(sidebarModeForWidth(768)).toBe('panel');
		expect(sidebarModeForWidth(1100)).toBe('panel');
		expect(sidebarModeForWidth(1440)).toBe('panel');
	});
});

describe('stored shell flags', () => {
	it('round-trips the collapsed sidebar and inspector flags', () => {
		writeStoredFlag(SIDEBAR_COLLAPSED_KEY, true);
		writeStoredFlag(INSPECTOR_COLLAPSED_KEY, true);
		expect(readStoredFlag(SIDEBAR_COLLAPSED_KEY)).toBe(true);
		expect(readStoredFlag(INSPECTOR_COLLAPSED_KEY)).toBe(true);
	});

	it('reads false for a missing or unparsable value', () => {
		expect(readStoredFlag(SIDEBAR_COLLAPSED_KEY)).toBe(false);
		window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, 'nonsense');
		expect(readStoredFlag(SIDEBAR_COLLAPSED_KEY)).toBe(false);
	});
});
