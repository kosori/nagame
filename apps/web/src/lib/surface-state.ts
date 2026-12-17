/**
 * Gallery surface state classifiers (#61, #62): pure functions decide
 * which surface state to render, so no state can mislabel another.
 *
 * Library precedence:
 *   loading > error > empty library > empty folder > zero results > gallery
 *
 * The empty-library signal is the UNFILTERED Item total (from the
 * items/facets queries), never the inspector stats: those are gated off
 * below 1280 and whenever a selection exists. A filtered view of an empty
 * library must still offer Import, not "Drop all filters".
 *
 * Trash precedence:
 *   loading > error > empty trash > no matches > populated
 *
 * Trash-ness is the preview total, never the filtered page: a filter can
 * narrow the page to zero without the trash being empty. A failed preview
 * is no verdict — "Trash is empty" is claimed only on a settled preview
 * that reports zero.
 */

export const SURFACE_STATES = [
	'loading',
	'error',
	'empty-library',
	'empty-folder',
	'zero-results',
	'gallery',
] as const;

export type SurfaceState = (typeof SURFACE_STATES)[number];

export type SurfaceStateInput = {
	/** Query lifecycle: pending, failed, or settled with a total. */
	status: 'pending' | 'error' | 'success';
	/** Total matching the active filters/Smart view. */
	total: number | undefined;
	/** Total with no filters applied; undefined until it is known. */
	unfilteredTotal: number | undefined;
	/** Any filter or Smart view narrows the surface. */
	filtered: boolean;
	/** The only constraining filter is a Folder. */
	folderOnly: boolean;
};

/** Pick the one surface state for a library result set. */
export function classifySurfaceState(input: SurfaceStateInput): SurfaceState {
	if (input.status === 'pending') {
		return 'loading';
	}
	if (input.status === 'error') {
		return 'error';
	}
	if (input.total === undefined) {
		return 'loading';
	}
	if (input.unfilteredTotal === 0) {
		return 'empty-library';
	}
	if (input.total > 0) {
		return 'gallery';
	}
	if (!input.filtered) {
		return 'empty-library';
	}
	if (input.folderOnly) {
		return 'empty-folder';
	}
	return 'zero-results';
}

export const TRASH_SURFACE_STATES = [
	'loading',
	'error',
	'empty-trash',
	'no-matches',
	'populated',
] as const;

export type TrashSurfaceState = (typeof TRASH_SURFACE_STATES)[number];

export type TrashSurfaceStateInput = {
	/** Trash search lifecycle: pending, failed, or settled with a total. */
	status: 'pending' | 'error' | 'success';
	/** Filtered total of the current trash page; undefined until settled. */
	total: number | undefined;
	/** Any trash facet/keyword filter narrows the set. */
	filtered: boolean;
	/** Empty-trash preview lifecycle (the real, unfiltered trash total). */
	previewStatus: 'pending' | 'error' | 'success';
	/** Real unfiltered trashed count; undefined until the preview settles. */
	previewTotal: number | undefined;
};

/** Pick the one surface state for a trash result set. */
export function classifyTrashSurfaceState(
	input: TrashSurfaceStateInput
): TrashSurfaceState {
	if (input.status === 'pending') {
		return 'loading';
	}
	if (input.status === 'error') {
		return 'error';
	}
	if (input.total === undefined) {
		return 'loading';
	}
	// A populated page renders regardless of the preview; the preview only
	// answers "is the trash itself empty", which is a question about zero.
	if (input.total > 0) {
		return 'populated';
	}
	if (input.previewStatus === 'error') {
		return 'error';
	}
	if (input.previewStatus === 'pending' || input.previewTotal === undefined) {
		return 'loading';
	}
	if (input.previewTotal === 0) {
		return 'empty-trash';
	}
	if (input.filtered) {
		return 'no-matches';
	}
	// Unfiltered zero with a non-empty preview: reads raced (e.g. a restore
	// just emptied this page). Wait for the refresh instead of claiming empty.
	return 'loading';
}
