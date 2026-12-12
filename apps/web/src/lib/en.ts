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
		trash: 'Trash',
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
		downloadOriginal: 'Download original',
		quickLookHint: 'Press Space for QuickLook',
		scrubLabel: 'Scrub video preview',
		unsupportedPreview:
			'No preview for this file type — download the original.',
	},
	inspector: {
		properties: 'Properties',
		filter: 'Filter',
		noSelection: 'Select an item to see its properties.',
		close: 'Close inspector',
		open: 'Properties',
		title: 'Title',
		tags: 'Tags',
		tagsPlaceholder: 'Add a tag, then Enter',
		tagsHint: 'Aliases resolve to the canonical tag on save.',
		folders: 'Folders',
		notes: 'Notes',
		sourceUrl: 'Source URL',
		favorite: 'Favorite',
		favoriteAdd: 'Add to favorites',
		favoriteRemove: 'Remove from favorites',
		save: 'Save',
		saving: 'Saving…',
		saved: 'Saved',
		saveFailed: 'Could not save. Your change was reverted — please retry.',
		removeTag: (tag: string) => `Remove tag ${tag}`,
		technical: 'Technical',
		provenance: 'Provenance',
		noProvenance: 'No provenance entries.',
		selectedCount: (count: number) =>
			count === 1 ? '1 item selected' : `${count} items selected`,
		combinedTags: 'Combined tags',
		commonTags: 'Tags on every item',
		bulkFavorite: 'Set favorite on all',
		bulkUnfavorite: 'Clear favorite on all',
		bulkAddTag: 'Add tag to all',
		bulkAddFolder: 'Add folder to all',
		bulkTrash: 'Move to trash',
		trashItem: 'Move to trash',
		trashFailed: 'Could not move to trash — please retry.',
		clearSelection: 'Clear selection',
	},
	quickLook: {
		close: 'Close QuickLook',
		label: 'QuickLook preview',
	},
	trash: {
		title: 'Trash',
		back: 'Back to library',
		emptyTitle: 'Trash is empty',
		emptyBody:
			'Items you move to trash stay here for 30 days, then are permanently deleted. Nothing is in trash right now.',
		restore: 'Restore',
		restoring: 'Restoring…',
		restoreFailed: 'Could not restore — please retry.',
		daysRemaining: (count: number) =>
			count === 1
				? '1 day left before purge'
				: `${count} days left before purge`,
		purgeDue: 'Due for purge',
		trashedOn: 'Trashed',
		previousPage: 'Previous',
		nextPage: 'Next',
		page: (offset: number, total: number) =>
			`Showing ${offset + 1}–${Math.min(offset + 50, total)} of ${total}`,
		emptyTrashTitle: 'Empty trash now',
		emptyTrashBody:
			'Permanent deletion of every trashed item, files included. First, the preview:',
		previewTotal: (count: number, bytes: string) =>
			`${count} trashed (${bytes})`,
		previewEligible: (count: number) =>
			`${count} past the 30-day retention (auto-purge eligible)`,
		confirmLabel: 'Type "empty" to confirm',
		confirmPlaceholder: 'empty',
		emptyTrash: 'Empty trash permanently',
		emptying: 'Emptying…',
		emptyFailed: 'Could not empty trash — please retry.',
		loadError: 'Could not load trash. Check the connection and retry.',
	},
	notFound: {
		title: 'Not found',
		body: 'This page does not exist in the library view.',
		back: 'Go to the library',
	},
} as const;

export type Strings = typeof en;
