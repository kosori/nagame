import { IconArrowLeft, IconDownload } from '@tabler/icons-react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
	createFileRoute,
	Link,
	useLocation,
	useNavigate,
} from '@tanstack/react-router';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { FacetChips } from '@/components/gallery/facet-chips';
import {
	InspectorHost,
	InspectorPanel,
	InspectorTabs,
	useInspectorMode,
} from '@/components/item/inspector';
import { ItemPreview } from '@/components/item/item-preview';
import { QuickLookOverlay } from '@/components/item/quicklook';
import { Button, buttonVariants } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
	downloadUrl,
	facetsQueryOptions,
	foldersQueryOptions,
	itemQueryOptions,
} from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import { itemMetaLine } from '@/lib/inspector';
import type { LibraryInspectorTab, LibrarySearch } from '@/lib/search-params';
import {
	gallerySearchFromState,
	patchedGallerySearchParams,
	toggleTag,
} from '@/lib/search-params';
import { cn } from '@/lib/utils';

/** Item detail route: full preview stage + editable inspector (#12). */
export const Route = createFileRoute('/items/$itemId')({
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: ItemPage,
});

/** True when the keyboard target is a form/interactive element (Space types/activates there). */
function isInteractiveTarget(target: EventTarget | null): boolean {
	return (
		target instanceof HTMLElement &&
		Boolean(
			target.closest(
				'input, textarea, select, button, a, video, [contenteditable="true"]'
			)
		)
	);
}

/**
 * Detail workspace (#12/#64): chromeless (no sidebar), stage preview
 * (bg-stage token with an unconditional border so white media separates
 * in both themes) beside the inspector — docked at ≥1280, a right Sheet
 * at 768–1279, a bottom Sheet under the full-route preview below 768.
 * Space opens QuickLook, Esc returns to the library; the single-Item
 * original downloads byte-identical from the media endpoint and the AI
 * state link targets the existing Jobs deep link.
 */
function ItemPage() {
	const { itemId } = Route.useParams();
	const navigate = useNavigate();
	const location = useLocation();
	const queryClient = useQueryClient();
	const item = useQuery(itemQueryOptions(itemId));
	const mode = useInspectorMode();
	const [sheetOpen, setSheetOpen] = useState(false);
	const [quickLookOpen, setQuickLookOpen] = useState(false);
	// Detail tab is local controlled state (#37): this route has no search
	// schema, so unlike the gallery's URL `inspectorTab`, it never enters
	// the URL (reload returns to Properties).
	const [detailTab, setDetailTab] = useState<LibraryInspectorTab>('properties');
	// Carried gallery search from the tile click (#37). Reload/deep-link
	// without router state -> defaults: facet counts then reflect the
	// unfiltered library. See gallerySearchFromState.
	const { search: gallerySearch, smartFolder: carriedSmartFolder } = useMemo(
		() => gallerySearchFromState(location.state),
		[location.state]
	);
	const facets = useQuery(facetsQueryOptions(gallerySearch));
	const folders = useQuery(foldersQueryOptions());
	const isLoading: boolean = item.isPending;

	const openQuickLook = useCallback(() => {
		setQuickLookOpen(true);
	}, []);
	const closeQuickLook = useCallback(() => {
		setQuickLookOpen(false);
	}, []);
	const openSheet = useCallback(() => {
		setSheetOpen(true);
	}, []);
	const closeSheet = useCallback(() => {
		setSheetOpen(false);
	}, []);

	/** Back to the library, carrying this Item id for tile focus return. */
	const backToLibrary = useCallback(() => {
		void navigate({ to: '/', state: { focusItemId: itemId } });
	}, [navigate, itemId]);

	/** Post-trash: the Item is gone from the library — leave the stale
	 * detail page (its query would 404) for the gallery instead. */
	const onItemTrashed = useCallback(() => {
		void queryClient.invalidateQueries({ queryKey: ['items.detail', itemId] });
		backToLibrary();
	}, [backToLibrary, itemId, queryClient]);

	/**
	 * Touching a facet on detail leaves to the filtered gallery (#37):
	 * push `/` with the carried gallery search patched (same
	 * `toSearchParams` shape the gallery applies), so browser Back from
	 * that gallery returns to this detail Item.
	 */
	const applyFacetPatch = useCallback(
		(patch: Partial<LibrarySearch>) => {
			void navigate({
				to: '/',
				search: patchedGallerySearchParams(
					gallerySearch,
					patch,
					carriedSmartFolder
				),
			});
		},
		[carriedSmartFolder, gallerySearch, navigate]
	);
	const onToggleTag = useCallback(
		(tag: string) => {
			applyFacetPatch({ tags: toggleTag(gallerySearch.tags, tag) });
		},
		[applyFacetPatch, gallerySearch.tags]
	);
	const onSelectType = useCallback(
		(type: LibrarySearch['type']) => {
			applyFacetPatch({ type });
		},
		[applyFacetPatch]
	);
	const onSelectFolder = useCallback(
		(folder: string | undefined) => {
			applyFacetPatch({ folder });
		},
		[applyFacetPatch]
	);
	const onSelectShape = useCallback(
		(shape: LibrarySearch['shape']) => {
			applyFacetPatch({ shape });
		},
		[applyFacetPatch]
	);
	const onSelectFavorite = useCallback(
		(favorite: boolean | undefined) => {
			applyFacetPatch({ favorite });
		},
		[applyFacetPatch]
	);
	const onSelectExt = useCallback(
		(ext: string | undefined) => {
			applyFacetPatch({ ext });
		},
		[applyFacetPatch]
	);

	// Space = QuickLook from detail, unless focus is in a form/control.
	// Esc = back to library (same as the Back link), unless a layer
	// (QuickLook overlay / inspector Sheet) is open — those own their Esc.
	useEffect(() => {
		if (!item.data) {
			return;
		}
		function onKeyDown(event: KeyboardEvent): void {
			if (event.key === 'Escape') {
				if (quickLookOpen || sheetOpen) {
					return;
				}
				event.preventDefault();
				backToLibrary();
				return;
			}
			if (event.key !== ' ' || event.metaKey || event.ctrlKey || event.altKey) {
				return;
			}
			if (isInteractiveTarget(event.target)) {
				return;
			}
			event.preventDefault();
			openQuickLook();
		}
		window.addEventListener('keydown', onKeyDown);
		return () => {
			window.removeEventListener('keydown', onKeyDown);
		};
	}, [backToLibrary, item.data, openQuickLook, quickLookOpen, sheetOpen]);

	const { data } = item;
	const inspector = data ? (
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
						search={gallerySearch}
					/>
				) : (
					<Skeleton className='rounded-tile h-24' />
				)
			}
			onTabChange={setDetailTab}
			properties={
				<InspectorPanel items={[data]} onItemTrashed={onItemTrashed} />
			}
			tab={detailTab}
		/>
	) : null;

	return (
		<main className='flex h-dvh flex-col'>
			<div className='flex min-h-0 flex-1'>
				<div className='min-w-0 flex-1 overflow-y-auto'>
					<header className='flex flex-wrap items-center gap-2 p-4'>
						<Link
							className='text-primary flex w-fit items-center gap-1 text-sm hover:underline'
							state={{ focusItemId: itemId }}
							to='/'
						>
							<IconArrowLeft aria-hidden='true' className='size-4' />
							{en.detail.back}
						</Link>
						{data ? (
							<span className='ml-auto flex items-center gap-2'>
								<span className='text-meta text-muted-foreground hidden sm:block'>
									{en.detail.quickLookHint}
								</span>
								{mode === 'docked' ? null : (
									<Button
										onClick={openSheet}
										size='lg'
										type='button'
										variant='outline'
									>
										{en.inspector.open}
									</Button>
								)}
								<a
									className={cn(buttonVariants({ size: 'lg' }))}
									download
									href={downloadUrl(data.id)}
								>
									<IconDownload aria-hidden='true' className='size-4' />
									{en.detail.downloadOriginal}
								</a>
							</span>
						) : null}
					</header>

					{isLoading ? (
						<div className='px-4 pb-4'>
							<Skeleton className='rounded-panel h-96' />
						</div>
					) : data ? (
						<div className='flex flex-col gap-3 px-4 pb-4'>
							<div className='rounded-panel bg-stage border-border border p-4'>
								<ItemPreview item={data} />
							</div>
							<h1 className='text-xl font-semibold'>
								{data.title || en.gallery.itemTitleFallback}
							</h1>
							<p className='text-meta text-muted-foreground'>
								{itemMetaLine(data)}
							</p>
							<Link
								className='text-primary text-meta rounded-chip border-border w-fit border px-2 py-0.5 hover:underline'
								search={{ item: data.id }}
								to='/jobs'
							>
								{en.detail.aiState}
							</Link>
						</div>
					) : (
						<p className='text-muted-foreground px-4 text-sm'>
							{en.detail.notFound}
						</p>
					)}
				</div>
				<InspectorHost mode={mode} onClose={closeSheet} open={sheetOpen}>
					{inspector}
				</InspectorHost>
			</div>

			{data && quickLookOpen ? (
				<QuickLookOverlay
					item={data}
					onClose={closeQuickLook}
					onItemTrashed={onItemTrashed}
				/>
			) : null}
		</main>
	);
}
