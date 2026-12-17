import type { SearchResponse } from '@nagame/api-client';
import {
	useInfiniteQuery,
	useQuery,
	useQueryClient,
} from '@tanstack/react-query';
import {
	createFileRoute,
	useLocation,
	useNavigate,
} from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { FacetChips } from '@/components/gallery/facet-chips';
import { JustifiedGallery } from '@/components/gallery/justified-gallery';
import { ImportDialog } from '@/components/import/import-dialog';
import {
	InspectorEmptyPanel,
	InspectorHost,
	InspectorPanel,
	InspectorTabs,
	useInspectorMode,
} from '@/components/item/inspector';
import { AppShell } from '@/components/shell/app-shell';
import { LibrarySidebar } from '@/components/shell/sidebar';
import { LibraryTopbar } from '@/components/shell/topbar';
import { useSidebarMode } from '@/components/shell/use-sidebar-mode';
import { useStoredFlag } from '@/components/shell/use-stored-flag';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
	facetsQueryOptions,
	foldersQueryOptions,
	itemQueryOptions,
	logout,
	meQueryOptions,
	searchFirstItemId,
	searchInfiniteOptions,
	tagsQueryOptions,
	untaggedCountQueryOptions,
} from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import { inspectorPanelItems } from '@/lib/inspector';
import {
	isCreatedSort,
	pageUntilJumpTarget,
	resolveJumpTarget,
} from '@/lib/jump-to-date';
import { CAPTION_BAND } from '@/lib/justified';
import type {
	LibraryInspectorTab,
	LibrarySearch,
	LibrarySort,
	SmartViewContext,
} from '@/lib/search-params';
import {
	clearFiltersPatch,
	clearSelectionPatch,
	hasActiveFilters,
	itemsQueryKey,
	parseLibrarySearch,
	rawLibrarySearch,
	selectionTogglePatch,
	toggleTag,
	toSearchParams,
} from '@/lib/search-params';
import {
	GALLERY_CAPTIONS_KEY,
	INSPECTOR_COLLAPSED_KEY,
	librarySidebarCounts,
	libraryViewLabel,
	SIDEBAR_COLLAPSED_KEY,
} from '@/lib/shell';

const DEBOUNCE_MS = 250;
const DEFAULT_DENSITY = 180;
/** Library-scoped count query: the unfiltered library facets (#57). */
const LIBRARY_COUNTS_SEARCH: LibrarySearch = parseLibrarySearch({});

/** Library gallery route: search state lives in URL params (Zod-validated). */
export const Route = createFileRoute('/')({
	validateSearch: (raw: Record<string, unknown>) => rawLibrarySearch(raw),
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: LibraryPage,
});

/** Is the keyboard target a form field where `/` should type, not focus search? */
function isFormTarget(target: EventTarget | null): boolean {
	return (
		target instanceof HTMLElement &&
		Boolean(target.closest('input, textarea, select, [contenteditable="true"]'))
	);
}

/** Gallery home: toolbar (search/facets/density), justified virtualized grid. */
function LibraryPage() {
	const rawSearch = Route.useSearch();
	const search: LibrarySearch = useMemo(
		() => parseLibrarySearch(rawSearch as Record<string, unknown>),
		[rawSearch]
	);
	const navigate = useNavigate();
	const location = useLocation();
	// Return-from-detail focus target (Back/Esc/post-trash router state).
	const focusState = location.state as { focusItemId?: unknown } | null;
	const focusItemIdFromState =
		typeof focusState?.focusItemId === 'string' ? focusState.focusItemId : null;
	const queryClient = useQueryClient();
	const [qInput, setQInput] = useState(search.q);
	const [density, setDensity] = useState(DEFAULT_DENSITY);
	const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
		new Set()
	);
	const [sidebarCollapsed, setSidebarCollapsed] = useStoredFlag(
		SIDEBAR_COLLAPSED_KEY
	);
	const [inspectorCollapsed, setInspectorCollapsed] = useStoredFlag(
		INSPECTOR_COLLAPSED_KEY
	);
	const [captions, setCaptions] = useStoredFlag(GALLERY_CAPTIONS_KEY, true);
	const inspectorMode = useInspectorMode();
	const sidebarMode = useSidebarMode();
	// A drawer belongs to one layout and one location: a resize into the
	// panel or any navigation closes it, so it cannot reappear stale.
	const drawerScope = `${sidebarMode}:${location.href}`;
	const [drawer, setDrawer] = useState({ open: false, scope: drawerScope });
	const drawerOpen = drawer.open;
	const searchInputRef = useRef<HTMLInputElement>(null);
	const [importOpen, setImportOpen] = useState(false);

	const me = useQuery(meQueryOptions());
	const folders = useQuery(foldersQueryOptions());
	const tags = useQuery(tagsQueryOptions());
	const tagNames = useMemo(
		() => tags.data?.map((tag) => tag.name),
		[tags.data]
	);
	// Smart-view data joins the AST for both the items and facets queries;
	// an undefined list means its registry query has not succeeded yet.
	const smartView: SmartViewContext = useMemo(
		() => ({
			folderIds: folders.data?.map((folder) => folder.id),
			tagNames,
		}),
		[folders.data, tagNames]
	);
	// Untagged must not run before the tag registry succeeds (#57), and
	// Uncategorized waits for the Folder list to know the ids to exclude.
	const smartReady =
		search.view === 'uncategorized'
			? folders.isSuccess
			: search.view === 'untagged'
				? tags.isSuccess
				: true;
	const facets = useQuery(facetsQueryOptions(search, smartView, smartReady));
	const results = useInfiniteQuery(
		searchInfiniteOptions(search, smartView, smartReady)
	);
	const libraryFacets = useQuery(facetsQueryOptions(LIBRARY_COUNTS_SEARCH));
	const untaggedCount = useQuery(untaggedCountQueryOptions(tagNames ?? []));
	const counts = librarySidebarCounts({
		facets: libraryFacets.data,
		folders: folders.data ?? [],
		tags: tags.data,
		untaggedCount: untaggedCount.data,
	});

	// TanStack types `data` as present while it is still undefined during
	// the first load at runtime; the cast keeps the guard type-honest.
	const loadedPages = (results.data as { pages: SearchResponse[] } | undefined)
		?.pages;
	const items = useMemo(
		() => loadedPages?.flatMap((page) => page.items) ?? [],
		[loadedPages]
	);
	// Jump-to-date (#36): separate from the `after` FILTER (which stays
	// an imported_at filter). A jump resolves the target server-side,
	// pages to it (bounded, generation-cancelled), then the gallery
	// scrolls once the target is loaded. Jumping never writes `after`.
	const [jumpPending, setJumpPending] = useState(false);
	const [jumpNotice, setJumpNotice] = useState<string | null>(null);
	const [jumpTargetId, setJumpTargetId] = useState<string | null>(null);
	const jumpGenerationRef = useRef(0);
	const jumpPendingRef = useRef<boolean>(false);
	const resultsRef = useRef(results);
	// Latest infinite-query handle for the jump loop's fetchNextPage.
	useEffect(() => {
		resultsRef.current = results;
	}, [results]);
	// URL single selection (#34): inspector selection/tab live in the URL,
	// bulk multi-select stays local. Effective selection = local ∪ URL id.
	const effectiveSelectedIds = useMemo(() => {
		const next = new Set(selectedIds);
		if (search.selectedItem) {
			next.add(search.selectedItem);
		}
		return next;
	}, [selectedIds, search.selectedItem]);
	const inspectorTab = search.inspectorTab ?? 'properties';
	// Presence of inspectorTab is the sheet-open signal below 1280
	// (docked mode stores the tab and ignores presence). Raw pass-through.
	const inspectorOpen = Boolean(search.inspectorTab);
	// A selection is never invisible: selecting an Item reopens a collapsed
	// docked inspector without touching the tab.
	const hasSelection = effectiveSelectedIds.size > 0;
	useEffect(() => {
		if (hasSelection) {
			setInspectorCollapsed(false);
		}
	}, [hasSelection, setInspectorCollapsed]);
	const { smartFolder } = rawSearch;
	// Deep-link/reload: a selectedItem outside the loaded pages is fetched
	// by id (existing detail query) so the inspector still populates.
	const urlItemLoaded = search.selectedItem
		? items.some((item) => item.id === search.selectedItem)
		: false;
	const detailItem = useQuery({
		...itemQueryOptions(search.selectedItem ?? ''),
		enabled:
			Boolean(search.selectedItem) &&
			!urlItemLoaded &&
			!items.some((item) => effectiveSelectedIds.has(item.id)),
	});
	const selectedItems = useMemo(
		() =>
			inspectorPanelItems({
				loadedItems: items,
				selectedIds,
				selectedItem: search.selectedItem,
				detailItem: detailItem.data,
			}),
		[detailItem.data, items, search.selectedItem, selectedIds]
	);
	const total = loadedPages?.[0]?.total;
	const isLoadingResults: boolean = results.isPending;

	// Keep the input in sync when the URL changes elsewhere (chips, reload).
	useEffect(() => {
		setQInput(search.q);
	}, [search.q]);

	// Typing: replace history, debounced 250ms.
	useEffect(() => {
		if (qInput === search.q) {
			return;
		}
		const timer = setTimeout(() => {
			void navigate({
				to: '/',
				replace: true,
				search: toSearchParams({ ...search, q: qInput }, smartFolder),
			});
		}, DEBOUNCE_MS);
		return () => {
			clearTimeout(timer);
		};
	}, [navigate, qInput, search, smartFolder]);

	// `/` focuses search, unless the user is already typing somewhere.
	useEffect(() => {
		function onKeyDown(event: KeyboardEvent): void {
			if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) {
				return;
			}
			if (isFormTarget(event.target)) {
				return;
			}
			event.preventDefault();
			searchInputRef.current?.focus();
			searchInputRef.current?.select();
		}
		window.addEventListener('keydown', onKeyDown);
		return () => {
			window.removeEventListener('keydown', onKeyDown);
		};
	}, []);

	/**
	 * Apply a search patch via URL params; filter/select/open changes push
	 * history, tab switches pass `replace` (no history spam). The raw
	 * smartFolder param rides along untouched (#34 pass-through).
	 */
	const applySearch = useCallback(
		(patch: Partial<LibrarySearch>, replace = false) => {
			void navigate({
				to: '/',
				replace,
				search: toSearchParams({ ...search, ...patch }, smartFolder),
			});
		},
		[navigate, search, smartFolder]
	);

	/** Drop every filter (and the typed query) back to the bare library. */
	const clearFilters = useCallback(() => {
		setQInput('');
		// Selection/tab deliberately retained: selection is not a filter.
		applySearch(clearFiltersPatch());
	}, [applySearch]);

	const onLogout = useCallback(async () => {
		await logout().catch(() => undefined);
		queryClient.clear();
		await navigate({ to: '/login', search: {} });
	}, [navigate, queryClient]);

	const onQChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setQInput(event.target.value);
		},
		[]
	);

	const onSortSelect = useCallback(
		(sort: LibrarySort) => {
			applySearch({ sort });
		},
		[applySearch]
	);

	/** Import in place (#60): the dialog owns the shared form, not a page trip. */
	const onImport = useCallback(() => {
		setImportOpen(true);
	}, []);

	const onDateChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			applySearch({ after: event.target.value || undefined });
		},
		[applySearch]
	);

	/** Cancel an in-flight jump (generation bump); no-op when idle. */
	const cancelJump = useCallback(() => {
		if (!jumpPendingRef.current) {
			return;
		}
		jumpGenerationRef.current += 1;
		jumpPendingRef.current = false;
		setJumpPending(false);
	}, []);

	// Any filter/sort/search change supersedes an in-flight jump (#36):
	// the generation bump stops the loop, and stale notice/target clear.
	// The view is in the cancellation id even when its registry is empty
	// and its AST matches gallery, so a Smart-view switch always cancels.
	const queryKeyId = JSON.stringify([
		itemsQueryKey(search, smartView),
		search.view,
	]);
	const prevQueryKeyIdRef = useRef(queryKeyId);
	useEffect(() => {
		if (prevQueryKeyIdRef.current === queryKeyId) {
			return;
		}
		prevQueryKeyIdRef.current = queryKeyId;
		jumpGenerationRef.current += 1;
		jumpPendingRef.current = false;
		setJumpPending(false);
		setJumpNotice(null);
		setJumpTargetId(null);
	}, [queryKeyId]);

	/**
	 * Jump to the picked date (#36): resolve the target server-side
	 * under the active filters, then page to it. Title sorts are a
	 * notice no-op; cap/exhaustion/failure always surface a notice.
	 */
	const onJumpToDate = useCallback(async () => {
		const pickedDate = search.after;
		if (!pickedDate || jumpPendingRef.current || !smartReady) {
			return;
		}
		jumpGenerationRef.current += 1;
		const generation = jumpGenerationRef.current;
		const isCancelled = () => jumpGenerationRef.current !== generation;
		setJumpNotice(null);
		setJumpTargetId(null);
		if (!isCreatedSort(search.sort)) {
			setJumpNotice(en.search.jumpTitleSortNotice);
			return;
		}
		jumpPendingRef.current = true;
		setJumpPending(true);
		try {
			const resolved = await resolveJumpTarget({
				search,
				localDate: pickedDate,
				fetchFirstItemId: searchFirstItemId,
				smart: smartView,
			});
			if (isCancelled()) {
				return;
			}
			if (resolved.kind === 'no-target') {
				setJumpNotice(en.search.jumpNoTargetNotice);
				return;
			}
			if (resolved.kind !== 'found') {
				setJumpNotice(en.search.jumpFailedNotice);
				return;
			}
			const outcome = await pageUntilJumpTarget({
				targetId: resolved.targetId,
				initialItemIds: items.map((item) => item.id),
				isCancelled,
				fetchNextPage: async () => {
					const pageResult = await resultsRef.current.fetchNextPage();
					const pages = pageResult.data?.pages ?? [];
					return {
						hasNextPage: pageResult.hasNextPage,
						itemIds: pages.flatMap((page) => page.items.map((item) => item.id)),
					};
				},
			});
			if (isCancelled()) {
				return;
			}
			if (outcome === 'found') {
				setJumpTargetId(resolved.targetId);
			} else if (outcome === 'cap') {
				setJumpNotice(en.search.jumpCapNotice);
			} else if (outcome === 'exhausted') {
				setJumpNotice(en.search.jumpNoTargetNotice);
			}
		} catch {
			if (!isCancelled()) {
				setJumpNotice(en.search.jumpFailedNotice);
			}
		} finally {
			if (!isCancelled()) {
				jumpPendingRef.current = false;
				setJumpPending(false);
			}
		}
	}, [items, search, smartReady, smartView]);

	const onJumpClick = useCallback(() => {
		void onJumpToDate();
	}, [onJumpToDate]);

	const onDensityChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setDensity(Number(event.target.value));
		},
		[]
	);

	const onToggleTag = useCallback(
		(tag: string) => {
			applySearch({ tags: toggleTag(search.tags, tag) });
		},
		[applySearch, search.tags]
	);

	const onSelectType = useCallback(
		(type: LibrarySearch['type']) => {
			applySearch({ type });
		},
		[applySearch]
	);

	const onSelectFolder = useCallback(
		(folder: string | undefined) => {
			applySearch({ folder });
		},
		[applySearch]
	);

	const onSelectShape = useCallback(
		(shape: LibrarySearch['shape']) => {
			applySearch({ shape });
		},
		[applySearch]
	);

	const onSelectFavorite = useCallback(
		(favorite: boolean | undefined) => {
			applySearch({ favorite });
		},
		[applySearch]
	);

	const onSelectExt = useCallback(
		(ext: string | undefined) => {
			applySearch({ ext });
		},
		[applySearch]
	);

	const onClearFolder = useCallback(() => {
		applySearch({ folder: undefined });
	}, [applySearch]);

	const onRetry = useCallback(() => {
		void results.refetch();
	}, [results]);

	const onLoadMore = useCallback(() => {
		void results.fetchNextPage();
	}, [results]);

	/**
	 * Toggle one Item in the multi-selection and open its inspector (#12,
	 * #34): bulk stays local; the singular URL `selectedItem` follows the
	 * toggle (push), and tab presence opens the sheet below 1280.
	 */
	const onToggleSelect = useCallback(
		(item: { id: string }) => {
			const isSelected = effectiveSelectedIds.has(item.id);
			setSelectedIds((current) => {
				const next = new Set(current);
				if (isSelected) {
					next.delete(item.id);
				} else {
					next.add(item.id);
				}
				return next;
			});
			applySearch(selectionTogglePatch(search, effectiveSelectedIds, item.id));
		},
		[applySearch, effectiveSelectedIds, search]
	);

	const onClearSelection = useCallback(() => {
		setSelectedIds(new Set());
		applySearch(clearSelectionPatch());
	}, [applySearch]);

	/** Open the inspector sheet (push); tab presence is the open signal. */
	const onOpenInspector = useCallback(() => {
		applySearch({ inspectorTab: search.inspectorTab ?? 'properties' });
	}, [applySearch, search.inspectorTab]);

	/** Close the inspector (push): drop the tab param, keep selection. */
	const onCloseInspector = useCallback(() => {
		applySearch({ inspectorTab: undefined });
	}, [applySearch]);

	/** Tab switch: replace, so tabbing never spams history (#34). */
	const onTabChange = useCallback(
		(tab: LibraryInspectorTab) => {
			applySearch({ inspectorTab: tab }, true);
		},
		[applySearch]
	);

	/** Dismiss the SmartFolder notice: replace the raw param away. */
	const onClearSmartFolder = useCallback(() => {
		void navigate({
			to: '/',
			replace: true,
			search: toSearchParams(search),
		});
	}, [navigate, search]);

	const filtered = hasActiveFilters(search);
	const folderOnly =
		search.view === 'gallery' &&
		search.folder &&
		!search.q &&
		search.tags.length === 0 &&
		!search.type &&
		!search.after &&
		!search.shape &&
		search.favorite === undefined &&
		!search.ext;

	const filterControls = {
		facets: facets.data,
		folders: folders.data ?? [],
		onSelectExt,
		onSelectFavorite,
		onSelectFolder,
		onSelectShape,
		onSelectType,
		onToggleTag,
		search,
	};

	/**
	 * Sidebar toggle: below 768 it opens/closes the navigation drawer;
	 * from 768 up it flips the 260 px panel ↔ 64 px rail, persisted
	 * locally.
	 */
	const onToggleSidebar = useCallback(() => {
		if (sidebarMode === 'drawer') {
			setDrawer((current) => ({ ...current, open: !current.open }));
			return;
		}
		setSidebarCollapsed((current) => !current);
	}, [setSidebarCollapsed, sidebarMode]);

	/** Close the drawer: Esc, backdrop, its close control, navigation. */
	const onCloseDrawer = useCallback(() => {
		setDrawer((current) => ({ ...current, open: false }));
	}, []);

	useEffect(() => {
		// Bail out (same state object) so a closed drawer costs no re-render.
		setDrawer((current) =>
			current.scope === drawerScope && !current.open
				? current
				: { open: false, scope: drawerScope }
		);
	}, [drawerScope]);

	/**
	 * Inspector toggle: docked collapse at ≥1280, the URL-backed sheet
	 * open below it (presence of `inspectorTab` stays the open signal).
	 */
	const onToggleInspector = useCallback(() => {
		if (inspectorMode === 'docked') {
			setInspectorCollapsed((current) => !current);
			return;
		}
		onOpenInspector();
	}, [inspectorMode, onOpenInspector, setInspectorCollapsed]);

	return (
		<AppShell
			sidebar={
				<LibrarySidebar
					collapsed={sidebarCollapsed}
					counts={counts}
					density={density}
					folders={folders.data ?? []}
					mode={sidebarMode}
					onClose={onCloseDrawer}
					onDensityChange={onDensityChange}
					onLogout={onLogout}
					open={drawerOpen}
					search={search}
					smartFolder={smartFolder}
					tags={tags.data ?? []}
					username={me.data?.username}
				/>
			}
			topbar={
				<LibraryTopbar
					captions={captions}
					collapsedSidebar={sidebarCollapsed}
					filters={filterControls}
					inspectorCollapsed={inspectorCollapsed}
					inspectorMode={inspectorMode}
					inspectorOpen={inspectorOpen}
					onClearFilters={clearFilters}
					onImport={onImport}
					onQChange={onQChange}
					onSortSelect={onSortSelect}
					onToggleCaptions={setCaptions}
					onToggleInspector={onToggleInspector}
					onToggleSidebar={onToggleSidebar}
					qInput={qInput}
					search={search}
					searchInputRef={searchInputRef}
					sidebarMode={sidebarMode}
					sidebarOpen={drawerOpen}
					viewLabel={libraryViewLabel(search, folders.data ?? [])}
				/>
			}
		>
			<div className='flex min-w-0 flex-1 flex-col'>
				<ImportDialog
					folders={folders.data ?? []}
					onOpenChange={setImportOpen}
					open={importOpen}
				/>
				<div className='flex shrink-0 flex-wrap items-center gap-2 px-4 pt-2'>
					<span aria-live='polite' className='text-meta text-muted-foreground'>
						{jumpPending
							? en.search.jumping
							: isLoadingResults
								? en.gallery.loading
								: total === undefined
									? ''
									: en.search.results(total)}
					</span>
					{jumpNotice ? (
						<span className='rounded-chip border-border text-meta border px-2 py-0.5'>
							{jumpNotice}
						</span>
					) : null}
					{smartFolder ? (
						<>
							<span className='rounded-chip border-border text-meta border px-2 py-0.5'>
								{en.search.smartFolderNotice}
							</span>
							<Button
								onClick={onClearSmartFolder}
								size='sm'
								type='button'
								variant='ghost'
							>
								{en.search.smartFolderClear}
							</Button>
						</>
					) : null}
				</div>

				{isLoadingResults ? (
					<div className='grid flex-1 grid-cols-4 gap-2 overflow-hidden p-4'>
						{Array.from({ length: 12 }, (_, index) => (
							<div key={index}>
								<Skeleton
									className='rounded-tile'
									style={{ height: density }}
								/>
								{captions ? (
									<Skeleton style={{ height: CAPTION_BAND }} />
								) : null}
							</div>
						))}
					</div>
				) : results.isError ? (
					<div className='flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center'>
						<p className='text-sm'>{en.gallery.loadError}</p>
						<Button onClick={onRetry} type='button' variant='outline'>
							{en.gallery.retry}
						</Button>
					</div>
				) : items.length === 0 ? (
					<div className='flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center'>
						{filtered ? (
							folderOnly ? (
								<>
									<h1 className='text-base font-semibold'>
										{en.gallery.emptyFolderTitle}
									</h1>
									<p className='text-muted-foreground max-w-prose text-sm'>
										{en.gallery.emptyFolderBody}
									</p>
									<Button
										onClick={onClearFolder}
										type='button'
										variant='outline'
									>
										{en.gallery.emptyFolderShowAll}
									</Button>
								</>
							) : (
								<>
									<h1 className='text-base font-semibold'>
										{en.gallery.zeroResultsTitle}
									</h1>
									<p className='text-muted-foreground max-w-prose text-sm'>
										{en.gallery.zeroResultsBody}
									</p>
									<Button
										onClick={clearFilters}
										type='button'
										variant='outline'
									>
										{en.gallery.zeroResultsClear}
									</Button>
								</>
							)
						) : (
							<>
								<h1 className='text-base font-semibold'>
									{en.gallery.emptyLibraryTitle}
								</h1>
								<p className='text-muted-foreground max-w-prose text-sm'>
									{en.gallery.emptyLibraryBody}
								</p>
							</>
						)}
					</div>
				) : (
					<JustifiedGallery
						captions={captions}
						focusItemId={focusItemIdFromState}
						gallerySearch={rawSearch}
						hasNextPage={results.hasNextPage}
						isFetchingNextPage={results.isFetchingNextPage}
						items={items}
						onLoadMore={onLoadMore}
						onToggleSelect={onToggleSelect}
						onUserScroll={cancelJump}
						scrollToItemId={jumpTargetId}
						selectedIds={effectiveSelectedIds}
						targetRowHeight={density}
					/>
				)}
				{filtered && items.length > 0 ? (
					<div className='shrink-0 px-4 pb-2'>
						<Button
							onClick={clearFilters}
							size='sm'
							type='button'
							variant='ghost'
						>
							{en.search.clearFilters}
						</Button>
					</div>
				) : null}
			</div>
			<InspectorHost
				ariaLabel={
					inspectorTab === 'filter'
						? en.inspector.filter
						: en.inspector.properties
				}
				collapsed={inspectorCollapsed}
				mode={inspectorMode}
				onClose={onCloseInspector}
				open={inspectorOpen}
			>
				<InspectorTabs
					filter={
						facets.data ? (
							<FacetChips
								facets={facets.data}
								folders={folders.data ?? []}
								onSelectExt={onSelectExt}
								onSelectFavorite={onSelectFavorite}
								onSelectFolder={onSelectFolder}
								onSelectShape={onSelectShape}
								onSelectType={onSelectType}
								onToggleTag={onToggleTag}
								search={search}
							/>
						) : (
							<Skeleton className='rounded-tile h-24' />
						)
					}
					onTabChange={onTabChange}
					properties={
						hasSelection ? (
							<InspectorPanel
								items={selectedItems}
								onClearSelection={onClearSelection}
							/>
						) : (
							<InspectorEmptyPanel
								after={search.after}
								jumpPending={jumpPending}
								onDateChange={onDateChange}
								onJump={onJumpClick}
							/>
						)
					}
					tab={inspectorTab}
				/>
			</InspectorHost>
		</AppShell>
	);
}
