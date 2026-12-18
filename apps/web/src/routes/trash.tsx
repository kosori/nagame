import type { TrashItemResponse } from '@nagame/api-client';
import { IconSearchOff, IconTrash } from '@tabler/icons-react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { createFileRoute, useNavigate } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { FacetChips } from '@/components/gallery/facet-chips';
import { JustifiedGallery } from '@/components/gallery/justified-gallery';
import { InspectorHost, useInspectorMode } from '@/components/item/inspector';
import { AppShell } from '@/components/shell/app-shell';
import { LibrarySidebar } from '@/components/shell/sidebar';
import { useLibrarySidebarData } from '@/components/shell/use-library-sidebar-data';
import { useQuerySearch } from '@/components/shell/use-query-search';
import { useSearchShortcut } from '@/components/shell/use-search-shortcut';
import { useSidebarDrawer } from '@/components/shell/use-sidebar-drawer';
import { useStoredFlag } from '@/components/shell/use-stored-flag';
import { EmptyTrashDialog } from '@/components/trash/empty-trash-dialog';
import { TrashInspector } from '@/components/trash/trash-inspector';
import { TrashTopbar } from '@/components/trash/trash-topbar';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
	emptyTrash,
	restoreItem,
	trashFacetsQueryOptions,
	trashPreviewQueryOptions,
	trashSearchQueryOptions,
} from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import { CAPTION_BAND } from '@/lib/justified';
import { toggleTag, UNFILTERED_LIBRARY_SEARCH } from '@/lib/search-params';
import {
	DEFAULT_DENSITY,
	GALLERY_CAPTIONS_KEY,
	INSPECTOR_COLLAPSED_KEY,
	SIDEBAR_COLLAPSED_KEY,
} from '@/lib/shell';
import { classifyTrashSurfaceState } from '@/lib/surface-state';
import {
	clampTrashOffset,
	TRASH_PAGE_LIMIT,
	trashPageBounds,
	trashPreviewCounts,
} from '@/lib/trash';
import type { TrashSearch, TrashSort } from '@/lib/trash-search';
import {
	clearTrashFiltersPatch,
	hasActiveTrashFilters,
	parseTrashSearch,
	rawTrashSearch,
	toTrashSearchParams,
} from '@/lib/trash-search';

/** Trash view route (#13, #62, #63): the shell over a queryable gallery. */
export const Route = createFileRoute('/trash')({
	validateSearch: (raw: Record<string, unknown>) => rawTrashSearch(raw),
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: TrashPage,
});

/** Focus the gallery scroller after the focused tile leaves the page. */
function focusGalleryScroller(): void {
	document.querySelector<HTMLElement>('[data-gallery-scroller]')?.focus();
}

/**
 * Trash pagination bar (#63/#69): Previous, the "Showing x–y of total"
 * range and Next at the default button size, gated by the page bounds.
 */
export function TrashPagination({
	start,
	end,
	total,
	previousDisabled,
	nextDisabled,
	onPrevious,
	onNext,
}: {
	start: number;
	end: number;
	total: number;
	previousDisabled: boolean;
	nextDisabled: boolean;
	onPrevious: () => void;
	onNext: () => void;
}) {
	return (
		<div className='border-border flex shrink-0 items-center gap-2 border-t px-4 py-2'>
			<Button
				disabled={previousDisabled}
				onClick={onPrevious}
				type='button'
				variant='outline'
			>
				{en.trash.previousPage}
			</Button>
			<span className='text-meta text-muted-foreground'>
				{en.trash.page(start, end, total)}
			</span>
			<Button
				disabled={nextDisabled}
				onClick={onNext}
				type='button'
				variant='outline'
			>
				{en.trash.nextPage}
			</Button>
		</div>
	);
}

/**
 * Trash workspace (#63): search, sort and filter over trashed Items, with
 * the query in the URL and the offset/selection local. Restore and Empty
 * trash keep the existing invalidation surface; the empty and no-matches
 * states stay distinct.
 */
function TrashPage() {
	const rawSearch = Route.useSearch();
	const search: TrashSearch = useMemo(
		() => parseTrashSearch(rawSearch as Record<string, unknown>),
		[rawSearch]
	);
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const inspectorMode = useInspectorMode();
	const { counts, folders, libraryTotal, onLogout, tags, username } =
		useLibrarySidebarData();
	const [offset, setOffset] = useState(0);
	const [density, setDensity] = useState(DEFAULT_DENSITY);
	const [selectedId, setSelectedId] = useState<string | null>(null);
	const [sidebarCollapsed, setSidebarCollapsed] = useStoredFlag(
		SIDEBAR_COLLAPSED_KEY
	);
	const { drawerOpen, onCloseDrawer, onToggleSidebar, sidebarMode } =
		useSidebarDrawer(setSidebarCollapsed);
	const [inspectorCollapsed, setInspectorCollapsed] = useStoredFlag(
		INSPECTOR_COLLAPSED_KEY
	);
	const [captions] = useStoredFlag(GALLERY_CAPTIONS_KEY, true);
	const [inspectorSheetOpen, setInspectorSheetOpen] = useState(false);
	const [emptyDialogOpen, setEmptyDialogOpen] = useState(false);
	const [restoreNotice, setRestoreNotice] = useState<string | null>(null);
	const [restoreFocusId, setRestoreFocusId] = useState<string | null>(null);
	const [focusEmptyHeading, setFocusEmptyHeading] = useState(false);
	const searchInputRef = useRef<HTMLInputElement>(null);
	const emptyHeadingRef = useRef<HTMLHeadingElement>(null);
	const emptiedRef = useRef(false);

	const trash = useQuery(
		trashSearchQueryOptions(search, TRASH_PAGE_LIMIT, offset)
	);
	const facets = useQuery(trashFacetsQueryOptions(search));
	const preview = useQuery(trashPreviewQueryOptions());
	// TanStack types `data` as present while it is still undefined during
	// the first load at runtime; the casts keep the guards type-honest.
	const isLoadingTrash: boolean = trash.isPending;
	const isTrashError: boolean = trash.isError;
	const isPreviewPending: boolean = preview.isPending;
	const isPreviewError: boolean = preview.isError;
	const items = trash.data?.items ?? [];
	const total = trash.data?.total ?? 0;
	const bounds = trashPageBounds(offset, total, TRASH_PAGE_LIMIT);
	const filtered = hasActiveTrashFilters(search);
	const previewCounts = trashPreviewCounts(preview.data);
	// The surface state comes from the shared classifier: empty trash is the
	// real preview total, no matches needs a filter, and a failed preview is
	// no verdict — never "Trash is empty".
	const surface = classifyTrashSurfaceState({
		status: isLoadingTrash ? 'pending' : isTrashError ? 'error' : 'success',
		total: trash.isSuccess ? total : undefined,
		filtered,
		previewStatus: isPreviewPending
			? 'pending'
			: isPreviewError
				? 'error'
				: 'success',
		previewTotal: preview.isSuccess ? previewCounts.trashedCount : undefined,
	});
	const isEmptyView = surface === 'empty-trash' || surface === 'no-matches';
	const selectedItem = useMemo<TrashItemResponse | null>(
		() => items.find((item) => item.id === selectedId) ?? null,
		[items, selectedId]
	);
	const selectedIds = useMemo(
		() => (selectedId ? new Set([selectedId]) : undefined),
		[selectedId]
	);

	const onResetPage = useCallback(() => {
		setOffset(0);
		setSelectedId(null);
	}, []);

	const onNavigateSearch = useCallback(
		(next: TrashSearch, replace: boolean) => {
			void navigate({
				to: '/trash',
				replace,
				search: toTrashSearchParams(next),
			});
		},
		[navigate]
	);

	/**
	 * Shared query input: facets and sort push history and reset the offset
	 * (a page-3 offset under a narrower query may not exist), and the typing
	 * debounce replaces history. Selection is dropped with its page.
	 */
	const { applySearch, clearFilters, onQChange, qInput } = useQuerySearch({
		clearPatch: clearTrashFiltersPatch,
		onChange: onResetPage,
		onNavigate: onNavigateSearch,
		search,
	});

	// `/` focuses search, unless the user is already typing somewhere.
	useSearchShortcut(searchInputRef);

	// A bookmarked Folder that has since been deleted cannot match any
	// trashed Item: clear it and refetch instead of erroring forever.
	useEffect(() => {
		if (!(search.folder && folders.isSuccess)) {
			return;
		}
		if ((folders.data ?? []).some((folder) => folder.id === search.folder)) {
			return;
		}
		setOffset(0);
		setSelectedId(null);
		void navigate({
			to: '/trash',
			replace: true,
			search: toTrashSearchParams({ ...search, folder: undefined }),
		});
	}, [folders.data, folders.isSuccess, navigate, search]);

	// A restore or an empty can shrink the total below the current offset;
	// fall back to the last page instead of stranding the user. Only a
	// settled page clamps: a pending next page has no total yet.
	const settledTotal = trash.isSuccess ? trash.data?.total : undefined;
	useEffect(() => {
		if (settledTotal === undefined) {
			return;
		}
		const clamped = clampTrashOffset(offset, settledTotal, TRASH_PAGE_LIMIT);
		if (clamped !== offset) {
			setOffset(clamped);
			setSelectedId(null);
		}
	}, [offset, settledTotal]);

	// A selection whose Item left the page can never populate the
	// inspector, so drop it rather than render an empty pane forever.
	useEffect(() => {
		if (
			selectedId &&
			!(isLoadingTrash || isTrashError) &&
			!items.some((item) => item.id === selectedId)
		) {
			setSelectedId(null);
		}
	}, [items, isTrashError, isLoadingTrash, selectedId]);

	// Post-restore focus fallback: the page emptied, so the heading takes
	// focus once the refreshed query renders it.
	useEffect(() => {
		if (!focusEmptyHeading) {
			return;
		}
		if (isEmptyView) {
			setFocusEmptyHeading(false);
			emptyHeadingRef.current?.focus();
			return;
		}
		const timer = setTimeout(() => {
			setFocusEmptyHeading(false);
			if (isEmptyView) {
				emptyHeadingRef.current?.focus();
			} else {
				focusGalleryScroller();
			}
		}, 800);
		return () => {
			clearTimeout(timer);
		};
	}, [focusEmptyHeading, isEmptyView]);

	const restoreMutation = useMutation({
		mutationFn: (itemId: string) => restoreItem(itemId),
		onSuccess: (restored, itemId) => {
			const index = items.findIndex((item) => item.id === itemId);
			const next = items[index + 1] ?? items[index - 1] ?? null;
			setSelectedId(null);
			setRestoreNotice(
				en.trash.restored(restored.title || en.gallery.itemTitleFallback)
			);
			if (next) {
				setRestoreFocusId(next.id);
			} else {
				setFocusEmptyHeading(true);
			}
			void queryClient.invalidateQueries({ queryKey: ['trash.list'] });
			void queryClient.invalidateQueries({ queryKey: ['trash.preview'] });
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
			void queryClient.invalidateQueries({ queryKey: ['items.detail'] });
		},
	});

	const emptyMutation = useMutation({
		mutationFn: (confirm: string) => emptyTrash(confirm),
		onSuccess: () => {
			emptiedRef.current = true;
			setSelectedId(null);
			setOffset(0);
			void queryClient.invalidateQueries({ queryKey: ['trash.list'] });
			void queryClient.invalidateQueries({ queryKey: ['trash.preview'] });
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
			void queryClient.invalidateQueries({ queryKey: ['items.detail'] });
		},
	});

	const onEmptyConfirm = useCallback(
		async (confirm: string) => {
			await emptyMutation.mutateAsync(confirm);
		},
		[emptyMutation]
	);

	/**
	 * Dialog close: Base UI returns focus to the trigger, but after a
	 * successful empty the trigger is disabled — send focus to the
	 * empty-state heading instead.
	 */
	const onEmptyDialogOpenChange = useCallback((open: boolean) => {
		setEmptyDialogOpen(open);
		if (open || !emptiedRef.current) {
			return;
		}
		emptiedRef.current = false;
		setFocusEmptyHeading(true);
	}, []);

	const onSelect = useCallback(
		(item: { id: string }) => {
			setRestoreNotice(null);
			setSelectedId((current) => (current === item.id ? null : item.id));
			setInspectorCollapsed(false);
			if (inspectorMode !== 'docked') {
				setInspectorSheetOpen(true);
			}
		},
		[inspectorMode, setInspectorCollapsed]
	);

	const onClearSelection = useCallback(() => {
		setSelectedId(null);
	}, []);

	const onRestore = useCallback(() => {
		if (selectedItem) {
			restoreMutation.mutate(selectedItem.id);
		}
	}, [restoreMutation, selectedItem]);

	const onPrevious = useCallback(() => {
		setSelectedId(null);
		setOffset((current) => Math.max(0, current - TRASH_PAGE_LIMIT));
	}, []);
	const onNext = useCallback(() => {
		setSelectedId(null);
		setOffset((current) => current + TRASH_PAGE_LIMIT);
	}, []);
	const onRetry = useCallback(() => {
		void trash.refetch();
		void preview.refetch();
	}, [preview, trash]);

	const onEmptyTrash = useCallback(() => {
		setEmptyDialogOpen(true);
	}, []);

	const onCloseInspector = useCallback(() => {
		setInspectorSheetOpen(false);
	}, []);

	const onToggleInspector = useCallback(() => {
		if (inspectorMode === 'docked') {
			setInspectorCollapsed((current) => !current);
			return;
		}
		if (inspectorSheetOpen) {
			setInspectorSheetOpen(false);
			return;
		}
		setInspectorCollapsed(false);
		setInspectorSheetOpen(true);
	}, [inspectorMode, inspectorSheetOpen, setInspectorCollapsed]);

	const onDensityChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setDensity(Number(event.target.value));
		},
		[]
	);

	const onSortSelect = useCallback(
		(sort: TrashSort) => {
			applySearch({ sort });
		},
		[applySearch]
	);

	const onToggleTag = useCallback(
		(tag: string) => {
			applySearch({ tags: toggleTag(search.tags, tag) });
		},
		[applySearch, search.tags]
	);

	const onSelectType = useCallback(
		(type: TrashSearch['type']) => {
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
		(shape: TrashSearch['shape']) => {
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

	const inspectorPaneOpen = inspectorMode === 'docked' || inspectorSheetOpen;
	const emptyDisabled =
		isPreviewPending || isPreviewError || previewCounts.trashedCount === 0;
	const facetFolders = folders.data ?? [];
	const filterControls = {
		facets: facets.data,
		folders: facetFolders,
		onSelectExt,
		onSelectFavorite,
		onSelectFolder,
		onSelectShape,
		onSelectType,
		onToggleTag,
		search,
	};
	const trashFilter = facets.data ? (
		<FacetChips {...filterControls} facets={facets.data} />
	) : (
		<Skeleton className='rounded-tile h-24' />
	);

	return (
		<AppShell
			sidebar={
				<LibrarySidebar
					collapsed={sidebarCollapsed}
					counts={counts}
					current='trash'
					density={density}
					folders={facetFolders}
					libraryTotal={libraryTotal}
					mode={sidebarMode}
					onClose={onCloseDrawer}
					onDensityChange={onDensityChange}
					onLogout={onLogout}
					open={drawerOpen}
					search={UNFILTERED_LIBRARY_SEARCH}
					tags={tags.data ?? []}
					username={username}
				/>
			}
			topbar={
				<TrashTopbar
					collapsedSidebar={sidebarCollapsed}
					emptyDisabled={emptyDisabled}
					filters={filterControls}
					inspectorCollapsed={inspectorCollapsed}
					inspectorMode={inspectorMode}
					inspectorOpen={inspectorSheetOpen}
					onClearFilters={clearFilters}
					onEmptyTrash={onEmptyTrash}
					onQChange={onQChange}
					onSortSelect={onSortSelect}
					onToggleInspector={onToggleInspector}
					onToggleSidebar={onToggleSidebar}
					qInput={qInput}
					search={search}
					searchInputRef={searchInputRef}
					sidebarMode={sidebarMode}
					sidebarOpen={drawerOpen}
				/>
			}
		>
			<div className='flex min-w-0 flex-1 flex-col'>
				<EmptyTrashDialog
					onConfirm={onEmptyConfirm}
					onOpenChange={onEmptyDialogOpenChange}
					open={emptyDialogOpen}
					preview={preview.data}
				/>
				<p aria-live='polite' className='sr-only' role='status'>
					{isLoadingTrash ? en.gallery.loading : (restoreNotice ?? '')}
				</p>

				{surface === 'loading' ? (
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
				) : surface === 'error' ? (
					<div className='flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center'>
						<p className='text-sm'>
							{isPreviewError && !isTrashError
								? en.trash.previewError
								: en.trash.loadError}
						</p>
						<Button onClick={onRetry} type='button' variant='outline'>
							{en.gallery.retry}
						</Button>
					</div>
				) : surface === 'no-matches' ? (
					<div className='flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center'>
						<IconSearchOff
							aria-hidden='true'
							className='text-muted-foreground size-12 md:size-16'
						/>
						<h2
							className='text-xl font-semibold'
							data-trash-empty-heading=''
							ref={emptyHeadingRef}
							tabIndex={-1}
						>
							{en.gallery.zeroResultsTitle}
						</h2>
						<p className='text-muted-foreground max-w-prose text-sm'>
							{en.gallery.zeroResultsBody}
						</p>
						<Button onClick={clearFilters} type='button' variant='outline'>
							{en.gallery.zeroResultsClear}
						</Button>
					</div>
				) : surface === 'empty-trash' ? (
					<div className='flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center'>
						<IconTrash
							aria-hidden='true'
							className='text-muted-foreground size-12 md:size-16'
						/>
						<h2
							className='text-xl font-semibold'
							data-trash-empty-heading=''
							ref={emptyHeadingRef}
							tabIndex={-1}
						>
							{en.trash.emptyTitle}
						</h2>
						<p className='text-muted-foreground max-w-prose text-sm'>
							{en.trash.emptyBody}
						</p>
					</div>
				) : (
					<>
						<JustifiedGallery
							captions={captions}
							focusItemId={restoreFocusId}
							items={items}
							onToggleSelect={onSelect}
							resetKey={offset}
							selectedIds={selectedIds}
							targetRowHeight={density}
							variant='trash'
						/>
						<TrashPagination
							end={bounds.end}
							nextDisabled={offset + TRASH_PAGE_LIMIT >= total}
							onNext={onNext}
							onPrevious={onPrevious}
							previousDisabled={offset === 0}
							start={bounds.start}
							total={total}
						/>
					</>
				)}
			</div>

			<InspectorHost
				ariaLabel={en.inspector.properties}
				collapsed={inspectorCollapsed}
				mode={inspectorMode}
				onClose={onCloseInspector}
				open={inspectorPaneOpen}
			>
				<TrashInspector
					filter={trashFilter}
					onClearSelection={onClearSelection}
					onRestore={onRestore}
					preview={preview.data}
					previewError={isPreviewError}
					previewPending={isPreviewPending}
					restoreError={restoreMutation.isError}
					restoring={restoreMutation.isPending}
					selected={selectedItem}
				/>
			</InspectorHost>
		</AppShell>
	);
}
