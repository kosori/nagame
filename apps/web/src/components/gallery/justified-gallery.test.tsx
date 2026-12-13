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
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { RawLibrarySearch } from '@/lib/search-params';
import { JustifiedGallery } from './justified-gallery';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

/** One Item fixture (mirrors the quicklook.test factory shape). */
function item(id: string): ItemResponse {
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
	} as ItemResponse;
}

// 6 squares at containerWidth 1000 / target 200 pack as rows a-e, f
// (same layout as lib/justified.test moveFocus cases).
const ITEMS = ['a', 'b', 'c', 'd', 'e', 'f'].map(item);

type Harness = {
	container: HTMLElement;
	tileLinks: () => HTMLElement[];
	selectButtons: () => HTMLElement[];
	activeIndex: () => number;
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

/** Focus an element inside act(), then flush rAF retries. */
async function focusElement(element: HTMLElement): Promise<void> {
	act(() => {
		element.focus();
	});
	await flushFrames();
}

let harness: Harness | null = null;

/** Mount JustifiedGallery on a minimal real router (index + item routes). */
async function mountGallery(options: {
	gallerySearch?: RawLibrarySearch;
	onToggleSelect?: (item: ItemResponse) => void;
	selectedIds?: ReadonlySet<string>;
}): Promise<Harness> {
	stubLayout();
	const rootRoute = createRootRoute();
	const indexRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: '/',
		component: () => (
			<JustifiedGallery
				gallerySearch={options.gallerySearch}
				items={ITEMS}
				onToggleSelect={options.onToggleSelect}
				selectedIds={options.selectedIds}
				targetRowHeight={200}
			/>
		),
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
