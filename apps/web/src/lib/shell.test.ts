// @vitest-environment jsdom
import type { FolderResponse } from '@nagame/api-client';
import { afterEach, describe, expect, it } from 'vitest';
import { DEFAULT_LIBRARY_SEARCH, parseLibrarySearch } from './search-params';
import {
	activeConstraintCount,
	INSPECTOR_COLLAPSED_KEY,
	libraryViewLabel,
	readStoredFlag,
	SIDEBAR_COLLAPSED_KEY,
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
