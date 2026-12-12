import type {
	FacetsResponse,
	FolderResponse,
	ItemResponse,
	MeResponse,
	SearchResponse,
} from '@nagame/api-client';
import {
	facetCountsEndpointSearchFacetsPost,
	getItemEndpointItemsItemIdGet,
	listFoldersEndpointFoldersGet,
	loginAuthLoginPost,
	logoutAuthLogoutPost,
	meAuthMeGet,
	searchItemsEndpointSearchPost,
} from '@nagame/api-client';
import { infiniteQueryOptions, queryOptions } from '@tanstack/react-query';
import type { LibrarySearch } from './search-params';
import { buildQueryAST, itemsQueryKey } from './search-params';

/**
 * Typed API layer over the generated client (packages/api-client).
 * Same-origin fetch sends the session cookie; mutations that need it
 * double-submit the CSRF cookie as `X-CSRF-Token` (Kist rule, #5).
 */

const SEARCH_PAGE_LIMIT = 100;

/** Current principal via GET /auth/me (session cookie or Bearer). */
export function meQueryOptions() {
	return queryOptions({
		queryKey: ['auth.me'] as const,
		queryFn: async (): Promise<MeResponse> => {
			const { data } = await meAuthMeGet({ throwOnError: true });
			if (!data) {
				throw new Error('unauthenticated');
			}
			return data;
		},
	});
}

/** Log the Owner in (rotates the session server-side); returns the principal. */
export async function login(
	username: string,
	password: string
): Promise<MeResponse> {
	await loginAuthLoginPost({
		body: { username, password },
		throwOnError: true,
	});
	// The login response carries no declared schema; read /auth/me back.
	const { data } = await meAuthMeGet({ throwOnError: true });
	if (!data) {
		throw new Error('login failed');
	}
	return data;
}

/** JS-readable CSRF cookie value, or '' when absent (tests / pre-login). */
export function csrfTokenFromCookie(): string {
	if (typeof document === 'undefined') {
		return '';
	}
	for (const part of document.cookie.split(';')) {
		const [name, ...rest] = part.trim().split('=');
		if (name === 'nagame_csrf') {
			return decodeURIComponent(rest.join('='));
		}
	}
	return '';
}

/** Log out: Owner-session + CSRF double-submit, per the auth seam. */
export async function logout(): Promise<void> {
	await logoutAuthLogoutPost({
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		throwOnError: true,
	});
}

/** One cursor page of POST /search for a normalized library search. */
async function fetchSearchPage(
	search: LibrarySearch,
	cursor: string | null | undefined
): Promise<SearchResponse> {
	const { data } = await searchItemsEndpointSearchPost({
		body: {
			query: buildQueryAST(search) as Record<string, unknown>,
			limit: SEARCH_PAGE_LIMIT,
			cursor: cursor ?? null,
			sort: search.sort,
		},
		throwOnError: true,
	});
	if (!data) {
		throw new Error('search failed');
	}
	return data;
}

/**
 * Cursor-paginated infinite search. The key is the normalized query-key
 * factory (AST + sort); density/view never enter it.
 */
export function searchInfiniteOptions(search: LibrarySearch) {
	return infiniteQueryOptions({
		queryKey: itemsQueryKey(search),
		queryFn: ({ pageParam }: { pageParam: string | undefined }) =>
			fetchSearchPage(search, pageParam),
		initialPageParam: undefined as string | undefined,
		getNextPageParam: (lastPage: SearchResponse) =>
			lastPage.next_cursor ?? undefined,
	});
}

/** Live facet counts over the exact filtered set (POST /search/facets). */
export function facetsQueryOptions(search: LibrarySearch) {
	const query = buildQueryAST(search) as Record<string, unknown>;
	return queryOptions({
		queryKey: ['items.facets', query] as const,
		queryFn: async (): Promise<FacetsResponse> => {
			const { data } = await facetCountsEndpointSearchFacetsPost({
				body: { query },
				throwOnError: true,
			});
			if (!data) {
				throw new Error('facets failed');
			}
			return data;
		},
	});
}

/** Folder list (id/name/path) for jump-to-Folder navigation. */
export function foldersQueryOptions() {
	return queryOptions({
		queryKey: ['folders.list'] as const,
		queryFn: async (): Promise<FolderResponse[]> => {
			const { data } = await listFoldersEndpointFoldersGet({
				throwOnError: true,
			});
			if (!data) {
				throw new Error('folders failed');
			}
			return data;
		},
	});
}

/** One Item by id (GET /items/{id}) for the detail view. */
export function itemQueryOptions(itemId: string) {
	return queryOptions({
		queryKey: ['items.detail', itemId] as const,
		queryFn: async (): Promise<ItemResponse> => {
			const { data } = await getItemEndpointItemsItemIdGet({
				// Accept distinguishes the JSON API route from the SPA page
				// route at the same path (see vite.config.ts / Caddyfile).
				headers: { Accept: 'application/json' },
				path: { item_id: itemId },
				throwOnError: true,
			});
			if (!data) {
				throw new Error('item not found');
			}
			return data;
		},
	});
}

export type DerivativeName =
	| 'thumb256'
	| 'thumb512'
	| 'thumb1024'
	| 'preview'
	| 'poster'
	| 'sprite'
	| 'svg';

/** Same-origin cookie-authenticated media URL for one derivative. */
export function mediaUrl(itemId: string, derivative: DerivativeName): string {
	return `/media/items/${itemId}/${derivative}`;
}

/** True for sanitized-SVG Items (served as `svg`, loaded via <img> only). */
export function isSvgItem(item: Pick<ItemResponse, 'ext' | 'mime'>): boolean {
	return item.ext.toLowerCase() === 'svg' || item.mime === 'image/svg+xml';
}

/** True for video Items (poster/sprite derivatives, play-original is #12). */
export function isVideoItem(
	item: Pick<ItemResponse, 'mime' | 'duration_ms'>
): boolean {
	return item.mime.startsWith('video/') || item.duration_ms !== null;
}

/** Gallery thumb tier for a target row height (device-ish pixel budget ~2x). */
export function thumbTierForHeight(targetRowHeight: number): DerivativeName {
	if (targetRowHeight <= 140) {
		return 'thumb256';
	}
	if (targetRowHeight <= 280) {
		return 'thumb512';
	}
	return 'thumb1024';
}

/** Large display derivative for the detail view (not the original: #12). */
export function previewDerivativeFor(item: ItemResponse): DerivativeName {
	if (isSvgItem(item)) {
		return 'svg';
	}
	if (isVideoItem(item)) {
		return 'poster';
	}
	return 'preview';
}
