// @vitest-environment jsdom
import type { ItemResponse } from '@nagame/api-client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
	useLocation,
} from '@tanstack/react-router';
import { act, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { RawLibrarySearch } from '@/lib/search-params';
import { JustifiedGallery } from './justified-gallery';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

/** One Item fixture (mirrors the quicklook.test factory shape). */
function item(id: string, overrides: Partial<ItemResponse> = {}): ItemResponse {
	return {
		id,
		sha256: 'ab'.repeat(32),
		ext: 'jpg',
		mime: 'image/jpeg',
		size_bytes: 2048,
		title: id,
		submitted_filename: `${id}.jpg`,
		filename_mismatch: false,
		width: 400,
		height: 400,
		duration_ms: null,
		favorite: false,
		rating: null,
		source_url: null,
		notes: null,
		provenance: [],
		media: { kind: 'image', previewable: true },
		preview_status: 'ready',
		thumbhash: null,
		folder_ids: [],
		created_at: '2026-01-01T00:00:00Z',
		imported_at: '2026-01-02T00:00:00Z',
		taken_at: null,
		deleted_at: null,
		stack_id: null,
		tags: [],
		...overrides,
	} as ItemResponse;
}

/** Video Item fixture: poster thumb in gallery, sprite for hover scrub. */
function videoItem(id: string): ItemResponse {
	return item(id, {
		ext: 'mp4',
		mime: 'video/mp4',
		duration_ms: 5000,
		media: { kind: 'video', previewable: true },
	});
}

// 6 squares at containerWidth 1000 / target 200 pack as rows a-e, f
// (same layout as lib/justified.test moveFocus cases).
const ITEMS = ['a', 'b', 'c', 'd', 'e', 'f'].map((id) => item(id));

type Harness = {
	container: HTMLElement;
	tileLinks: () => HTMLElement[];
	selectButtons: () => HTMLElement[];
	activeIndex: () => number;
	scroller: () => HTMLElement;
	rerender: (overrides: Partial<GalleryOptions>) => Promise<void>;
	unmount: () => void;
};

/** jsdom has no layout: fake a 1032x800 scroller (width drives packing). */
function stubLayout(): void {
	class FakeResizeObserver {
		readonly callback: ResizeObserverCallback;
		readonly targets = new Set<Element>();
		constructor(callback: ResizeObserverCallback) {
			this.callback = callback;
		}
		observe(target: Element): void {
			this.targets.add(target);
			this.callback(
				[
					{
						target,
						contentRect: { width: 1032, height: 800 },
					} as ResizeObserverEntry,
				],
				this as unknown as ResizeObserver
			);
		}
		unobserve(target: Element): void {
			this.targets.delete(target);
		}
		disconnect(): void {
			this.targets.clear();
		}
	}
	vi.stubGlobal('ResizeObserver', FakeResizeObserver);
	Object.defineProperties(HTMLElement.prototype, {
		clientWidth: {
			configurable: true,
			get() {
				return 1032;
			},
		},
		clientHeight: {
			configurable: true,
			get() {
				return 800;
			},
		},
	});
	vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
}

/** Flush pending rAF focus retries inside act(). */
async function flushFrames(): Promise<void> {
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 50);
		});
	});
}

/** Dispatch a bubbling keydown on an element inside act(). */
function keydown(
	element: HTMLElement,
	key: string,
	init: KeyboardEventInit = {}
): void {
	act(() => {
		element.dispatchEvent(
			new KeyboardEvent('keydown', {
				key,
				bubbles: true,
				cancelable: true,
				...init,
			})
		);
	});
}

/** Stub matchMedia hover/reduced-motion gates for the hover-scrub tests. */
function stubMediaGates(options: {
	hoverFine: boolean;
	reducedMotion: boolean;
}): void {
	vi.stubGlobal(
		'matchMedia',
		vi.fn((query: string) => ({
			matches: query.includes('prefers-reduced-motion')
				? options.reducedMotion
				: options.hoverFine,
			media: query,
			onchange: null,
			addListener: () => undefined,
			removeListener: () => undefined,
			addEventListener: () => undefined,
			removeEventListener: () => undefined,
			dispatchEvent: () => false,
		}))
	);
}

/** jsdom rects are zero: fake a 200px-wide tile box at x=0 for scrub math. */
function stubTileRect(): void {
	vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
		x: 0,
		y: 0,
		left: 0,
		top: 0,
		right: 200,
		bottom: 200,
		width: 200,
		height: 200,
		toJSON: () => '',
	} as DOMRect);
}

/** Dispatch a bubbling mouse event at clientX inside act(). */
function mouseAt(
	element: HTMLElement,
	type: 'mouseover' | 'mousemove' | 'mouseout',
	clientX: number
): void {
	act(() => {
		element.dispatchEvent(
			new MouseEvent(type, {
				bubbles: true,
				cancelable: true,
				clientX,
			})
		);
	});
}

/** The hover-scrub sprite layer of a tile, when shown. */
function scrubLayer(container: HTMLElement): HTMLElement | null {
	return container.querySelector<HTMLElement>('[data-video-scrub]');
}

/** Poster thumb <img> inside a tile link. */
function posterImg(link: HTMLElement): HTMLImageElement | null {
	return link.querySelector('img:not([aria-hidden="true"])');
}

/** Focus an element inside act(), then flush rAF retries. */
async function focusElement(element: HTMLElement): Promise<void> {
	act(() => {
		element.focus();
	});
	await flushFrames();
}

let harness: Harness | null = null;

type GalleryOptions = {
	captions?: boolean;
	gallerySearch?: RawLibrarySearch;
	items?: ItemResponse[];
	onToggleSelect?: (item: ItemResponse) => void;
	onUserScroll?: () => void;
	resetKey?: number;
	selectedIds?: ReadonlySet<string>;
	targetRowHeight?: number;
	variant?: 'library' | 'trash';
};

/** Re-render hook for the gallery probe (caption toggle test). */
let setGalleryOptions: ((next: GalleryOptions) => void) | null = null;

/** Route component that owns the gallery props so a test can repack them. */
function GalleryProbe({ initial }: { initial: GalleryOptions }) {
	const [options, setOptions] = useState(initial);
	setGalleryOptions = setOptions;
	return (
		<JustifiedGallery
			captions={options.captions ?? true}
			gallerySearch={options.gallerySearch}
			items={options.items ?? ITEMS}
			onToggleSelect={options.onToggleSelect}
			onUserScroll={options.onUserScroll}
			resetKey={options.resetKey}
			selectedIds={options.selectedIds}
			targetRowHeight={options.targetRowHeight ?? 200}
			variant={options.variant}
		/>
	);
}

/** Mount JustifiedGallery on a minimal real router (index + item routes). */
async function mountGallery(options: GalleryOptions = {}): Promise<Harness> {
	stubLayout();
	const rootRoute = createRootRoute();
	const indexRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: '/',
		component: () => <GalleryProbe initial={options} />,
	});
	const itemRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: '/items/$itemId',
		component: () => {
			const location = useLocation();
			return <p>{JSON.stringify(location.state)}</p>;
		},
	});
	const router = createRouter({
		routeTree: rootRoute.addChildren([indexRoute, itemRoute]),
	});
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	await act(async () => {
		root.render(
			<QueryClientProvider client={new QueryClient()}>
				<RouterProvider router={router} />
			</QueryClientProvider>
		);
		await router.navigate({ to: '/' });
	});
	await flushFrames();
	const tileLinks = () =>
		[...container.querySelectorAll<HTMLElement>('[data-item-index]')].sort(
			(x, y) => Number(x.dataset.itemIndex) - Number(y.dataset.itemIndex)
		);
	const mounted: Harness = {
		container,
		tileLinks,
		selectButtons: () =>
			[...container.querySelectorAll<HTMLElement>('button')].filter(
				(button) => button.getAttribute('aria-pressed') !== null
			),
		activeIndex: () => tileLinks().findIndex((link) => link.tabIndex === 0),
		scroller: () =>
			container.querySelector<HTMLElement>('.overflow-y-auto') as HTMLElement,
		rerender: async (overrides) => {
			act(() => {
				setGalleryOptions?.({ ...options, ...overrides });
			});
			await flushFrames();
		},
		unmount: () => {
			act(() => {
				root.unmount();
			});
			container.remove();
		},
	};
	harness = mounted;
	return mounted;
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	Reflect.deleteProperty(HTMLElement.prototype, 'clientWidth');
	Reflect.deleteProperty(HTMLElement.prototype, 'clientHeight');
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

describe('JustifiedGallery tile thumb tier + placeholder (#47)', () => {
	it('serves the smallest thumb tier covering the rendered tile box', async () => {
		// Squares at containerWidth 1000 / target 200 pack 192x192 tiles:
		// thumb256 covers them (height-only selection served thumb512).
		const mounted = await mountGallery({});
		const [linkA] = mounted.tileLinks();
		expect(posterImg(linkA as HTMLElement)?.getAttribute('src')).toContain(
			'/media/items/a/thumb256'
		);
	});

	it('shows the ThumbHash average color, not a decoded placeholder image', async () => {
		const mounted = await mountGallery({
			items: [item('a', { thumbhash: '1fsDBwCIiIiHh4eHd4h4d4d4AIqHoHgI' })],
		});
		const [linkA] = mounted.tileLinks();
		expect(linkA).toBeDefined();
		const media = (linkA as HTMLElement).querySelector<HTMLElement>(
			'[data-tile-media]'
		);
		expect(media?.style.backgroundColor).toBe('rgb(254, 0, 1)');
		expect(
			(linkA as HTMLElement).querySelector('img[aria-hidden="true"]')
		).toBeNull();
	});
});

describe('JustifiedGallery captions (#58)', () => {
	it('renders the title and dimensions · type inside the tile link', async () => {
		const mounted = await mountGallery({
			items: [item('a', { title: 'Lake house', width: 1920, height: 1080 })],
		});
		const linkA = mounted.tileLinks()[0] as HTMLElement;
		const caption = linkA.querySelector('[data-tile-caption]');
		expect(caption).not.toBeNull();
		expect(caption?.textContent).toBe('Lake house1920 × 1080 · JPG');
	});

	it('omits the caption band when captions are off', async () => {
		const mounted = await mountGallery({ captions: false });
		const linkA = mounted.tileLinks()[0] as HTMLElement;
		expect(linkA.querySelector('[data-tile-caption]')).toBeNull();
		// Media band only: 5 squares in 1000px with 8px gaps pack at
		// (1000 - 32) / 5 = 193.6, with no extra 38px band.
		expect(linkA.style.height).toBe('193.6px');
	});

	it('adds exactly the 38px band to the tile box with captions on', async () => {
		const mounted = await mountGallery({ captions: true });
		const linkA = mounted.tileLinks()[0] as HTMLElement;
		// 193.6 media + 38 band = 231.6.
		expect(linkA.style.height).toBe('231.6px');
		expect(
			linkA.querySelector<HTMLElement>('[data-tile-caption]')?.style.height
		).toBe('38px');
	});

	it('keeps one tab stop per tile with captions on', async () => {
		const mounted = await mountGallery({
			captions: true,
			onToggleSelect: vi.fn(),
		});
		expect([
			...mounted.container.querySelectorAll('[tabindex="0"]'),
		]).toHaveLength(1);
		expect(
			[...mounted.container.querySelectorAll('button')].filter(
				(button) => button.getAttribute('aria-pressed') !== null
			)
		).toHaveLength(6);
	});

	it('names the select control after the tile title', async () => {
		const mounted = await mountGallery({
			items: [item('a', { title: 'Lake house' })],
			onToggleSelect: vi.fn(),
			selectedIds: new Set(['a']),
		});
		expect(mounted.selectButtons()[0]?.getAttribute('aria-label')).toBe(
			'Deselect Lake house'
		);
		const unselected = await mountGallery({
			items: [item('b', { title: 'Pier' })],
			onToggleSelect: vi.fn(),
		});
		expect(unselected.selectButtons()[0]?.getAttribute('aria-label')).toBe(
			'Select Pier'
		);
	});

	it('restores the anchored Item at the top when captions turn off', async () => {
		const mounted = await mountGallery({ captions: true });
		const scroller = mounted.scroller();
		// Row 0 is a 192px band + 38px caption (230); row 1 starts at 240.
		act(() => {
			scroller.scrollTop = 250;
			scroller.dispatchEvent(new Event('scroll'));
		});
		await mounted.rerender({ captions: false });
		// f's row now starts at 202 and the 10px in-row offset survives.
		expect(scroller.scrollTop).toBe(212);
	});
});

describe('JustifiedGallery thumb tier fallback (#47)', () => {
	it('walks up the tier ladder on thumb errors, then hides the thumb', async () => {
		// 6 squares at target 96 in a 1000px container: one partial row of
		// 96x96 tiles -> thumb128 base tier.
		const mounted = await mountGallery({ targetRowHeight: 96 });
		const [linkA] = mounted.tileLinks();
		expect(posterImg(linkA as HTMLElement)?.getAttribute('src')).toContain(
			'/media/items/a/thumb128'
		);

		const errorThumb = async (expected: string): Promise<void> => {
			const img = posterImg(linkA as HTMLElement);
			expect(img).not.toBeNull();
			act(() => {
				img?.dispatchEvent(new Event('error'));
			});
			await flushFrames();
			expect(posterImg(linkA as HTMLElement)?.getAttribute('src')).toContain(
				expected
			);
		};
		await errorThumb('/thumb256');
		await errorThumb('/thumb512');
		await errorThumb('/thumb1024');
		const img = posterImg(linkA as HTMLElement);
		act(() => {
			img?.dispatchEvent(new Event('error'));
		});
		await flushFrames();
		expect(posterImg(linkA as HTMLElement)).toBeNull();
	});
});

describe('JustifiedGallery tile tab-stops (#35)', () => {
	it('keeps exactly one tab stop: the active tile link; select buttons never tabbable', async () => {
		const mounted = await mountGallery({
			onToggleSelect: vi.fn(),
			selectedIds: new Set(['b', 'f']),
		});
		const links = mounted.tileLinks();
		expect(links).toHaveLength(6);
		// Initial active tile (index 0) is the sole tab stop, even with
		// selected tiles elsewhere; selected tiles are not tab stops.
		expect(links.map((link) => link.tabIndex)).toEqual([0, -1, -1, -1, -1, -1]);
		expect(mounted.selectButtons().map((button) => button.tabIndex)).toEqual([
			-1, -1, -1, -1, -1, -1,
		]);
		expect([
			...mounted.container.querySelectorAll('[tabindex="0"]'),
		]).toHaveLength(1);
		// Enter path unchanged: links still point at the detail route.
		expect(links[0]?.getAttribute('href')).toBe('/items/a');
	});

	it('x toggles selection of the focused tile', async () => {
		const onToggleSelect = vi.fn();
		const mounted = await mountGallery({ onToggleSelect });
		const [, linkB] = mounted.tileLinks();
		expect(linkB).toBeDefined();
		await focusElement(linkB as HTMLElement);
		keydown(linkB as HTMLElement, 'x');
		expect(onToggleSelect).toHaveBeenCalledTimes(1);
		expect(onToggleSelect.mock.calls[0]?.[0].id).toBe('b');
	});

	it('x is ignored in form fields, on the select button, and with modifiers', async () => {
		const onToggleSelect = vi.fn();
		const mounted = await mountGallery({ onToggleSelect });
		const linkA = mounted.tileLinks()[0] as HTMLElement;
		const input = document.createElement('input');
		linkA.appendChild(input);
		await focusElement(input);
		keydown(input, 'x');
		expect(onToggleSelect).not.toHaveBeenCalled();
		await focusElement(linkA);
		keydown(linkA, 'x', { ctrlKey: true });
		expect(onToggleSelect).not.toHaveBeenCalled();
		const button = mounted.selectButtons()[0] as HTMLElement;
		await focusElement(button);
		keydown(button, 'x');
		expect(onToggleSelect).not.toHaveBeenCalled();
	});

	it('arrows/Home/End still move the roving active tile', async () => {
		const mounted = await mountGallery({ onToggleSelect: vi.fn() });
		const linkC = mounted.tileLinks()[2] as HTMLElement;
		await focusElement(linkC);
		expect(mounted.activeIndex()).toBe(2);
		keydown(linkC, 'ArrowRight');
		await flushFrames();
		expect(mounted.activeIndex()).toBe(3);
		expect(document.activeElement?.getAttribute('data-item-index')).toBe('3');
		keydown(document.activeElement as HTMLElement, 'Home');
		await flushFrames();
		expect(mounted.activeIndex()).toBe(0);
		keydown(document.activeElement as HTMLElement, 'End');
		await flushFrames();
		expect(mounted.activeIndex()).toBe(4);
		keydown(document.activeElement as HTMLElement, 'ArrowDown');
		await flushFrames();
		// Row 1 holds only f (index 5); column clamps to the shorter row.
		expect(mounted.activeIndex()).toBe(5);
	});

	it('tile click carries the raw gallery search in router state (#37)', async () => {
		const gallerySearch: RawLibrarySearch = {
			q: 'lake',
			tags: 'cabin',
			smartFolder: 'sf-1',
		};
		const mounted = await mountGallery({ gallerySearch });
		const linkA = mounted.tileLinks()[0] as HTMLElement;
		act(() => {
			linkA.click();
		});
		await flushFrames();
		const state = JSON.parse(mounted.container.textContent ?? '{}') as {
			gallerySearch?: RawLibrarySearch;
		};
		expect(state.gallerySearch).toEqual(gallerySearch);
	});

	it('touchmove and pointerdown on the scroller cancel a jump', async () => {
		const onUserScroll = vi.fn();
		const mounted = await mountGallery({ onUserScroll });
		const scroller =
			mounted.container.querySelector<HTMLElement>('.overflow-y-auto');
		expect(scroller).not.toBeNull();
		act(() => {
			scroller?.dispatchEvent(new Event('touchmove', { bubbles: true }));
		});
		expect(onUserScroll).toHaveBeenCalledTimes(1);
		act(() => {
			scroller?.dispatchEvent(new Event('pointerdown', { bubbles: true }));
		});
		expect(onUserScroll).toHaveBeenCalledTimes(2);
	});

	it('Space is ignored with modifiers and in contenteditable (x parity)', async () => {
		const mounted = await mountGallery({ onToggleSelect: vi.fn() });
		const linkB = mounted.tileLinks()[1] as HTMLElement;
		await focusElement(linkB);
		keydown(linkB, ' ', { ctrlKey: true });
		await flushFrames();
		expect(mounted.container.querySelector('[role="dialog"]')).toBeNull();
		linkB.setAttribute('contenteditable', 'true');
		keydown(linkB, ' ');
		await flushFrames();
		expect(mounted.container.querySelector('[role="dialog"]')).toBeNull();
	});

	it('Space still opens QuickLook for the focused tile', async () => {
		const onToggleSelect = vi.fn();
		const mounted = await mountGallery({ onToggleSelect });
		const linkB = mounted.tileLinks()[1] as HTMLElement;
		await focusElement(linkB);
		keydown(linkB, ' ');
		await flushFrames();
		const dialog = mounted.container.querySelector('[role="dialog"]');
		expect(dialog?.getAttribute('aria-label')).toContain('QuickLook preview');
		expect(onToggleSelect).not.toHaveBeenCalled();
	});
});

describe('JustifiedGallery hover video scrub (#39)', () => {
	const VIDEO_ITEMS = [videoItem('v1'), item('p1')];

	/** Mount the video gallery with gates + tile rect stubbed. */
	function mountVideoGallery(gates: {
		hoverFine: boolean;
		reducedMotion: boolean;
	}): Promise<Harness> {
		stubMediaGates(gates);
		stubTileRect();
		return mountGallery({ items: VIDEO_ITEMS });
	}

	it('enter/move sweeps sprite cells; leave restores the poster thumb', async () => {
		const mounted = await mountVideoGallery({
			hoverFine: true,
			reducedMotion: false,
		});
		const link = mounted.tileLinks()[0] as HTMLElement;
		// Lazy: no sprite layer (hence no sprite fetch) before first hover.
		expect(scrubLayer(mounted.container)).toBeNull();
		expect(posterImg(link)?.getAttribute('src')).toContain('/media/items/v1/');

		mouseAt(link, 'mouseover', 10);
		await flushFrames();
		const positions: string[] = [];
		for (const clientX of [10, 50, 90, 130, 170, 195]) {
			mouseAt(link, 'mousemove', clientX);
			// biome-ignore lint/performance/noAwaitInLoops: each step must flush its rAF before reading the cell
			await flushFrames();
			const layer = scrubLayer(mounted.container);
			expect(layer?.style.backgroundImage).toContain('/media/items/v1/sprite');
			expect(layer?.style.backgroundSize).toBe('500% 200%');
			expect(layer?.getAttribute('aria-hidden')).toBe('true');
			positions.push(layer?.style.backgroundPosition ?? '');
		}
		// Sweep across the tile visits >=5 distinct sprite cells.
		expect(new Set(positions).size).toBeGreaterThanOrEqual(5);
		// Decorative layer adds no tab stop (F4 invariant intact).
		expect([
			...mounted.container.querySelectorAll('[tabindex="0"]'),
		]).toHaveLength(1);

		mouseAt(link, 'mouseout', 195);
		await flushFrames();
		expect(scrubLayer(mounted.container)).toBeNull();
		expect(posterImg(link)).not.toBeNull();
	});

	it('non-video tiles never show a scrub layer', async () => {
		const mounted = await mountVideoGallery({
			hoverFine: true,
			reducedMotion: false,
		});
		const link = mounted.tileLinks()[1] as HTMLElement;
		mouseAt(link, 'mouseover', 100);
		mouseAt(link, 'mousemove', 180);
		await flushFrames();
		expect(scrubLayer(mounted.container)).toBeNull();
	});

	it('reduced-motion stub disables scrub: sprite never rendered', async () => {
		const mounted = await mountVideoGallery({
			hoverFine: true,
			reducedMotion: true,
		});
		const link = mounted.tileLinks()[0] as HTMLElement;
		mouseAt(link, 'mouseover', 10);
		mouseAt(link, 'mousemove', 190);
		await flushFrames();
		expect(scrubLayer(mounted.container)).toBeNull();
		expect(posterImg(link)).not.toBeNull();
	});

	it('touch/no-hover stub disables scrub: sprite never rendered', async () => {
		const mounted = await mountVideoGallery({
			hoverFine: false,
			reducedMotion: false,
		});
		const link = mounted.tileLinks()[0] as HTMLElement;
		mouseAt(link, 'mouseover', 10);
		mouseAt(link, 'mousemove', 190);
		await flushFrames();
		expect(scrubLayer(mounted.container)).toBeNull();
		expect(posterImg(link)).not.toBeNull();
	});

	it('unmount mid-hover resets without errors', async () => {
		const mounted = await mountVideoGallery({
			hoverFine: true,
			reducedMotion: false,
		});
		const link = mounted.tileLinks()[0] as HTMLElement;
		mouseAt(link, 'mouseover', 100);
		await flushFrames();
		expect(scrubLayer(mounted.container)).not.toBeNull();
		expect(() => mounted.unmount()).not.toThrow();
		expect(scrubLayer(mounted.container)).toBeNull();
		harness = null;
	});
});

describe('JustifiedGallery trash variant (#62)', () => {
	it('renders selecting buttons, never links or images', async () => {
		const onToggleSelect = vi.fn();
		const mounted = await mountGallery({
			variant: 'trash',
			onToggleSelect,
		});
		expect(mounted.container.querySelector('a')).toBeNull();
		expect(mounted.container.querySelector('img')).toBeNull();
		const tiles = mounted.tileLinks();
		expect(tiles).toHaveLength(ITEMS.length);
		expect(tiles[0]?.tagName).toBe('BUTTON');
		expect(tiles[0]?.getAttribute('aria-label')).toBe('a');
		act(() => {
			tiles[0]?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		});
		expect(onToggleSelect).toHaveBeenCalledOnce();
		expect(onToggleSelect).toHaveBeenCalledWith(
			expect.objectContaining({ id: 'a' })
		);
	});

	it('does not open QuickLook on Space', async () => {
		const mounted = await mountGallery({ variant: 'trash' });
		const tile = mounted.tileLinks()[0] as HTMLElement;
		await focusElement(tile);
		keydown(tile, ' ');
		await flushFrames();
		expect(mounted.container.querySelector('[role="dialog"]')).toBeNull();
		expect(mounted.container.textContent).not.toContain('QuickLook preview');
	});

	it('resets scroll and active index when the reset key changes', async () => {
		const mounted = await mountGallery({ captions: true, resetKey: 0 });
		const scroller = mounted.scroller();
		scroller.scrollTop = 500;
		expect(mounted.activeIndex()).toBe(0);
		act(() => {
			const tile = mounted.tileLinks()[3] as HTMLElement;
			tile.focus();
		});
		await flushFrames();
		expect(mounted.activeIndex()).toBe(3);
		scroller.scrollTop = 500;
		await mounted.rerender({ resetKey: 1 });
		expect(scroller.scrollTop).toBe(0);
		expect(mounted.activeIndex()).toBe(0);
	});
});
