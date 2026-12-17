/**
 * Library surface state machine (#61): one pure classifier decides which
 * gallery state to render, so no state can mislabel another. Precedence:
 *
 *   loading > error > empty library > empty folder > zero results > gallery
 *
 * The empty-library signal is the UNFILTERED Item total (from the
 * items/facets queries), never the inspector stats: those are gated off
 * below 1280 and whenever a selection exists. A filtered view of an empty
 * library must still offer Import, not "Drop all filters".
 *
 * The input is plain flags so the trash surface (#62) can reuse the same
 * classifier with its own filtered/unfiltered totals.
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
