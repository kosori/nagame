import type * as React from 'react';
import { useCallback, useEffect, useState } from 'react';

/** Search typing debounce: replace history, never one entry per keystroke. */
export const QUERY_DEBOUNCE_MS = 250;

export type QuerySearchOptions<T extends { q: string }> = {
	/** Normalized search currently in the URL. */
	search: T;
	/** Navigate to one next search state; typing passes `replace`. */
	onNavigate: (next: T, replace: boolean) => void;
	/** Patch dropping every filter and the typed query. */
	clearPatch: () => Partial<T>;
	/** Fired before any query/sort/filter change (e.g. reset the page). */
	onChange?: () => void;
};

export type QuerySearch<T extends { q: string }> = {
	qInput: string;
	onQChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
	applySearch: (patch: Partial<T>, replace?: boolean) => void;
	clearFilters: () => void;
};

/**
 * Shared URL-backed query input for the library and Trash (#63): the field
 * stays in sync with the URL, typing debounces 250 ms and replaces history,
 * patches push history (a tab switch passes `replace`) and clearing drops
 * the typed field and every filter through the route's own patch.
 */
export function useQuerySearch<T extends { q: string }>({
	search,
	onNavigate,
	clearPatch,
	onChange,
}: QuerySearchOptions<T>): QuerySearch<T> {
	const [qInput, setQInput] = useState(search.q);

	// Keep the field in sync when the URL changes elsewhere (chips, reload).
	useEffect(() => {
		setQInput(search.q);
	}, [search.q]);

	// Typing: replace history, debounced; a new query starts at page 1.
	useEffect(() => {
		if (qInput === search.q) {
			return;
		}
		const timer = setTimeout(() => {
			onChange?.();
			onNavigate({ ...search, q: qInput }, true);
		}, QUERY_DEBOUNCE_MS);
		return () => {
			clearTimeout(timer);
		};
	}, [onChange, onNavigate, qInput, search]);

	/**
	 * Apply a query patch through the route's serializer. Filter and sort
	 * changes push history; `replace` keeps tab switches out of history.
	 */
	const applySearch = useCallback(
		(patch: Partial<T>, replace = false) => {
			onChange?.();
			onNavigate({ ...search, ...patch }, replace);
		},
		[onChange, onNavigate, search]
	);

	const clearFilters = useCallback(() => {
		setQInput('');
		applySearch(clearPatch());
	}, [applySearch, clearPatch]);

	const onQChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setQInput(event.target.value);
		},
		[]
	);

	return { qInput, onQChange, applySearch, clearFilters };
}
