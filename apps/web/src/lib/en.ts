/**
 * Centralized English UI strings (typed, no i18n framework in v1 — spec).
 * Every user-visible string in the web shell lives here.
 */
export const en = {
	appName: 'nagame',
	tagline: 'Self-hosted visual reference library',
	login: {
		title: 'Log in to nagame',
		username: 'Username',
		password: 'Password',
		submit: 'Log in',
		submitting: 'Logging in…',
		failed: 'Could not log in. Check your username and password.',
		ownerOnly: 'Owner account only — created via the CLI on the server.',
	},
	nav: {
		library: 'Library',
		logout: 'Log out',
	},
	search: {
		placeholder: 'Search',
		hint: 'Press / to search',
		label: 'Search items',
		sortLabel: 'Sort',
		sort: {
			created_desc: 'Newest first',
			created_asc: 'Oldest first',
			title_asc: 'Title A–Z',
			title_desc: 'Title Z–A',
		},
		densityLabel: 'Density',
		folderLabel: 'Jump to folder',
		allFolders: 'All folders',
		dateLabel: 'Added after',
		clearFilters: 'Clear filters',
		clearFolder: 'All folders',
		results: (count: number) => (count === 1 ? '1 item' : `${count} items`),
	},
	facets: {
		tags: 'Tags',
		types: 'Type',
		folders: 'Folders',
		typeNames: {
			image: 'Images',
			video: 'Video',
			audio: 'Audio',
			pdf: 'PDFs',
			other: 'Other',
		} as Record<string, string>,
	},
	gallery: {
		loading: 'Loading items…',
		loadError: 'Could not load items. Check the connection and retry.',
		retry: 'Retry',
		emptyLibraryTitle: 'Your library is empty',
		emptyLibraryBody:
			'Nothing has been imported yet. Add files on the server (inbox or CLI import) and they will appear here.',
		emptyFolderTitle: 'This folder is empty',
		emptyFolderBody:
			'No items are in this folder yet. Items filed here will show up here.',
		emptyFolderShowAll: 'Show the whole library',
		zeroResultsTitle: 'No matches',
		zeroResultsBody:
			'Nothing matches all of these filters. Try dropping a facet chip or widening the search.',
		zeroResultsClear: 'Drop all filters',
		itemTitleFallback: 'Untitled item',
		videoBadge: 'Video',
	},
	detail: {
		back: 'Back to library',
		notFound: 'Item not found',
		dims: (w: number, h: number) => `${w} × ${h}`,
	},
	notFound: {
		title: 'Not found',
		body: 'This page does not exist in the library view.',
		back: 'Go to the library',
	},
} as const;

export type Strings = typeof en;
