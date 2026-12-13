import type { ItemResponse } from '@nagame/api-client';
import {
	IconPlayerPlay,
	IconSquare,
	IconSquareCheckFilled,
	IconStarFilled,
} from '@tabler/icons-react';
import { Link } from '@tanstack/react-router';
import { useVirtualizer } from '@tanstack/react-virtual';
import type * as React from 'react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { QuickLookOverlay } from '@/components/item/quicklook';
import type { DerivativeName } from '@/lib/api';
import {
	isSvgItem,
	isVideoItem,
	mediaUrl,
	thumbTierForHeight,
} from '@/lib/api';
import { en } from '@/lib/en';
import { spriteCellForFraction } from '@/lib/inspector';
import type { FocusKey, PackedRow } from '@/lib/justified';
import {
	anchorAt,
	aspectRatioOf,
	moveFocus,
	packRows,
	scrollTopForAnchor,
} from '@/lib/justified';
import type { RawLibrarySearch } from '@/lib/search-params';
import { thumbhashDataUrl } from '@/lib/thumbhash';
import { cn } from '@/lib/utils';

const GAP = 8;
const H_PADDING = 32;

const FOCUS_KEYS: ReadonlySet<string> = new Set([
	'ArrowLeft',
	'ArrowRight',
	'ArrowUp',
	'ArrowDown',
	'Home',
	'End',
	'PageUp',
	'PageDown',
]);

type GalleryProps = {
	items: ItemResponse[];
	targetRowHeight: number;
	hasNextPage?: boolean;
	isFetchingNextPage?: boolean;
	onLoadMore?: () => void;
	selectedIds?: ReadonlySet<string>;
	onToggleSelect?: (item: ItemResponse) => void;
	/** Jump-to-date target Item id (#36): scrolls its row into view
	 * once. The caller pages until the Item is loaded (bounded loop),
	 * so this only fires after it has entered the loaded items. */
	scrollToItemId?: string | null;
	/** User scroll input (wheel / navigation keys) during a jump: the
	 * caller cancels the jump loop on this signal. */
	onUserScroll?: () => void;
	/** Return-from-detail target Item id (router state): scrolls to its
	 * tile and focuses it once; absent Items (e.g. just trashed) focus
	 * the gallery container instead. */
	focusItemId?: string | null;
	/** Raw gallery search carried tile -> detail in router state (#37),
	 * so the detail Filter tab counts facets over the same filtered set
	 * and facet applies navigate back to the patched gallery. */
	gallerySearch?: RawLibrarySearch;
};

/**
 * Justified virtualized gallery: custom row-packing (lib/justified)
 * rendered through a 1-D row virtualizer — never masonry lanes.
 * Anchor-by-Item-id compensation keeps the viewport stable when the
 * container resizes or the density (target row height) changes.
 */
function JustifiedGallery({
	items,
	targetRowHeight,
	hasNextPage,
	isFetchingNextPage,
	onLoadMore,
	selectedIds,
	onToggleSelect,
	scrollToItemId,
	onUserScroll,
	focusItemId,
	gallerySearch,
}: GalleryProps) {
	const scrollRef = useRef<HTMLDivElement>(null);
	const [containerWidth, setContainerWidth] = useState(0);
	const [activeIndex, setActiveIndex] = useState(0);
	const [quickLookItem, setQuickLookItem] = useState<ItemResponse | null>(null);
	const onCloseQuickLook = useCallback(() => {
		setQuickLookItem(null);
	}, []);

	useEffect(() => {
		const element = scrollRef.current;
		if (!element) {
			return;
		}
		const observer = new ResizeObserver((entries) => {
			const width = entries[0]?.contentRect.width ?? 0;
			setContainerWidth(Math.max(0, width - H_PADDING));
		});
		observer.observe(element);
		return () => {
			observer.disconnect();
		};
	}, []);

	const rows = useMemo<PackedRow[]>(
		() =>
			containerWidth > 0
				? packRows(
						items.map((item) => ({
							id: item.id,
							aspectRatio: aspectRatioOf(item.width, item.height),
						})),
						{ containerWidth, targetRowHeight, gap: GAP }
					)
				: [],
		[containerWidth, items, targetRowHeight]
	);

	// Anchor compensation: capture the anchor Item from the previous
	// layout at the (unchanged) scroll position, then restore it in the
	// repacked rows. See lib/justified.ts for the strategy.
	const previousLayoutRef = useRef<{
		width: number;
		target: number;
		rows: PackedRow[];
	} | null>(null);
	useEffect(() => {
		const previous = previousLayoutRef.current;
		const scroller = scrollRef.current;
		if (
			previous &&
			scroller &&
			(previous.width !== containerWidth || previous.target !== targetRowHeight)
		) {
			const anchor = anchorAt(previous.rows, scroller.scrollTop);
			const restored = scrollTopForAnchor(rows, anchor);
			if (restored !== null) {
				scroller.scrollTop = restored;
			}
		}
		previousLayoutRef.current = {
			width: containerWidth,
			target: targetRowHeight,
			rows,
		};
	}, [containerWidth, rows, targetRowHeight]);

	const virtualizer = useVirtualizer({
		count: rows.length,
		getScrollElement: () => scrollRef.current,
		estimateSize: (index) => (rows[index]?.height ?? targetRowHeight) + GAP,
		overscan: 3,
		getItemKey: (index) => rows[index]?.tiles[0]?.id ?? index,
	});

	// Jump-to-date (#36): scroll to the target Item's row via the row
	// virtualizer once per distinct target, only after the target has
	// entered the loaded items (the caller's bounded loop fetches pages
	// until it has). Clearing the target re-arms the next jump.
	const scrolledToRef = useRef<string | null>(null);
	useEffect(() => {
		if (!scrollToItemId) {
			scrolledToRef.current = null;
			return;
		}
		if (scrolledToRef.current === scrollToItemId) {
			return;
		}
		const flatIndex = items.findIndex((item) => item.id === scrollToItemId);
		if (flatIndex < 0) {
			return;
		}
		const rowIndex = rows.findIndex(
			(row) =>
				flatIndex >= row.startIndex &&
				flatIndex < row.startIndex + row.tiles.length
		);
		if (rowIndex < 0) {
			return;
		}
		scrolledToRef.current = scrollToItemId;
		virtualizer.scrollToIndex(rowIndex, { align: 'start' });
	}, [items, rows, scrollToItemId, virtualizer]);

	// Return from detail (Back/Esc/post-trash): focus the originating
	// tile once per distinct target, mirroring focusTile's rAF retry.
	// Limitation: a target absent from the loaded pages (trashed Items
	// leave the list; deep-linked Items may sit beyond page one) gets
	// focus on the scroll container instead of its tile.
	const focusedRef = useRef<string | null>(null);
	useEffect(() => {
		if (!focusItemId || focusedRef.current === focusItemId) {
			return;
		}
		const flatIndex = items.findIndex((item) => item.id === focusItemId);
		if (flatIndex < 0) {
			if (items.length === 0) {
				return;
			}
			focusedRef.current = focusItemId;
			scrollRef.current?.focus();
			return;
		}
		const rowIndex = rows.findIndex(
			(row) =>
				flatIndex >= row.startIndex &&
				flatIndex < row.startIndex + row.tiles.length
		);
		if (rowIndex < 0) {
			return;
		}
		focusedRef.current = focusItemId;
		setActiveIndex(flatIndex);
		virtualizer.scrollToIndex(rowIndex, { align: 'auto' });
		const attempt = (remaining: number): void => {
			const element = scrollRef.current?.querySelector<HTMLElement>(
				`[data-item-id="${focusItemId}"]`
			);
			if (element) {
				element.focus();
				return;
			}
			if (remaining > 0) {
				requestAnimationFrame(() => {
					attempt(remaining - 1);
				});
			}
		};
		requestAnimationFrame(() => {
			attempt(4);
		});
	}, [focusItemId, items, rows, virtualizer]);

	const virtualItems = virtualizer.getVirtualItems();
	const lastVirtual = virtualItems.at(-1);

	useEffect(() => {
		if (
			lastVirtual &&
			lastVirtual.index >= rows.length - 3 &&
			hasNextPage &&
			!isFetchingNextPage
		) {
			onLoadMore?.();
		}
	}, [hasNextPage, isFetchingNextPage, lastVirtual, onLoadMore, rows.length]);

	// Roving focus: native listeners on the scroll element (focusin
	// tracks the active tile; arrows/Home/End/Page move by grid steps).
	useEffect(() => {
		const scroller = scrollRef.current;
		if (!scroller) {
			return;
		}

		/** Focus a tile by flat index, scrolling its row into view first. */
		function focusTile(index: number): void {
			const rowIndex = rows.findIndex(
				(row) =>
					index >= row.startIndex && index < row.startIndex + row.tiles.length
			);
			if (rowIndex >= 0) {
				virtualizer.scrollToIndex(rowIndex, { align: 'auto' });
			}
			const attempt = (remaining: number): void => {
				const element = scrollRef.current?.querySelector<HTMLElement>(
					`[data-item-index="${index}"]`
				);
				if (element) {
					element.focus();
					return;
				}
				if (remaining > 0) {
					requestAnimationFrame(() => {
						attempt(remaining - 1);
					});
				}
			};
			requestAnimationFrame(() => {
				attempt(4);
			});
		}

		function onFocusIn(event: FocusEvent): void {
			const tile = (event.target as HTMLElement).closest<HTMLElement>(
				'[data-item-index]'
			);
			if (tile) {
				setActiveIndex(Number(tile.dataset.itemIndex));
			}
		}

		function onKeyDown(event: KeyboardEvent): void {
			// Space = QuickLook for the focused tile (never on buttons/inputs).
			if (event.key === ' ') {
				const tile = (event.target as HTMLElement).closest<HTMLElement>(
					'[data-item-index]'
				);
				if (
					tile &&
					!(event.target as HTMLElement).closest(
						'button, input, select, textarea'
					)
				) {
					event.preventDefault();
					const quickLookItem = items[Number(tile.dataset.itemIndex)];
					if (quickLookItem) {
						setQuickLookItem(quickLookItem);
					}
				}
				return;
			}
			// x = toggle selection for the focused tile (never on
			// buttons/form fields, where keys type or activate).
			if (event.key.toLowerCase() === 'x') {
				if (event.metaKey || event.ctrlKey || event.altKey) {
					return;
				}
				const tile = (event.target as HTMLElement).closest<HTMLElement>(
					'[data-item-index]'
				);
				if (
					tile &&
					onToggleSelect &&
					!(event.target as HTMLElement).closest(
						'button, input, select, textarea, [contenteditable="true"]'
					)
				) {
					event.preventDefault();
					const toggleItem = items[Number(tile.dataset.itemIndex)];
					if (toggleItem) {
						onToggleSelect(toggleItem);
					}
				}
				return;
			}
			if (!FOCUS_KEYS.has(event.key)) {
				return;
			}
			// Navigation keys are user scroll input: cancel any jump (#36).
			onUserScroll?.();
			const tile = (event.target as HTMLElement).closest<HTMLElement>(
				'[data-item-index]'
			);
			if (!tile) {
				return;
			}
			event.preventDefault();
			const next = moveFocus(
				Number(tile.dataset.itemIndex),
				event.key as FocusKey,
				rows
			);
			setActiveIndex(next);
			focusTile(next);
		}

		scroller.addEventListener('focusin', onFocusIn);
		scroller.addEventListener('keydown', onKeyDown);
		return () => {
			scroller.removeEventListener('focusin', onFocusIn);
			scroller.removeEventListener('keydown', onKeyDown);
		};
	}, [items, onToggleSelect, onUserScroll, rows, virtualizer]);

	const tier = thumbTierForHeight(targetRowHeight);

	return (
		<>
			<div
				className='min-h-0 flex-1 overflow-y-auto px-4 pb-4 outline-none'
				onWheel={onUserScroll}
				ref={scrollRef}
				tabIndex={-1}
			>
				<div
					className='relative w-full'
					style={{
						height: rows.length > 0 ? virtualizer.getTotalSize() - GAP : 0,
					}}
				>
					{virtualItems.map((virtualRow) => {
						const row = rows[virtualRow.index];
						if (!row) {
							return null;
						}
						return (
							<div
								className='absolute top-0 left-0 flex gap-2'
								key={virtualRow.key}
								style={{
									height: row.height,
									transform: `translateY(${virtualRow.start}px)`,
								}}
							>
								{row.tiles.map((tile, tileIndex) => {
									const flatIndex = row.startIndex + tileIndex;
									const item = items[flatIndex];
									if (!item) {
										return null;
									}
									return (
										<GalleryTile
											active={flatIndex === activeIndex}
											gallerySearch={gallerySearch}
											height={tile.height}
											index={flatIndex}
											item={item}
											key={tile.id}
											onToggleSelect={onToggleSelect}
											scrub={tier}
											selected={selectedIds?.has(item.id) ?? false}
											width={tile.width}
										/>
									);
								})}
							</div>
						);
					})}
				</div>
			</div>
			{quickLookItem ? (
				<QuickLookOverlay item={quickLookItem} onClose={onCloseQuickLook} />
			) : null}
		</>
	);
}

/**
 * Hover-scrub gate (#39): fine pointer with hover, and motion allowed.
 * Evaluated on hover (JS-side; globals.css only kills CSS transitions).
 * Missing matchMedia (jsdom/SSR) reads as disabled.
 */
function hoverScrubEnabled(): boolean {
	if (typeof window.matchMedia !== 'function') {
		return false;
	}
	return (
		window.matchMedia('(hover: hover) and (pointer: fine)').matches &&
		!window.matchMedia('(prefers-reduced-motion: reduce)').matches
	);
}

type TileProps = {
	item: ItemResponse;
	index: number;
	width: number;
	height: number;
	scrub: DerivativeName;
	active: boolean;
	selected: boolean;
	gallerySearch?: RawLibrarySearch;
	onToggleSelect?: (item: ItemResponse) => void;
};

/** One gallery tile: aspect-ratio box, ThumbHash placeholder, derivative, select toggle. */
function GalleryTile({
	item,
	index,
	width,
	height,
	scrub,
	active,
	selected,
	gallerySearch,
	onToggleSelect,
}: TileProps) {
	const [loaded, setLoaded] = useState(false);
	const [failed, setFailed] = useState(false);
	const imgRef = useRef<HTMLImageElement>(null);
	const svg = isSvgItem(item);
	const derivative: DerivativeName = svg ? 'svg' : scrub;
	const thumbSrc = mediaUrl(item.id, derivative);
	// A fresh derivative (or a newly landed ThumbHash) re-arms the tile:
	// the preview job filling in later may make a 404ing thumb appear.
	// biome-ignore lint/correctness/useExhaustiveDependencies: deps are reset triggers, not reads
	useEffect(() => {
		setFailed(false);
		setLoaded(false);
	}, [item.thumbhash, thumbSrc]);
	// Cached-image race only; load/error events ride the React props below.
	useEffect(() => {
		const image = imgRef.current;
		if (image?.complete && image.naturalWidth > 0) {
			setLoaded(true);
		}
	}, []);

	const onThumbError = useCallback(() => {
		setFailed(true);
	}, []);
	const onThumbLoad = useCallback(() => {
		setLoaded(true);
	}, []);
	const placeholder = useMemo(
		() => thumbhashDataUrl(item.thumbhash),
		[item.thumbhash]
	);
	const video = isVideoItem(item);
	const onTileClick = useCallback(
		(event: React.MouseEvent<HTMLAnchorElement>) => {
			// Cmd/Ctrl+click toggles multi-select instead of navigating (#12).
			if ((event.metaKey || event.ctrlKey) && onToggleSelect) {
				event.preventDefault();
				onToggleSelect(item);
			}
		},
		[item, onToggleSelect]
	);
	const onSelectClick = useCallback(
		(event: React.MouseEvent<HTMLButtonElement>) => {
			event.preventDefault();
			event.stopPropagation();
			onToggleSelect?.(item);
		},
		[item, onToggleSelect]
	);

	// Hover video scrub (#39): sprite layer replaces the poster thumb
	// while hovering a video tile. Decorative (aria-hidden, no tab stop);
	// the keyboard equivalent is the detail slider. The sprite URL is
	// only rendered — and thus fetched — on the first enabled hover of
	// this tile instance; later hovers hit the HTTP cache.
	// Non-16:9 tiles stretch sprite cells to the tile box: accepted for
	// this preview-only context (mirrors the detail scrub strip math).
	const [scrubFraction, setScrubFraction] = useState<number | null>(null);
	const scrubFrameRef = useRef<number | null>(null);
	const scrubPendingRef = useRef<number | null>(null);

	/** Cancel any pending scrub frame (leave / recycle / unmount). */
	const cancelScrubFrame = useCallback(() => {
		if (scrubFrameRef.current !== null) {
			cancelAnimationFrame(scrubFrameRef.current);
			scrubFrameRef.current = null;
		}
		scrubPendingRef.current = null;
	}, []);

	// Virtualizer recycle: a tile instance receiving a new Item id resets
	// to the poster; unmount cancels pending frames so no setState lands
	// on a dead tile.
	// biome-ignore lint/correctness/useExhaustiveDependencies: item.id is a reset trigger, not a read
	useEffect(() => {
		cancelScrubFrame();
		setScrubFraction(null);
	}, [cancelScrubFrame, item.id]);
	useEffect(() => cancelScrubFrame, [cancelScrubFrame]);

	/** Scrub fraction (0–1) for a pointer position over the tile box. */
	const scrubFractionFor = useCallback(
		(event: React.MouseEvent<HTMLDivElement>) => {
			const rect = event.currentTarget.getBoundingClientRect();
			if (rect.width <= 0) {
				return 0;
			}
			return (event.clientX - rect.left) / rect.width;
		},
		[]
	);

	/** Start hover scrub on a video tile (gated; first hover fetches sprite). */
	const onScrubEnter = useCallback(
		(event: React.MouseEvent<HTMLDivElement>) => {
			if (!(video && hoverScrubEnabled())) {
				return;
			}
			cancelScrubFrame();
			setScrubFraction(scrubFractionFor(event));
		},
		[cancelScrubFrame, scrubFractionFor, video]
	);

	/** rAF-throttled scrub move: at most one setState per frame. */
	const onScrubMove = useCallback(
		(event: React.MouseEvent<HTMLDivElement>) => {
			if (!video || scrubFraction === null) {
				return;
			}
			scrubPendingRef.current = scrubFractionFor(event);
			if (scrubFrameRef.current === null) {
				scrubFrameRef.current = requestAnimationFrame(() => {
					scrubFrameRef.current = null;
					const pending = scrubPendingRef.current;
					scrubPendingRef.current = null;
					if (pending !== null) {
						setScrubFraction(pending);
					}
				});
			}
		},
		[scrubFraction, scrubFractionFor, video]
	);

	/** End hover scrub: back to the poster thumb. */
	const onScrubLeave = useCallback(() => {
		cancelScrubFrame();
		setScrubFraction(null);
	}, [cancelScrubFrame]);

	const scrubCell =
		scrubFraction === null ? null : spriteCellForFraction(scrubFraction);

	return (
		// biome-ignore lint/a11y/noNoninteractiveElementInteractions: decorative hover scrub tracking only, no interaction semantics
		// biome-ignore lint/a11y/noStaticElementInteractions: decorative hover scrub tracking only, no interaction semantics
		<div
			className='relative shrink-0'
			onMouseEnter={onScrubEnter}
			onMouseLeave={onScrubLeave}
			onMouseMove={onScrubMove}
			style={{ width, height }}
		>
			<Link
				aria-label={item.title || en.gallery.itemTitleFallback}
				className='rounded-tile block'
				data-item-id={item.id}
				data-item-index={index}
				onClick={onTileClick}
				params={{ itemId: item.id }}
				state={gallerySearch ? { gallerySearch } : undefined}
				style={{ width, height }}
				tabIndex={active ? 0 : -1}
				title={item.title}
				to='/items/$itemId'
			>
				<span
					className={cn(
						'rounded-tile bg-muted relative block overflow-hidden',
						selected && 'ring-primary ring-2 ring-inset'
					)}
					style={{ width, height }}
				>
					{placeholder && !svg ? (
						<img
							alt=''
							aria-hidden='true'
							className='absolute inset-0 h-full w-full object-cover'
							height={Math.round(height)}
							src={placeholder}
							width={Math.round(width)}
						/>
					) : null}
					{/* Pending preview (thumb 404s until the job runs): hide the
					    broken img and keep the ThumbHash/muted box beneath. */}
					{failed ? null : (
						<>
							{/* biome-ignore lint/a11y/noNoninteractiveElementInteractions: decorative thumb load/error tracking only */}
							<img
								alt=''
								className={cn(
									'absolute inset-0 h-full w-full transition-opacity',
									svg ? 'bg-stage object-contain' : 'object-cover',
									loaded ? 'opacity-100' : 'opacity-0'
								)}
								decoding='async'
								height={Math.round(height)}
								loading='lazy'
								onError={onThumbError}
								onLoad={onThumbLoad}
								ref={imgRef}
								src={thumbSrc}
								width={Math.round(width)}
							/>
						</>
					)}
					{scrubCell ? (
						<span
							aria-hidden='true'
							className='absolute inset-0 h-full w-full'
							data-video-scrub=''
							style={{
								backgroundImage: `url(${mediaUrl(item.id, 'sprite')})`,
								backgroundPosition: `${scrubCell.xPercent}% ${scrubCell.yPercent}%`,
								backgroundSize: '500% 200%',
							}}
						/>
					) : null}
					{video ? (
						<span className='rounded-chip bg-background/90 text-meta text-foreground absolute bottom-1 left-1 flex items-center gap-0.5 px-1.5 py-0.5'>
							<IconPlayerPlay aria-hidden='true' className='size-3' />
							{en.gallery.videoBadge}
						</span>
					) : null}
					{item.favorite ? (
						<span className='bg-background/90 text-primary absolute top-1 right-1 rounded-full p-0.5'>
							<IconStarFilled aria-hidden='true' className='size-3.5' />
							<span className='sr-only'>{en.gallery.favoriteBadge}</span>
						</span>
					) : null}
				</span>
			</Link>
			{onToggleSelect ? (
				<button
					aria-label={item.title || en.gallery.itemTitleFallback}
					aria-pressed={selected}
					className={cn(
						'bg-background/90 text-primary focus-visible:ring-ring absolute top-1 left-1 rounded-full p-0.5 focus-visible:ring-2',
						selected
							? 'opacity-100'
							: 'opacity-0 hover:opacity-100 focus-visible:opacity-100'
					)}
					onClick={onSelectClick}
					tabIndex={-1}
					type='button'
				>
					{selected ? (
						<IconSquareCheckFilled aria-hidden='true' className='size-4' />
					) : (
						<IconSquare aria-hidden='true' className='size-4' />
					)}
				</button>
			) : null}
		</div>
	);
}

export { JustifiedGallery };
