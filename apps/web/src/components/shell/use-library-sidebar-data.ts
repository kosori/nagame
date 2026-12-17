import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { useCallback } from 'react';
import {
	facetsQueryOptions,
	foldersQueryOptions,
	logout,
	meQueryOptions,
	tagsQueryOptions,
	untaggedCountQueryOptions,
} from '@/lib/api';
import type { LibrarySearch } from '@/lib/search-params';
import { parseLibrarySearch } from '@/lib/search-params';
import { librarySidebarCounts } from '@/lib/shell';

/** Library-scoped count query: the unfiltered library facets (#57). */
const LIBRARY_COUNTS_SEARCH: LibrarySearch = parseLibrarySearch({});

/**
 * Shared library chrome data (#57/#62): the principal, Folder tree, tag
 * registry and library-scoped sidebar counts, plus logout. Both the library
 * and Trash mount the same sidebar, so both read counts the same way.
 */
export function useLibrarySidebarData() {
	const queryClient = useQueryClient();
	const navigate = useNavigate();
	const me = useQuery(meQueryOptions());
	const folders = useQuery(foldersQueryOptions());
	const tags = useQuery(tagsQueryOptions());
	const libraryFacets = useQuery(facetsQueryOptions(LIBRARY_COUNTS_SEARCH));
	const untaggedCount = useQuery(
		untaggedCountQueryOptions(tags.data?.map((tag) => tag.name) ?? [])
	);
	const counts = librarySidebarCounts({
		facets: libraryFacets.data,
		folders: folders.data ?? [],
		tags: tags.data,
		untaggedCount: untaggedCount.data,
	});
	const onLogout = useCallback(async () => {
		await logout().catch(() => undefined);
		queryClient.clear();
		await navigate({ to: '/login', search: {} });
	}, [navigate, queryClient]);
	return {
		counts,
		folders,
		libraryTotal: libraryFacets.data?.total,
		onLogout,
		tags,
		username: me.data?.username,
	};
}
