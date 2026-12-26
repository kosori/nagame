/**
 * Sort popover model: every library and trash sort is one field (date or
 * name) crossed with one direction (descending or ascending). The popover
 * edits the two levels independently and composes the URL sort value.
 */

export type SortField = 'date' | 'name';
export type SortDirection = 'desc' | 'asc';

/** Date sort family: library items are Added, trash items are Trashed. */
export type SortDateFamily = 'created' | 'deleted';

/** Field of a URL sort value (`title_*` is Name, everything else Date). */
export function sortField(sort: string): SortField {
	return sort.startsWith('title_') ? 'name' : 'date';
}

/** Direction of a URL sort value (`*_asc` is ascending, otherwise descending). */
export function sortDirection(sort: string): SortDirection {
	return sort.endsWith('_asc') ? 'asc' : 'desc';
}

/** Compose one URL sort value from a field, direction and date family. */
export function sortValue(
	field: SortField,
	direction: SortDirection,
	dateFamily: SortDateFamily = 'created'
): string {
	const prefix = field === 'name' ? 'title' : dateFamily;
	return `${prefix}_${direction}`;
}
