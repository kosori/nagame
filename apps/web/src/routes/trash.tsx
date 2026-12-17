import type { TrashItemResponse } from '@nagame/api-client';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { JustifiedGallery } from '@/components/gallery/justified-gallery';
import { InspectorHost, useInspectorMode } from '@/components/item/inspector';
import { AppShell } from '@/components/shell/app-shell';
import { LibrarySidebar } from '@/components/shell/sidebar';
import { useLibrarySidebarData } from '@/components/shell/use-library-sidebar-data';
import { useStoredFlag } from '@/components/shell/use-stored-flag';
import { EmptyTrashDialog } from '@/components/trash/empty-trash-dialog';
import { TrashInspector } from '@/components/trash/trash-inspector';
import { TrashTopbar } from '@/components/trash/trash-topbar';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
	emptyTrash,
	restoreItem,
	trashPreviewQueryOptions,
	trashSearchQueryOptions,
} from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import { CAPTION_BAND } from '@/lib/justified';
import type { LibrarySearch } from '@/lib/search-params';
import { parseLibrarySearch } from '@/lib/search-params';
import {
	DEFAULT_DENSITY,
	GALLERY_CAPTIONS_KEY,
	INSPECTOR_COLLAPSED_KEY,
	SIDEBAR_COLLAPSED_KEY,
} from '@/lib/shell';
import {
	clampTrashOffset,
	TRASH_PAGE_LIMIT,
	trashPageBounds,
	trashPreviewCounts,
} from '@/lib/trash';

/** The sidebar keeps library semantics on Trash, so links start bare. */
const LIBRARY_LINKS_SEARCH: LibrarySearch = parseLibrarySearch({});

/** Trash view route (#13, #62): the same shell and inspector, read-only. */
export const Route = createFileRoute('/trash')({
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
 * Trash workspace (#62): the three-pane shell over an offset-paginated
 * gallery of ThumbHash tiles. Selection is local, the inspector is
 * read-only with Restore, Empty trash is the one destructive trigger, and
 * search/sort/filter stay out until #63.
 */
function TrashPage() {
	const queryClient = useQueryClient();
	const inspectorMode = useInspectorMode();
	const { counts, folders, onLogout, tags, username } = useLibrarySidebarData();
	const [offset, setOffset] = useState(0);
	const [density, setDensity] = useState(DEFAULT_DENSITY);
	const [selectedId, setSelectedId] = useState<string | null>(null);
	const [sidebarCollapsed, setSidebarCollapsed] = useStoredFlag(
		SIDEBAR_COLLAPSED_KEY
	);
	const [inspectorCollapsed, setInspectorCollapsed] = useStoredFlag(
		INSPECTOR_COLLAPSED_KEY
	);
	const [captions] = useStoredFlag(GALLERY_CAPTIONS_KEY, true);
	const [inspectorSheetOpen, setInspectorSheetOpen] = useState(false);
	const [emptyDialogOpen, setEmptyDialogOpen] = useState(false);
	const [restoreNotice, setRestoreNotice] = useState<string | null>(null);
	const [restoreFocusId, setRestoreFocusId] = useState<string | null>(null);
	const [focusEmptyHeading, setFocusEmptyHeading] = useState(false);
	const emptyHeadingRef = useRef<HTMLHeadingElement>(null);
	const emptiedRef = useRef(false);

	const trash = useQuery(trashSearchQueryOptions(TRASH_PAGE_LIMIT, offset));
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
	const isEmpty = !(isLoadingTrash || isTrashError) && total === 0;
	const previewCounts = trashPreviewCounts(preview.data);
	const selectedItem = useMemo<TrashItemResponse | null>(
		() => items.find((item) => item.id === selectedId) ?? null,
		[items, selectedId]
	);
	const selectedIds = useMemo(
		() => (selectedId ? new Set([selectedId]) : undefined),
		[selectedId]
	);

	// A restore or an empty can shrink the total below the current offset;
	// fall back to the last page instead of stranding the user.
	useEffect(() => {
		const clamped = clampTrashOffset(offset, total, TRASH_PAGE_LIMIT);
		if (clamped !== offset) {
			setOffset(clamped);
			setSelectedId(null);
		}
	}, [offset, total]);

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
		if (isEmpty) {
			setFocusEmptyHeading(false);
			emptyHeadingRef.current?.focus();
			return;
		}
		const timer = setTimeout(() => {
			setFocusEmptyHeading(false);
			if (isEmpty) {
				emptyHeadingRef.current?.focus();
			} else {
				focusGalleryScroller();
			}
		}, 800);
		return () => {
			clearTimeout(timer);
		};
	}, [focusEmptyHeading, isEmpty]);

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
	}, [trash]);

	const onEmptyTrash = useCallback(() => {
		setEmptyDialogOpen(true);
	}, []);

	const onCloseInspector = useCallback(() => {
		setInspectorSheetOpen(false);
	}, []);

	const onToggleSidebar = useCallback(() => {
		setSidebarCollapsed((current) => !current);
	}, [setSidebarCollapsed]);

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

	const inspectorPaneOpen = inspectorMode === 'docked' || inspectorSheetOpen;
	const emptyDisabled =
		isPreviewPending || isPreviewError || previewCounts.trashedCount === 0;

	return (
		<AppShell
			sidebar={
				<LibrarySidebar
					collapsed={sidebarCollapsed}
					counts={counts}
					current='trash'
					density={density}
					folders={folders.data ?? []}
					onDensityChange={onDensityChange}
					onLogout={onLogout}
					search={LIBRARY_LINKS_SEARCH}
					tags={tags.data ?? []}
					username={username}
				/>
			}
			topbar={
				<TrashTopbar
					collapsedSidebar={sidebarCollapsed}
					emptyDisabled={emptyDisabled}
					inspectorCollapsed={inspectorCollapsed}
					inspectorMode={inspectorMode}
					inspectorOpen={inspectorSheetOpen}
					onEmptyTrash={onEmptyTrash}
					onToggleInspector={onToggleInspector}
					onToggleSidebar={onToggleSidebar}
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

				{isLoadingTrash ? (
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
				) : isTrashError ? (
					<div className='flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center'>
						<p className='text-sm'>{en.trash.loadError}</p>
						<Button onClick={onRetry} type='button' variant='outline'>
							{en.gallery.retry}
						</Button>
					</div>
				) : total === 0 ? (
					<div className='flex flex-1 flex-col items-center justify-center gap-3 p-6 text-center'>
						<h2
							className='text-base font-semibold'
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
						<div className='border-border flex shrink-0 items-center gap-2 border-t px-4 py-2'>
							<Button
								disabled={offset === 0}
								onClick={onPrevious}
								size='sm'
								type='button'
								variant='outline'
							>
								{en.trash.previousPage}
							</Button>
							<span className='text-meta text-muted-foreground'>
								{en.trash.page(bounds.start, bounds.end, total)}
							</span>
							<Button
								disabled={offset + TRASH_PAGE_LIMIT >= total}
								onClick={onNext}
								size='sm'
								type='button'
								variant='outline'
							>
								{en.trash.nextPage}
							</Button>
						</div>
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
