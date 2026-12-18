// @vitest-environment jsdom
import type { FacetsResponse } from '@nagame/api-client';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseTrashSearch } from '@/lib/trash-search';
import { TrashTopbar } from './trash-topbar';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type TopbarProps = Parameters<typeof TrashTopbar>[0];

type Harness = {
	container: HTMLElement;
	rerender: (props: Partial<TopbarProps>) => void;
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
	source_domains: [],
	total: 0,
} as unknown as FacetsResponse;

const DEFAULTS: TopbarProps = {
	collapsedSidebar: false,
	emptyDisabled: false,
	filters: {
		facets: EMPTY_FACETS,
		folders: [],
		onSelectExt: vi.fn(),
		onSelectFavorite: vi.fn(),
		onSelectFolder: vi.fn(),
		onSelectShape: vi.fn(),
		onSelectType: vi.fn(),
		onToggleTag: vi.fn(),
		search: parseTrashSearch({}),
	},
	inspectorCollapsed: false,
	inspectorMode: 'docked',
	inspectorOpen: true,
	onClearFilters: vi.fn(),
	onEmptyTrash: vi.fn(),
	onQChange: vi.fn(),
	onSortSelect: vi.fn(),
	onToggleInspector: vi.fn(),
	onToggleSidebar: vi.fn(),
	qInput: '',
	search: parseTrashSearch({}),
	searchInputRef: { current: null },
};

/** Mount the trash topbar with injectable handlers. */
function mount(overrides: Partial<TopbarProps> = {}): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	const render = (props: TopbarProps) =>
		act(() => {
			root.render(<TrashTopbar {...props} />);
		});
	let current: TopbarProps = { ...DEFAULTS, ...overrides };
	render(current);
	const mounted: Harness = {
		container,
		rerender: (next) => {
			current = { ...current, ...next };
			render(current);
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

/** Button/link with the given accessible name. */
function byName(container: HTMLElement, name: string): HTMLElement | null {
	return (
		[...container.querySelectorAll<HTMLElement>('button, a')].find(
			(candidate) =>
				candidate.getAttribute('aria-label') === name ||
				candidate.textContent?.trim() === name
		) ?? null
	);
}

/** A button by accessible-name prefix (labels may carry a count). */
function byNamePrefix(
	container: HTMLElement,
	prefix: string
): HTMLElement | null {
	return (
		[...container.querySelectorAll<HTMLButtonElement>('button')].find(
			(candidate) => candidate.getAttribute('aria-label')?.startsWith(prefix)
		) ?? null
	);
}

/** Click inside act(). */
function click(element: Element | null | undefined): void {
	act(() => {
		element?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	});
}

/** The open popover dialog, if any (portal renders into body). */
function popover(): HTMLElement | null {
	return document.querySelector<HTMLElement>('[role="dialog"]');
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.clearAllMocks();
});

describe('TrashTopbar (#63)', () => {
	it('titles the page Trash and offers no Import', () => {
		const { container } = mount();
		expect(container.querySelector('h1')?.textContent).toBe('Trash');
		expect(byName(container, 'Import')).toBeNull();
	});

	it('wires the shared Search items field and the / hint', () => {
		const onQChange = vi.fn();
		const { container } = mount({ onQChange, qInput: 'lake' });
		const input = container.querySelector<HTMLInputElement>('#trash-search');
		expect(input?.value).toBe('lake');
		const label = container.querySelector<HTMLLabelElement>(
			'label[for="trash-search"]'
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

	it('offers the trash field choice (Date trashed / Name) and applies the picked sort', () => {
		const onSortSelect = vi.fn();
		const { container } = mount({ onSortSelect });
		const trigger = byName(container, 'Sort, Newest trashed');
		expect(trigger).not.toBeNull();
		click(trigger);
		const radios = [
			...document.querySelectorAll<HTMLElement>('[role="radio"]'),
		];
		expect(radios.map((radio) => radio.textContent)).toEqual([
			'Date trashed',
			'Name',
		]);
		click(radios.at(1));
		expect(onSortSelect).toHaveBeenCalledWith('title_desc');
		expect(popover()).toBeNull();
	});

	it('maps the direction segment onto the trash date sorts', () => {
		const onSortSelect = vi.fn();
		const { container } = mount({
			onSortSelect,
			search: parseTrashSearch({ sort: 'deleted_desc' }),
		});
		click(byName(container, 'Sort, Newest trashed'));
		const ascending = [
			...document.querySelectorAll<HTMLButtonElement>(
				'fieldset[aria-label="Sort direction"] button'
			),
		].find((button) => button.textContent === 'Ascending');
		click(ascending);
		expect(onSortSelect).toHaveBeenCalledWith('deleted_asc');
		expect(popover()).toBeNull();
	});

	it('badges the active trash constraints and clears them', () => {
		const onClearFilters = vi.fn();
		const { container } = mount({
			onClearFilters,
			filters: {
				...DEFAULTS.filters,
				search: parseTrashSearch({ q: 'lake', type: 'image' }),
			},
			search: parseTrashSearch({ q: 'lake', type: 'image' }),
		});
		const trigger = byNamePrefix(container, 'Filter');
		expect(trigger?.getAttribute('aria-label')).toBe('Filter, 2 active');
		click(trigger);
		const clear = byName(popover() ?? document.body, 'Clear filters');
		click(clear);
		expect(onClearFilters).toHaveBeenCalledOnce();
		expect(popover()).toBeNull();
	});

	it('gates the single Empty trash trigger on the preview total', () => {
		const onEmptyTrash = vi.fn();
		const { container, rerender } = mount({
			emptyDisabled: true,
			onEmptyTrash,
		});
		const trigger = byName(container, 'Empty trash');
		expect((trigger as HTMLButtonElement | null)?.disabled).toBe(true);
		click(trigger);
		expect(onEmptyTrash).not.toHaveBeenCalled();

		rerender({ emptyDisabled: false });
		const enabled = byName(container, 'Empty trash');
		expect((enabled as HTMLButtonElement | null)?.disabled).toBe(false);
		click(enabled);
		expect(onEmptyTrash).toHaveBeenCalledOnce();
	});

	it('sizes Empty trash like the library Import action (36 px, no md overrides)', () => {
		const { container } = mount();
		const trigger = byName(container, 'Empty trash');
		expect(trigger?.getAttribute('class')).toContain('h-9');
		expect(trigger?.getAttribute('class')).not.toContain('md:h-');
	});

	it('toggles the sidebar and the inspector with honest labels', () => {
		const onToggleSidebar = vi.fn();
		const onToggleInspector = vi.fn();
		const { container, rerender } = mount({
			onToggleInspector,
			onToggleSidebar,
		});
		click(byName(container, 'Collapse sidebar'));
		expect(onToggleSidebar).toHaveBeenCalledOnce();
		click(byName(container, 'Hide inspector'));
		expect(onToggleInspector).toHaveBeenCalledOnce();

		rerender({ inspectorCollapsed: true });
		expect(byName(container, 'Show inspector')).not.toBeNull();

		rerender({ inspectorMode: 'sheet' });
		expect(byName(container, 'Open inspector')).not.toBeNull();
	});

	it('below 768 the toggle opens the navigation drawer (#65)', () => {
		const onToggleSidebar = vi.fn();
		const closed = mount({ onToggleSidebar, sidebarMode: 'drawer' });
		const open = byName(closed.container, 'Open navigation');
		expect(open?.getAttribute('aria-expanded')).toBe('false');
		click(open);
		expect(onToggleSidebar).toHaveBeenCalledOnce();
		closed.unmount();

		const opened = mount({
			onToggleSidebar,
			sidebarMode: 'drawer',
			sidebarOpen: true,
		});
		const close = byName(opened.container, 'Close navigation');
		expect(close?.getAttribute('aria-expanded')).toBe('true');
		expect(close?.getAttribute('aria-controls')).toBe('library-sidebar');
	});
});
