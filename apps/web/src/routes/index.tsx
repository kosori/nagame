import type { SearchResponse } from '@nagame/api-client';
import { IconPhoto } from '@tabler/icons-react';
import {
	useInfiniteQuery,
	useQuery,
	useQueryClient,
} from '@tanstack/react-query';
import {
	createFileRoute,
	Link,
	useLocation,
	useNavigate,
} from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { FacetChips } from '@/components/gallery/facet-chips';
import { JustifiedGallery } from '@/components/gallery/justified-gallery';
import {
	InspectorHost,
	InspectorPanel,
	InspectorTabs,
	useInspectorMode,
} from '@/components/item/inspector';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
	createFolder,
	facetsQueryOptions,
	foldersQueryOptions,
	itemQueryOptions,
	logout,
	meQueryOptions,
	searchFirstItemId,
	searchInfiniteOptions,
} from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import { inspectorPanelItems } from '@/lib/inspector';
import {
	isCreatedSort,
	pageUntilJumpTarget,
	resolveJumpTarget,
} from '@/lib/jump-to-date';
import type {
	LibraryInspectorTab,
	LibrarySearch,
	LibrarySort,
} from '@/lib/search-params';
import {
	hasActiveFilters,
	itemsQueryKey,
	LIBRARY_FOLDER_SCOPES,
	LIBRARY_SORTS,
	parseLibrarySearch,
	rawLibrarySearch,
	toggleTag,
	toSearchParams,
} from '@/lib/search-params';

const DEBOUNCE_MS = 250;
const DEFAULT_DENSITY = 180;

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
	const [creatingFolder, setCreatingFolder] = useState(false);
	const [newFolderName, setNewFolderName] = useState('');
	const inspectorMode = useInspectorMode();
	const searchInputRef = useRef<HTMLInputElement>(null);

	const me = useQuery(meQueryOptions());
	const folders = useQuery(foldersQueryOptions());
	const facets = useQuery(facetsQueryOptions(search));
	const results = useInfiniteQuery(searchInfiniteOptions(search));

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
		applySearch({
			q: '',
			tags: [],
			type: undefined,
			folder: undefined,
			folderScope: 'subtree',
			after: undefined,
			shape: undefined,
			favorite: undefined,
			ext: undefined,
		});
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

	const onSortChange = useCallback(
		(event: React.ChangeEvent<HTMLSelectElement>) => {
			applySearch({ sort: event.target.value as LibrarySort });
		},
		[applySearch]
	);

	const onFolderChange = useCallback(
		(event: React.ChangeEvent<HTMLSelectElement>) => {
			applySearch({ folder: event.target.value || undefined });
		},
		[applySearch]
	);

	const onFolderScopeChange = useCallback(
		(event: React.ChangeEvent<HTMLSelectElement>) => {
			applySearch({
				folderScope: event.target.value as LibrarySearch['folderScope'],
			});
		},
		[applySearch]
	);

	const onCreateFolder = useCallback(async () => {
		const name = newFolderName.trim();
		if (!name) {
			return;
		}
		const createdFolder = await createFolder(name, search.folder ?? null).catch(
			() => null
		);
		if (!createdFolder) {
			return; // keep the form open so the name can be retried
		}
		setNewFolderName('');
		setCreatingFolder(false);
		await queryClient.invalidateQueries({ queryKey: ['folders.list'] });
	}, [newFolderName, queryClient, search.folder]);

	const onNewFolderNameChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setNewFolderName(event.target.value);
		},
		[]
	);

	const onStartCreateFolder = useCallback(() => {
		setCreatingFolder(true);
	}, []);

	const onCancelCreateFolder = useCallback(() => {
		setCreatingFolder(false);
		setNewFolderName('');
	}, []);

	const onCreateFolderClick = useCallback(() => {
		void onCreateFolder();
	}, [onCreateFolder]);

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
	const queryKeyId = JSON.stringify(itemsQueryKey(search));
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
		if (!pickedDate || jumpPendingRef.current) {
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
	}, [items, search]);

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
			applySearch({
				selectedItem: isSelected
					? search.selectedItem === item.id
						? undefined
						: search.selectedItem
					: item.id,
				inspectorTab: search.inspectorTab ?? 'properties',
			});
		},
		[
			applySearch,
			effectiveSelectedIds,
			search.inspectorTab,
			search.selectedItem,
		]
	);

	const onClearSelection = useCallback(() => {
		setSelectedIds(new Set());
		if (search.selectedItem) {
			applySearch({ selectedItem: undefined });
		}
	}, [applySearch, search.selectedItem]);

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
		search.folder &&
		!search.q &&
		search.tags.length === 0 &&
		!search.type &&
		!search.after &&
		!search.shape &&
		search.favorite === undefined &&
		!search.ext;

	return (
		<div className='flex h-dvh flex-col'>
			<header className='border-border bg-background flex shrink-0 flex-col gap-2 border-b p-3'>
				<div className='flex flex-wrap items-center gap-2'>
					<span className='flex items-center gap-2 font-semibold'>
						<IconPhoto aria-hidden='true' className='text-primary size-5' />
						{en.appName}
					</span>
					<span className='text-meta text-muted-foreground'>{en.tagline}</span>
					<span className='ml-auto flex items-center gap-2'>
						{inspectorMode === 'docked' ? null : (
							<Button
								onClick={onOpenInspector}
								size='sm'
								type='button'
								variant='outline'
							>
								{en.inspector.open}
								{effectiveSelectedIds.size > 0
									? ` (${effectiveSelectedIds.size})`
									: ''}
							</Button>
						)}
						{me.data ? (
							<span className='text-meta text-muted-foreground'>
								{me.data.username}
							</span>
						) : null}
						<Link className='text-primary text-sm hover:underline' to='/import'>
							{en.nav.import}
						</Link>
						<Link className='text-primary text-sm hover:underline' to='/jobs'>
							{en.nav.jobs}
						</Link>
						<Link className='text-primary text-sm hover:underline' to='/trash'>
							{en.nav.trash}
						</Link>
						<Button
							onClick={onLogout}
							size='sm'
							type='button'
							variant='outline'
						>
							{en.nav.logout}
						</Button>
					</span>
				</div>
				<div className='flex flex-wrap items-center gap-2'>
					<label className='sr-only' htmlFor='library-search'>
						{en.search.label}
					</label>
					<span className='relative min-w-48 flex-1'>
						<input
							className='rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring h-8 w-full border bg-transparent px-2.5 text-sm outline-none'
							id='library-search'
							onChange={onQChange}
							placeholder={en.search.placeholder}
							ref={searchInputRef}
							type='search'
							value={qInput}
						/>
						<kbd className='text-meta text-muted-foreground pointer-events-none absolute top-1/2 right-2 hidden -translate-y-1/2 sm:block'>
							{en.search.hint}
						</kbd>
					</span>
					<label className='text-meta text-muted-foreground flex items-center gap-1'>
						{en.search.sortLabel}
						<select
							aria-label={en.search.sortLabel}
							className='rounded-control border-input bg-background text-foreground h-8 border px-1.5 text-sm'
							onChange={onSortChange}
							value={search.sort}
						>
							{LIBRARY_SORTS.map((sort) => (
								<option key={sort} value={sort}>
									{en.search.sort[sort]}
								</option>
							))}
						</select>
					</label>
					<label className='text-meta text-muted-foreground flex items-center gap-1'>
						{en.search.folderLabel}
						<select
							aria-label={en.search.folderLabel}
							className='rounded-control border-input bg-background text-foreground h-8 max-w-52 border px-1.5 text-sm'
							onChange={onFolderChange}
							value={search.folder ?? ''}
						>
							<option value=''>{en.search.allFolders}</option>
							{(folders.data ?? []).map((folder) => (
								<option key={folder.id} value={folder.id}>
									{folder.path}
								</option>
							))}
						</select>
					</label>
					<label className='text-meta text-muted-foreground flex items-center gap-1'>
						{en.search.folderScopeLabel}
						<select
							aria-label={en.search.folderScopeLabel}
							className='rounded-control border-input bg-background text-foreground h-8 border px-1.5 text-sm'
							disabled={!search.folder}
							onChange={onFolderScopeChange}
							value={search.folderScope}
						>
							{LIBRARY_FOLDER_SCOPES.map((scope) => (
								<option key={scope} value={scope}>
									{scope === 'direct'
										? en.search.folderScopeDirect
										: en.search.folderScopeSubtree}
								</option>
							))}
						</select>
					</label>
					{creatingFolder ? (
						<span className='flex items-center gap-1'>
							<input
								aria-label={en.search.folderNamePlaceholder}
								className='rounded-control border-input placeholder:text-muted-foreground focus-visible:border-ring h-8 w-36 border bg-transparent px-2 text-sm outline-none'
								onChange={onNewFolderNameChange}
								placeholder={en.search.folderNamePlaceholder}
								value={newFolderName}
							/>
							<Button
								onClick={onCreateFolderClick}
								size='sm'
								type='button'
								variant='outline'
							>
								{en.search.createFolder}
							</Button>
							<Button
								onClick={onCancelCreateFolder}
								size='sm'
								type='button'
								variant='ghost'
							>
								{en.search.cancel}
							</Button>
						</span>
					) : (
						<Button
							onClick={onStartCreateFolder}
							size='sm'
							type='button'
							variant='ghost'
						>
							{en.search.newFolder}
						</Button>
					)}
					<label className='text-meta text-muted-foreground flex items-center gap-1'>
						{en.search.dateLabel}
						<input
							aria-label={en.search.dateLabel}
							className='rounded-control border-input bg-background text-foreground h-8 border px-1.5 text-sm'
							disabled={jumpPending}
							onChange={onDateChange}
							type='date'
							value={search.after ?? ''}
						/>
					</label>
					<Button
						disabled={!search.after || jumpPending}
						onClick={onJumpClick}
						size='sm'
						type='button'
						variant='outline'
					>
						{en.search.jumpToDate}
					</Button>
					<label className='text-meta text-muted-foreground flex items-center gap-1'>
						{en.search.densityLabel}
						<input
							aria-label={en.search.densityLabel}
							className='accent-primary'
							max={320}
							min={96}
							onChange={onDensityChange}
							step={8}
							type='range'
							value={density}
						/>
					</label>
				</div>
			</header>

			<div
				aria-live='polite'
				className='text-meta text-muted-foreground shrink-0 px-4 pt-2'
			>
				{jumpPending
					? en.search.jumping
					: isLoadingResults
						? en.gallery.loading
						: total === undefined
							? ''
							: en.search.results(total)}
			</div>

			{jumpNotice ? (
				<div className='shrink-0 px-4 pt-2'>
					<span className='rounded-chip border-border text-meta border px-2 py-0.5'>
						{jumpNotice}
					</span>
				</div>
			) : null}

			{smartFolder ? (
				<div className='flex shrink-0 items-center gap-2 px-4 pt-2'>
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
				</div>
			) : null}

			<div className='flex min-h-0 flex-1'>
				<div className='flex min-w-0 flex-1 flex-col'>
					{isLoadingResults ? (
						<div className='grid flex-1 grid-cols-4 gap-2 overflow-hidden p-4'>
							{Array.from({ length: 12 }, (_, index) => (
								<Skeleton className='rounded-tile h-40' key={index} />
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
							<InspectorPanel
								items={selectedItems}
								onClearSelection={
									effectiveSelectedIds.size > 0 ? onClearSelection : undefined
								}
							/>
						}
						tab={inspectorTab}
					/>
				</InspectorHost>
			</div>
		</div>
	);
}
