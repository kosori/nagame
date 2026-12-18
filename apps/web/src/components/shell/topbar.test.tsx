// @vitest-environment jsdom
import type { FacetsResponse } from '@nagame/api-client';
import {
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from '@tanstack/react-router';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseLibrarySearch } from '@/lib/search-params';
import { LibraryTopbar } from './topbar';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type TopbarProps = Parameters<typeof LibraryTopbar>[0];

type Harness = {
	container: HTMLElement;
	unmount: () => void;
};

let harness: Harness | null = null;

const EMPTY_FACETS = {
	tags: [],
	types: [],
	extensions: [],
	shapes: [],
	favorite: [],
	folders: [],
} as unknown as FacetsResponse;

function baseProps(overrides: Partial<TopbarProps> = {}): TopbarProps {
	return {
		captions: true,
		collapsedSidebar: false,
		inspectorCollapsed: false,
		inspectorMode: 'docked',
		inspectorOpen: false,
		onClearFilters: () => undefined,
		onImport: () => undefined,
		onQChange: () => undefined,
		onSortSelect: () => undefined,
		onToggleCaptions: () => undefined,
		onToggleInspector: () => undefined,
		onToggleSidebar: () => undefined,
		filters: {
			facets: EMPTY_FACETS,
			folders: [],
			onSelectExt: () => undefined,
			onSelectFavorite: () => undefined,
			onSelectFolder: () => undefined,
			onSelectShape: () => undefined,
			onSelectType: () => undefined,
			onToggleTag: () => undefined,
			search: parseLibrarySearch({}),
		},
		qInput: '',
		search: parseLibrarySearch({}),
		searchInputRef: { current: null },
		sidebarMode: 'panel',
		sidebarOpen: false,
		viewLabel: 'All items',
		...overrides,
	};
}

/** Mount the topbar on a minimal real router so the Import Link resolves. */
async function mountTopbar(
	overrides: Partial<TopbarProps> = {}
): Promise<Harness> {
	const props = baseProps(overrides);
	const rootRoute = createRootRoute();
	const indexRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: '/',
		component: () => <LibraryTopbar {...props} />,
	});
	const router = createRouter({
		routeTree: rootRoute.addChildren([
			indexRoute,
			createRoute({
				getParentRoute: () => rootRoute,
				path: '/import',
				component: () => <p>import</p>,
			}),
		]),
	});
	vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	await act(async () => {
		root.render(<RouterProvider router={router} />);
		await router.navigate({ to: '/' });
	});
	const mounted: Harness = {
		container,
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

/** Click an element inside act(). */
function click(element: Element | null | undefined): void {
	act(() => {
		element?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	});
}

/** The open popover dialog, if any (portal renders into body). */
function popover(): HTMLElement | null {
	return document.querySelector<HTMLElement>('[role="dialog"]');
}

/** A button/link by its exact text or accessible name. */
function byName(container: HTMLElement, name: string): HTMLElement | null {
	return (
		[...container.querySelectorAll<HTMLElement>('a, button')].find(
			(candidate) =>
				candidate.textContent?.trim() === name ||
				candidate.getAttribute('aria-label') === name
		) ?? null
	);
}

/** A button by accessible-name prefix (labels may carry a count). */
function byNamePrefix(
	container: HTMLElement,
	prefix: string
): HTMLElement | null {
	return (
		[...container.querySelectorAll<HTMLElement>('button')].find((candidate) =>
			candidate.getAttribute('aria-label')?.startsWith(prefix)
		) ?? null
	);
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.restoreAllMocks();
});

describe('LibraryTopbar search (#56)', () => {
	it('keeps the Search items contract and the / hint', async () => {
		const onQChange = vi.fn();
		const { container } = await mountTopbar({ onQChange, qInput: 'beach' });
		const input = container.querySelector<HTMLInputElement>('#library-search');
		expect(input?.value).toBe('beach');
		const label = container.querySelector<HTMLLabelElement>(
			'label[for="library-search"]'
		);
		expect(label?.textContent).toBe('Search items');
		expect(container.textContent).toContain('Press / to search');
		act(() => {
			if (input) {
				const setValue = Object.getOwnPropertyDescriptor(
					HTMLInputElement.prototype,
					'value'
				)?.set;
				setValue?.call(input, 'sea');
				input.dispatchEvent(new Event('input', { bubbles: true }));
			}
		});
		expect(onQChange).toHaveBeenCalledTimes(1);
	});

	it('renders the current view label', async () => {
		const { container } = await mountTopbar({ viewLabel: 'Trips/2026' });
		expect(container.textContent).toContain('Trips/2026');
	});
});

describe('LibraryTopbar sort popover (#56)', () => {
	it('renders the SORT BY field radios and direction segments', async () => {
		const { container } = await mountTopbar();
		click(byName(container, 'Sort, Newest first'));
		expect(popover()?.textContent).toContain('Sort by');
		const radios = [
			...document.querySelectorAll<HTMLElement>('[role="radio"]'),
		];
		expect(radios.map((radio) => radio.textContent)).toEqual([
			'Date added',
			'Name',
		]);
		expect(radios[0]?.getAttribute('aria-checked')).toBe('true');
		const direction = document.querySelector<HTMLElement>(
			'fieldset[aria-label="Sort direction"]'
		);
		expect(direction).not.toBeNull();
		const segments = [
			...(direction?.querySelectorAll<HTMLButtonElement>('button') ?? []),
		];
		expect(segments.map((segment) => segment.textContent)).toEqual([
			'Descending',
			'Ascending',
		]);
		expect(segments[0]?.getAttribute('aria-pressed')).toBe('true');
		expect(segments[1]?.getAttribute('aria-pressed')).toBe('false');
	});

	it('maps every field + direction choice onto the four sorts', async () => {
		/** Mount at one sort, pick one control inside the popover, report the applied sort. */
		const applied = async (
			startSort: 'created_desc' | 'created_asc' | 'title_asc' | 'title_desc',
			triggerLabel: string,
			pick: 'radio' | 'segment',
			label: string
		): Promise<string | undefined> => {
			const onSortSelect = vi.fn();
			const { container, unmount } = await mountTopbar({
				onSortSelect,
				search: parseLibrarySearch({ sort: startSort }),
			});
			click(byName(container, triggerLabel));
			const selector = pick === 'radio' ? '[role="radio"]' : 'button';
			const candidate = [
				...document.querySelectorAll<HTMLElement>(selector),
			].find((element) => element.textContent === label);
			click(candidate);
			expect(popover()).toBeNull();
			const appliedSort = onSortSelect.mock.calls[0]?.[0] as string | undefined;
			unmount();
			return appliedSort;
		};
		expect(
			await applied('created_desc', 'Sort, Newest first', 'radio', 'Name')
		).toBe('title_desc');
		expect(
			await applied(
				'created_desc',
				'Sort, Newest first',
				'segment',
				'Ascending'
			)
		).toBe('created_asc');
		expect(
			await applied('title_desc', 'Sort, Title Z–A', 'segment', 'Ascending')
		).toBe('title_asc');
		expect(
			await applied('title_desc', 'Sort, Title Z–A', 'radio', 'Date added')
		).toBe('created_desc');
	});

	it('keeps the trigger label format Sort, <human label>', async () => {
		const { container } = await mountTopbar({
			search: parseLibrarySearch({ sort: 'title_desc' }),
		});
		expect(byName(container, 'Sort, Title Z–A')).not.toBeNull();
	});
});

describe('LibraryTopbar captions toggle (#58)', () => {
	it('toggles captions from the Sort popover without applying a sort', async () => {
		const onSortSelect = vi.fn();
		const onToggleCaptions = vi.fn();
		const { container } = await mountTopbar({ onSortSelect, onToggleCaptions });
		click(byName(container, 'Sort, Newest first'));
		const checkbox = document.querySelector<HTMLElement>('[role="checkbox"]');
		expect(checkbox).not.toBeNull();
		expect(checkbox?.getAttribute('aria-checked')).toBe('true');
		expect(checkbox?.getAttribute('aria-label')).toBe('Show names & info');
		click(checkbox);
		expect(onToggleCaptions).toHaveBeenCalledWith(false);
		expect(onSortSelect).not.toHaveBeenCalled();
		expect(popover()).not.toBeNull();
	});

	it('keeps the checkbox a sibling of the radio list, never inside it', async () => {
		const { container } = await mountTopbar();
		click(byName(container, 'Sort, Newest first'));
		const checkbox = document.querySelector<HTMLElement>('[role="checkbox"]');
		expect(checkbox?.closest('[role="radiogroup"]')).toBeNull();
		expect(document.querySelector('[role="radiogroup"]')).not.toBeNull();
		expect(checkbox?.closest('[role="dialog"]')).not.toBeNull();
	});
});

describe('LibraryTopbar filter popover (#56)', () => {
	it('badges the active constraints and clears them from the footer', async () => {
		const onClearFilters = vi.fn();
		const { container } = await mountTopbar({
			onClearFilters,
			search: parseLibrarySearch({ q: 'beach', type: 'image' }),
		});
		const trigger = byNamePrefix(container, 'Filter');
		expect(trigger?.getAttribute('aria-label')).toBe('Filter, 2 active');
		expect(trigger?.textContent).toContain('2');
		click(trigger);
		expect(popover()).not.toBeNull();
		const clear = byName(popover() ?? document.body, 'Clear filters');
		click(clear);
		expect(onClearFilters).toHaveBeenCalledTimes(1);
		expect(popover()).toBeNull();
	});

	it('shows no badge for the bare library', async () => {
		const { container } = await mountTopbar();
		const trigger = byNamePrefix(container, 'Filter');
		expect(trigger?.getAttribute('aria-label')).toBe('Filter');
		expect(trigger?.textContent).toBe('Filter');
	});
});

describe('LibraryTopbar toggles and Import (#56)', () => {
	it('states the sidebar toggle action', async () => {
		const onToggleSidebar = vi.fn();
		const { container } = await mountTopbar({ onToggleSidebar });
		const toggle = byName(container, 'Collapse sidebar');
		expect(toggle?.getAttribute('aria-expanded')).toBe('true');
		expect(toggle?.getAttribute('aria-controls')).toBe('library-sidebar');
		click(toggle);
		expect(onToggleSidebar).toHaveBeenCalledTimes(1);
	});

	it('below 768 the toggle opens the navigation drawer (#65)', async () => {
		const onToggleSidebar = vi.fn();
		const closed = await mountTopbar({
			onToggleSidebar,
			sidebarMode: 'drawer',
		});
		const open = byName(closed.container, 'Open navigation');
		expect(open?.getAttribute('aria-expanded')).toBe('false');
		click(open);
		expect(onToggleSidebar).toHaveBeenCalledTimes(1);

		const opened = await mountTopbar({
			onToggleSidebar,
			sidebarMode: 'drawer',
			sidebarOpen: true,
		});
		const close = byName(opened.container, 'Close navigation');
		expect(close?.getAttribute('aria-expanded')).toBe('true');
		expect(close?.getAttribute('aria-controls')).toBe('library-sidebar');
	});

	it('docked inspector toggle hides and shows the 296px pane', async () => {
		const onToggleInspector = vi.fn();
		const { container } = await mountTopbar({ onToggleInspector });
		const hide = byName(container, 'Hide inspector');
		expect(hide?.getAttribute('aria-pressed')).toBe('true');
		click(hide);
		expect(onToggleInspector).toHaveBeenCalledTimes(1);
		const collapsed = await mountTopbar({
			inspectorCollapsed: true,
			onToggleInspector: () => undefined,
		});
		expect(byName(collapsed.container, 'Show inspector')).not.toBeNull();
	});

	it('below 1280 the toggle opens the sheet instead of collapsing', async () => {
		const { container } = await mountTopbar({ inspectorMode: 'sheet' });
		const open = byName(container, 'Open inspector');
		expect(open?.getAttribute('aria-pressed')).toBe('false');
	});

	it('opens the import dialog from the topbar', async () => {
		const onImport = vi.fn();
		const { container } = await mountTopbar({ onImport });
		const trigger = byName(container, 'Import');
		expect(trigger?.tagName).toBe('BUTTON');
		expect(trigger?.getAttribute('aria-haspopup')).toBe('dialog');
		click(trigger);
		expect(onImport).toHaveBeenCalledTimes(1);
	});
});

describe('LibraryTopbar control scale (#69)', () => {
	it('keeps search, Sort, Filter and Import 36 px at desktop with no md overrides', async () => {
		const { container } = await mountTopbar();
		const search = container.querySelector<HTMLInputElement>('#library-search');
		expect(search?.getAttribute('class')).toContain('h-9');
		expect(search?.getAttribute('class')).toContain('pr-8');
		expect(search?.getAttribute('class')).not.toContain('md:h-');
		for (const control of [
			byName(container, 'Sort, Newest first'),
			byNamePrefix(container, 'Filter'),
			byName(container, 'Import'),
		]) {
			expect(control).not.toBeNull();
			expect(control?.getAttribute('class')).toContain('h-9');
			expect(control?.getAttribute('class')).not.toContain('md:h-');
		}
	});

	it('keeps the sidebar and inspector toggles 36 px square with no size overrides', async () => {
		const { container } = await mountTopbar();
		for (const name of ['Collapse sidebar', 'Hide inspector']) {
			const toggle = byName(container, name);
			expect(toggle, name).not.toBeNull();
			expect(toggle?.getAttribute('class'), name).toContain('size-9');
			expect(toggle?.getAttribute('class'), name).not.toContain('md:size-');
		}
	});

	it('uses the default button size for the filter Clear action', async () => {
		const { container } = await mountTopbar({
			search: parseLibrarySearch({ type: 'image' }),
		});
		click(byNamePrefix(container, 'Filter'));
		const clear = byName(popover() ?? document.body, 'Clear filters');
		expect(clear?.getAttribute('class')).toContain('h-8');
		expect(clear?.getAttribute('class')).not.toContain('h-7');
	});
});
