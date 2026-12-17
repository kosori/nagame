import type {
	BulkItemsRequest,
	BulkItemsResponse,
	BulkTrashResponse,
	EmptyTrashResponse,
	FacetsResponse,
	FolderResponse,
	ImportResponse,
	ItemAiStateResponse,
	ItemResponse,
	JobsStatusResponse,
	MeResponse,
	SearchResponse,
	SetupStatusResponse,
	TagResponse,
	TrashPreviewResponse,
	TrashSearchResponse,
} from '@nagame/api-client';
import {
	bulkItemsEndpointItemsBulkPost,
	bulkTrashEndpointItemsBulkTrashPost,
	createFolderEndpointFoldersPost,
	emptyTrashEndpointTrashEmptyPost,
	facetCountsEndpointSearchFacetsPost,
	getItemEndpointItemsItemIdGet,
	itemAiStateJobsItemsItemIdAiStateGet,
	jobsStatusJobsStatusGet,
	listFoldersEndpointFoldersGet,
	listTagsEndpointTagsGet,
	loginAuthLoginPost,
	logoutAuthLogoutPost,
	meAuthMeGet,
	patchItemEndpointItemsItemIdPatch,
	restoreItemEndpointItemsItemIdRestorePost,
	searchItemsEndpointSearchPost,
	searchTrashEndpointTrashSearchPost,
	setupStatusAuthSetupStatusGet,
	trashFacetsEndpointTrashFacetsPost,
	trashItemEndpointItemsItemIdTrashPost,
	trashPreviewEndpointTrashPreviewGet,
} from '@nagame/api-client';
import {
	infiniteQueryOptions,
	keepPreviousData,
	queryOptions,
} from '@tanstack/react-query';
import { countsSignature, hasActiveLanes, nextPollMs } from './jobs';
import type {
	LibrarySearch,
	LibrarySort,
	QueryAST,
	SmartViewContext,
} from './search-params';
import {
	buildQueryAST,
	itemsQueryKey,
	parseLibrarySearch,
} from './search-params';
import type { TrashSearch } from './trash-search';
import { trashQueryAST } from './trash-search';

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
	cursor: string | null | undefined,
	smart?: SmartViewContext
): Promise<SearchResponse> {
	const { data } = await searchItemsEndpointSearchPost({
		body: {
			query: buildQueryAST(search, smart) as Record<string, unknown>,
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
 * One-off limit-1 search for jump-to-date resolve (#36): the caller
 * supplies the current-filter AST plus the picked-date bound (see
 * lib/jump-to-date); returns the first matching Item id, if any. Kept
 * out of react-query — a jump is a one-shot resolution, not a view.
 */
export async function searchFirstItemId(
	query: QueryAST,
	sort: LibrarySort
): Promise<string | null> {
	const { data } = await searchItemsEndpointSearchPost({
		body: {
			query: query as Record<string, unknown>,
			limit: 1,
			cursor: null,
			sort,
		},
		throwOnError: true,
	});
	if (!data) {
		throw new Error('search failed');
	}
	return data.items[0]?.id ?? null;
}

/**
 * Cursor-paginated infinite search. The key is the normalized query-key
 * factory (AST + sort); density never enters it, while the Smart view
 * joins the AST. `enabled` lets the caller hold an Untagged query until
 * the tag list succeeds (#57).
 */
export function searchInfiniteOptions(
	search: LibrarySearch,
	smart?: SmartViewContext,
	enabled = true
) {
	return infiniteQueryOptions({
		queryKey: itemsQueryKey(search, smart),
		queryFn: ({ pageParam }: { pageParam: string | undefined }) =>
			fetchSearchPage(search, pageParam, smart),
		initialPageParam: undefined as string | undefined,
		getNextPageParam: (lastPage: SearchResponse) =>
			lastPage.next_cursor ?? undefined,
		enabled,
	});
}

/** Live facet counts over the exact filtered set (POST /search/facets). */
export function facetsQueryOptions(
	search: LibrarySearch,
	smart?: SmartViewContext,
	enabled = true
) {
	const query = buildQueryAST(search, smart) as Record<string, unknown>;
	return queryOptions({
		// Keep the mounted chip list during refetch: unmounting to a
		// Skeleton on activation would drop keyboard focus to <body>.
		placeholderData: keepPreviousData,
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
		enabled,
	});
}

/**
 * Limit-1 total for one library query (#59 stats cards). The key lives
 * under the items-list prefix so the existing list invalidations (save,
 * trash, import, live search) refresh it without a new invalidation
 * surface; sort never changes a count, so it stays out of the key.
 */
export function libraryCountQueryOptions(
	search: LibrarySearch,
	smart?: SmartViewContext,
	enabled = true
) {
	const query = buildQueryAST(search, smart) as Record<string, unknown>;
	return queryOptions({
		queryKey: ['items.list', 'count', query] as const,
		enabled,
		queryFn: async (): Promise<number> => {
			const { data } = await searchItemsEndpointSearchPost({
				body: {
					query,
					limit: 1,
					cursor: null,
					sort: search.sort,
				},
				throwOnError: true,
			});
			if (!data) {
				throw new Error('count failed');
			}
			return data.total;
		},
	});
}

/**
 * Library-scoped Untagged count (#57): Items that carry no tag, i.e. a
 * search with `tags lacks` over every known tag name. Disabled when the
 * registry is empty (every Item is untagged, so the caller reuses the
 * unfiltered total).
 */
export function untaggedCountQueryOptions(tagNames: readonly string[]) {
	const search = parseLibrarySearch({ view: 'untagged' });
	return libraryCountQueryOptions(search, { tagNames }, tagNames.length > 0);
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

/**
 * Create a Folder under `parentId` (null = root) — write scope + CSRF (P7).
 * Returns the created Folder; failures throw (caller surfaces inline).
 */
export async function createFolder(
	name: string,
	parentId: string | null
): Promise<FolderResponse> {
	const { data } = await createFolderEndpointFoldersPost({
		body: { name, parent_id: parentId },
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		throwOnError: true,
	});
	if (!data) {
		throw new Error('create folder failed');
	}
	return data;
}

export type DerivativeName =
	| 'thumb128'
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

/** Inline original URL (range-streamed video, animated GIF; #12). */
export function originalUrl(itemId: string): string {
	return `/media/items/${itemId}/original`;
}

/** Attachment download URL for the byte-identical original (#12). */
export function downloadUrl(itemId: string): string {
	return `${originalUrl(itemId)}?download=1`;
}

/** Canonical tag registry (name + aliases) for alias-resolved suggestions. */
export function tagsQueryOptions() {
	return queryOptions({
		queryKey: ['tags.list'] as const,
		queryFn: async (): Promise<TagResponse[]> => {
			const { data } = await listTagsEndpointTagsGet({ throwOnError: true });
			if (!data) {
				throw new Error('tags failed');
			}
			return data;
		},
	});
}

/** PATCH one Item's editable metadata (write scope + CSRF double-submit). */
export async function patchItem(
	itemId: string,
	patch: Record<string, unknown>
): Promise<ItemResponse> {
	const { data } = await patchItemEndpointItemsItemIdPatch({
		body: patch as never,
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		path: { item_id: itemId },
		throwOnError: true,
	});
	if (!data) {
		throw new Error('patch failed');
	}
	return data;
}

/** Bulk Favorite/tags/Folders over a selection (write scope + CSRF). */
export async function bulkUpdateItems(
	body: BulkItemsRequest
): Promise<BulkItemsResponse> {
	const { data } = await bulkItemsEndpointItemsBulkPost({
		body,
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		throwOnError: true,
	});
	if (!data) {
		throw new Error('bulk update failed');
	}
	return data;
}

/**
 * One offset page of trashed Items through POST /trash/search (#63). The
 * query is the shared AST over the trash-scoped fields and the sort is a
 * trash sort; the key stays under the trash-list prefix so restore/empty
 * invalidations refresh it. Selection never enters the key.
 */
export function trashSearchQueryOptions(
	search: TrashSearch,
	limit: number,
	offset: number
) {
	const query = trashQueryAST(search) as Record<string, unknown>;
	return queryOptions({
		// Keep the last page mounted across a filter/sort/page change so the
		// grid does not collapse to a skeleton between two loaded pages.
		placeholderData: keepPreviousData,
		queryKey: [
			'trash.list',
			'page',
			query,
			search.sort,
			limit,
			offset,
		] as const,
		queryFn: async (): Promise<TrashSearchResponse> => {
			const { data } = await searchTrashEndpointTrashSearchPost({
				body: { limit, offset, query, sort: search.sort },
				throwOnError: true,
			});
			if (!data) {
				throw new Error('trash failed');
			}
			return data;
		},
	});
}

/**
 * Facet counts over trashed Items only (#63), honouring the active trash
 * query. Keyed under the trash-list prefix like the page, so the existing
 * restore/empty invalidations refresh the Filter tab too.
 */
export function trashFacetsQueryOptions(search: TrashSearch) {
	const query = trashQueryAST(search) as Record<string, unknown>;
	return queryOptions({
		placeholderData: keepPreviousData,
		queryKey: ['trash.list', 'facets', query] as const,
		queryFn: async (): Promise<FacetsResponse> => {
			const { data } = await trashFacetsEndpointTrashFacetsPost({
				body: { query },
				throwOnError: true,
			});
			if (!data) {
				throw new Error('trash facets failed');
			}
			return data;
		},
	});
}

/** Empty-trash dry-run preview: total trashed vs 30-day purge eligible. */
export function trashPreviewQueryOptions() {
	return queryOptions({
		queryKey: ['trash.preview'] as const,
		queryFn: async (): Promise<TrashPreviewResponse> => {
			const { data } = await trashPreviewEndpointTrashPreviewGet({
				throwOnError: true,
			});
			if (!data) {
				throw new Error('trash preview failed');
			}
			return data;
		},
	});
}

/** Soft-delete one Item (write scope + CSRF; already trashed is a no-op). */
export async function trashItem(itemId: string): Promise<ItemResponse> {
	const { data } = await trashItemEndpointItemsItemIdTrashPost({
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		path: { item_id: itemId },
		throwOnError: true,
	});
	if (!data) {
		throw new Error('trash failed');
	}
	return data;
}

/** Restore one trashed Item as-was (write scope + CSRF). */
export async function restoreItem(itemId: string): Promise<ItemResponse> {
	const { data } = await restoreItemEndpointItemsItemIdRestorePost({
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		path: { item_id: itemId },
		throwOnError: true,
	});
	if (!data) {
		throw new Error('restore failed');
	}
	return data;
}

/** Soft-delete a whole selection (write scope + CSRF; all-or-404). */
export async function bulkTrashItems(
	itemIds: string[]
): Promise<BulkTrashResponse> {
	const { data } = await bulkTrashEndpointItemsBulkTrashPost({
		body: { item_ids: itemIds },
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		throwOnError: true,
	});
	if (!data) {
		throw new Error('bulk trash failed');
	}
	return data;
}

/**
 * Permanently empty trash (Owner session + CSRF only, never tokens).
 * The caller gates on the typed confirmation; the server re-checks it.
 */
export async function emptyTrash(confirm: string): Promise<EmptyTrashResponse> {
	const { data } = await emptyTrashEndpointTrashEmptyPost({
		body: { confirm },
		headers: { 'X-CSRF-Token': csrfTokenFromCookie() },
		throwOnError: true,
	});
	if (!data) {
		throw new Error('empty trash failed');
	}
	return data;
}

/** True for sanitized-SVG Items (served as `svg`, loaded via <img> only). */
export function isSvgItem(item: Pick<ItemResponse, 'ext' | 'mime'>): boolean {
	return (
		(item.ext ?? '').toLowerCase() === 'svg' || item.mime === 'image/svg+xml'
	);
}

/** True for video Items (poster/sprite derivatives, play-original is #12). */
export function isVideoItem(
	item: Pick<ItemResponse, 'mime' | 'duration_ms'>
): boolean {
	return (item.mime ?? '').startsWith('video/') || item.duration_ms !== null;
}

/**
 * Gallery thumb tier for one rendered tile box (#47): the smallest
 * long-edge tier covering `max(width, height)` at the device pixel
 * ratio (clamped to 2x). Per-tile sizing avoids serving thumb1024 to
 * square/portrait tiles that render a few hundred CSS px.
 */
export function thumbTierForSize(
	width: number,
	height: number,
	devicePixelRatio = 1
): DerivativeName {
	const dpr = Number.isFinite(devicePixelRatio)
		? Math.min(2, Math.max(1, devicePixelRatio))
		: 1;
	const needed = Math.max(width, height) * dpr;
	if (needed <= 128) {
		return 'thumb128';
	}
	if (needed <= 256) {
		return 'thumb256';
	}
	if (needed <= 512) {
		return 'thumb512';
	}
	return 'thumb1024';
}

/** First-run probe (#15): whether the single Owner exists (GET only). */
export function setupStatusQueryOptions() {
	return queryOptions({
		queryKey: ['auth.setupStatus'] as const,
		queryFn: async (): Promise<SetupStatusResponse> => {
			const { data } = await setupStatusAuthSetupStatusGet({
				throwOnError: true,
			});
			if (!data) {
				throw new Error('setup status failed');
			}
			return data;
		},
	});
}

/** Per-Query poll tracker (#38): keyed by Query identity (stable per cache entry) so the interval callback — recomputed on renders/setOptions — counts each fetched poll once via dataUpdatedAt. */
type PollTracker = {
	dataUpdatedAt: number;
	signature: string;
	unchangedPolls: number;
};

const pollTrackers = new WeakMap<object, PollTracker>();

/**
 * Next jobs poll delay (#38): `false` while hidden or idle; otherwise
 * the lib/jobs backoff ladder, resetting when lane counts change.
 */
function jobsPollInterval(query: {
	state: { data: JobsStatusResponse | undefined; dataUpdatedAt: number };
}): number | false {
	if (
		typeof document !== 'undefined' &&
		document.visibilityState === 'hidden'
	) {
		return false;
	}
	const { data } = query.state;
	if (!hasActiveLanes(data?.lanes)) {
		pollTrackers.delete(query);
		return false;
	}
	let tracker = pollTrackers.get(query);
	if (!tracker) {
		tracker = { dataUpdatedAt: -1, signature: '', unchangedPolls: 0 };
		pollTrackers.set(query, tracker);
	}
	if (query.state.dataUpdatedAt !== tracker.dataUpdatedAt) {
		const signature = countsSignature(data?.lanes);
		tracker.unchangedPolls =
			signature === tracker.signature ? tracker.unchangedPolls + 1 : 0;
		tracker.signature = signature;
		tracker.dataUpdatedAt = query.state.dataUpdatedAt;
	}
	return nextPollMs({ active: true, unchangedPolls: tracker.unchangedPolls });
}

/**
 * Jobs status (#15/#38): polls only while a lane has queued or running
 * work, with 2s→15s backoff on stagnant polls; pauses explicitly when
 * hidden (refetchIntervalInBackground: false + visibility guard), and
 * rests entirely when idle. Shared by the Jobs page and the global
 * JobsStatusWatcher (same key/cache entry — one fetch stream).
 */
export function jobsStatusQueryOptions() {
	return queryOptions({
		queryKey: ['jobs.status'] as const,
		queryFn: async (): Promise<JobsStatusResponse> => {
			const { data } = await jobsStatusJobsStatusGet({ throwOnError: true });
			if (!data) {
				throw new Error('jobs status failed');
			}
			return data;
		},
		refetchInterval: jobsPollInterval,
		refetchIntervalInBackground: false,
	});
}

/** Per-Item AI state rows for the Jobs view deep link (#15). */
export function itemAiStateQueryOptions(itemId: string) {
	return queryOptions({
		queryKey: ['jobs.itemAiState', itemId] as const,
		queryFn: async (): Promise<ItemAiStateResponse[]> => {
			const { data } = await itemAiStateJobsItemsItemIdAiStateGet({
				path: { item_id: itemId },
				throwOnError: true,
			});
			if (!data) {
				throw new Error('item ai state failed');
			}
			return data;
		},
		enabled: itemId.length > 0,
	});
}

/** Upload-byte progress for one in-flight file (#15, #60). */
export type UploadProgress = { loaded: number; total: number };

/** A rejected import upload carrying the API's status and error detail. */
export class ImportUploadError extends Error {
	readonly status: number;
	readonly detail: string;

	constructor(status: number, detail: string) {
		super(detail || `import failed (${status})`);
		this.name = 'ImportUploadError';
		this.status = status;
		this.detail = detail;
	}
}

/** API error `detail` from a failed upload body ('' when unreadable). */
function uploadErrorDetail(responseText: string): string {
	try {
		const body = JSON.parse(responseText) as { detail?: unknown };
		return typeof body.detail === 'string' ? body.detail : '';
	} catch {
		return '';
	}
}

/**
 * Upload one file with XHR progress (#15 import page, #60 Import dialog):
 * POSTs multipart to /imports/upload (or /imports/zip for archives) with
 * the CSRF double-submit header and the Save-to Folder path as a form
 * field. Progress is upload-byte progress (the API is single-request per
 * file, so server-side progress does not exist).
 */
export function uploadFileWithProgress(
	file: File,
	options: {
		endpoint: '/imports/upload' | '/imports/zip';
		folder?: string | null;
		onProgress?: (progress: UploadProgress) => void;
	}
): Promise<ImportResponse> {
	const { endpoint, folder, onProgress } = options;
	return new Promise((resolve, reject) => {
		const xhr = new XMLHttpRequest();
		const form = new FormData();
		form.append('file', file);
		if (folder) {
			form.append('folder', folder);
		}
		xhr.open('POST', endpoint);
		xhr.setRequestHeader('X-CSRF-Token', csrfTokenFromCookie());
		xhr.upload.onprogress = (event) => {
			if (event.lengthComputable && event.total > 0) {
				onProgress?.({ loaded: event.loaded, total: event.total });
			}
		};
		xhr.onload = () => {
			if (xhr.status >= 200 && xhr.status < 300) {
				try {
					resolve(JSON.parse(xhr.responseText) as ImportResponse);
				} catch {
					reject(new ImportUploadError(xhr.status, ''));
				}
			} else {
				reject(
					new ImportUploadError(xhr.status, uploadErrorDetail(xhr.responseText))
				);
			}
		};
		xhr.onerror = () => {
			reject(new ImportUploadError(0, ''));
		};
		xhr.send(form);
	});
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
