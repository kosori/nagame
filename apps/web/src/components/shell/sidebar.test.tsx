// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from '@tanstack/react-router';
import { act, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { focusableWithin } from '@/lib/focus-trap';
import { parseLibrarySearch, toSearchParams } from '@/lib/search-params';
import type { SidebarCounts } from '@/lib/shell';
import { LibrarySidebar } from './sidebar';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type SidebarProps = Parameters<typeof LibrarySidebar>[0];

type Harness = {
	container: HTMLElement;
	rerender: (props: Partial<SidebarProps>) => void;
	unmount: () => void;
};

let harness: Harness | null = null;

let initialProps: Partial<SidebarProps> = {};
let updateProps: (next: Partial<SidebarProps>) => void = () => undefined;

/** Route component (module scope: the router remounts it on navigation). */
function SidebarHost() {
	const [props, update] = useState<SidebarProps>({
		...DEFAULTS,
		...initialProps,
	});
	useEffect(() => {
		updateProps = (next) => {
			update((current) => ({ ...current, ...next }));
		};
	}, []);
	return <LibrarySidebar {...props} />;
}

const DEFAULTS: SidebarProps = {
	collapsed: false,
	density: 180,
	onDensityChange: () => undefined,
	onLogout: () => undefined,
	search: parseLibrarySearch({}),
	username: 'alexis',
};

/** KeyboardEvent factory for the drawer's Escape/Tab handlers. */
function press(key: string, shiftKey = false): KeyboardEvent {
	const event = new KeyboardEvent('keydown', {
		key,
		shiftKey,
		cancelable: true,
	});
	act(() => {
		window.dispatchEvent(event);
	});
	return event;
}

/** Mount the sidebar on a minimal real router so Links resolve. */
async function mountSidebar(
	overrides: Partial<SidebarProps> = {},
	route: '/' | '/trash' = '/'
): Promise<Harness> {
	initialProps = overrides;
	const rootRoute = createRootRoute();
	const indexRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: '/',
		validateSearch: (raw: Record<string, unknown>) => raw,
		component: SidebarHost,
	});
	const emptyRoute = (path: string) =>
		createRoute({
			getParentRoute: () => rootRoute,
			path,
			component: () => <p>{path}</p>,
		});
	const trashRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: '/trash',
		component: SidebarHost,
	});
	const router = createRouter({
		routeTree: rootRoute.addChildren([
			indexRoute,
			trashRoute,
			emptyRoute('/jobs'),
			emptyRoute('/import'),
		]),
	});
	vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	const queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
	await act(async () => {
		root.render(
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={router} />
			</QueryClientProvider>
		);
		await router.navigate({
			to: route,
			search:
				route === '/' && initialProps.search
					? toSearchParams(initialProps.search)
					: {},
		});
	});
	const mounted: Harness = {
		container,
		rerender: (next) => {
			act(() => {
				updateProps(next);
			});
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

/** Sidebar link/button with the given text or accessible name. */
function byName(container: HTMLElement, name: string): HTMLElement | null {
	return (
		[...container.querySelectorAll<HTMLElement>('a, button')].find(
			(candidate) =>
				candidate.textContent?.trim() === name ||
				candidate.getAttribute('aria-label') === name
		) ?? null
	);
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.clearAllMocks();
});

describe('LibrarySidebar geometry (#56)', () => {
	it('is 260px expanded and a 64px rail when collapsed', async () => {
		const { container, rerender } = await mountSidebar();
		const aside = container.querySelector('aside');
		expect(aside?.className).toContain('w-[260px]');
		rerender({ collapsed: true });
		expect(container.querySelector('aside')?.className).toContain('w-16');
	});

	it('keeps the brand and the navigation reachable in the rail', async () => {
		const { container, rerender } = await mountSidebar();
		expect(container.textContent).toContain('nagame');
		rerender({ collapsed: true });
		expect(container.querySelector('aside svg')).not.toBeNull();
		expect(byName(container, 'Trash')).not.toBeNull();
		expect(container.querySelector('input[type="range"]')).toBeNull();
	});
});

describe('LibrarySidebar navigation rows (#56)', () => {
	it('marks All items as the current library view', async () => {
		const { container } = await mountSidebar();
		const all = byName(container, 'All items');
		expect(all?.getAttribute('aria-current')).toBe('page');
		expect(all?.getAttribute('href')).toBe('/');
	});

	it('All items keeps unrelated filters and drops only the Folder', async () => {
		const { container } = await mountSidebar({
			search: parseLibrarySearch({ q: 'beach', folder: 'f1', tags: 'sun' }),
		});
		const all = byName(container, 'All items');
		expect(all?.getAttribute('href')).toBe('/?q=beach&tags=sun');
	});

	it('links Trash out of the library', async () => {
		const { container } = await mountSidebar();
		expect(byName(container, 'Trash')?.getAttribute('href')).toBe('/trash');
	});

	it('marks Trash current and no library row current on the trash route', async () => {
		const { container } = await mountSidebar({ current: 'trash' }, '/trash');
		const trash = byName(container, 'Trash');
		expect(trash?.getAttribute('aria-current')).toBe('page');
		expect(trash?.className).toContain('bg-accent');
		expect(byName(container, 'All items')?.getAttribute('aria-current')).toBe(
			null
		);
	});

	it('never stretches a nav row to fill the leftover height', async () => {
		const { container, rerender } = await mountSidebar({
			folders: [{ id: 'f1', name: 'Trips', path: 'Trips', parent_id: null }],
			tags: [{ id: 't1', name: 'sun', aliases: [] }],
		});
		for (const name of [
			'All items',
			'Uncategorized',
			'Untagged',
			'Trash',
			'Jobs',
		]) {
			const row = byName(container, name);
			expect(row?.className).not.toContain('flex-1');
			// Nor shrink: an overflowing nav scrolls instead of squashing rows.
			expect(row?.className).toContain('shrink-0');
		}
		// The Folder row keeps its grow factor beside the disclosure button.
		const folderLink = [
			...container.querySelectorAll<HTMLAnchorElement>('a'),
		].find((anchor) => anchor.getAttribute('href')?.includes('folder=f1'));
		expect(folderLink?.className).toContain('flex-1');
		// The footer block itself does not grow either.
		const footer = byName(container, 'Jobs')?.parentElement;
		expect(footer?.className).not.toContain('flex-1');
		// Drawer rows keep their explicit 36 px touch height.
		rerender({ mode: 'drawer', open: true });
		expect(byName(container, 'Trash')?.className).toContain('h-9');
		expect(byName(container, 'Trash')?.className).not.toContain('flex-1');
	});

	it('renders the Folders and Tags section scaffolding', async () => {
		const { container } = await mountSidebar();
		const text = container.textContent ?? '';
		expect(text).toContain('Smart views');
		expect(text).toContain('Folders');
		expect(text).toContain('Tags');
	});

	it('shows the unfiltered library total beside the brand, blank when unknown', async () => {
		const { container, rerender } = await mountSidebar({ libraryTotal: 12 });
		expect(container.querySelector('[data-library-total]')?.textContent).toBe(
			'12 items'
		);
		rerender({ libraryTotal: undefined });
		expect(container.querySelector('[data-library-total]')).toBeNull();
		rerender({ collapsed: true, libraryTotal: 12 });
		expect(container.querySelector('[data-library-total]')).toBeNull();
	});
});

describe('LibrarySidebar smart views, folders and tags (#57)', () => {
	const folders = [
		{
			id: 'f1',
			name: 'Trips',
			path: 'Trips',
			parent_id: null,
		},
		{
			id: 'f2',
			name: '2026',
			path: 'Trips/2026',
			parent_id: 'f1',
		},
		{
			id: 'f3',
			name: 'Shoots',
			path: 'Shoots',
			parent_id: null,
		},
	];
	const tags = [
		{ id: 't1', name: 'sun', aliases: [] },
		{ id: 't2', name: 'winter', aliases: [] },
	];
	const counts: SidebarCounts = {
		all: 12,
		untagged: 3,
		folderById: new Map([
			['f1', 5],
			['f2', 2],
			['f3', 0],
		]),
		tagByName: new Map([
			['sun', 7],
			['winter', 1],
		]),
	};

	/** Find the anchor whose href contains the given query fragment. */
	function linkByHref(
		container: HTMLElement,
		fragment: string
	): HTMLElement | null {
		return (
			[...container.querySelectorAll<HTMLAnchorElement>('a')].find((anchor) =>
				(anchor.getAttribute('href') ?? '').includes(fragment)
			) ?? null
		);
	}

	/** Find the anchor with an exact href. */
	function linkByExactHref(
		container: HTMLElement,
		href: string
	): HTMLElement | null {
		return (
			[...container.querySelectorAll<HTMLAnchorElement>('a')].find(
				(anchor) => anchor.getAttribute('href') === href
			) ?? null
		);
	}

	it('renders All, Uncategorized and Untagged with honest counts', async () => {
		const { container } = await mountSidebar({ counts, folders, tags });
		expect(container.textContent).toContain('Uncategorized');
		expect(container.textContent).toContain('Untagged');
		expect(linkByExactHref(container, '/')?.textContent).toContain('12');
		expect(linkByHref(container, 'view=untagged')?.textContent).toContain('3');
		// Uncategorized has no count.
		expect(byName(container, 'Uncategorized')?.textContent).toBe(
			'Uncategorized'
		);
	});

	it('carries explicit search objects for each Smart view', async () => {
		const { container } = await mountSidebar({
			search: parseLibrarySearch({ q: 'lake', folder: 'f1' }),
		});
		expect(
			linkByHref(container, 'view=uncategorized')?.getAttribute('href')
		).toBe('/?q=lake&view=uncategorized');
		expect(linkByHref(container, 'view=untagged')?.getAttribute('href')).toBe(
			'/?q=lake&view=untagged'
		);
	});

	it('marks the current Smart view and clears the Folder on a view change', async () => {
		const { container } = await mountSidebar({
			search: parseLibrarySearch({ view: 'untagged' }),
		});
		expect(
			linkByHref(container, 'view=untagged')?.getAttribute('aria-current')
		).toBe('page');
		expect(
			linkByExactHref(container, '/')?.getAttribute('aria-current')
		).toBeNull();
		expect(linkByExactHref(container, '/')?.getAttribute('href')).toBe('/');
	});

	it('Folder rows set the Folder and reset the Smart view', async () => {
		const { container } = await mountSidebar({
			search: parseLibrarySearch({ view: 'uncategorized' }),
			folders,
			counts,
		});
		expect(linkByHref(container, 'folder=f1')?.getAttribute('href')).toBe(
			'/?folder=f1'
		);
		expect(
			linkByHref(container, 'folder=f1')?.getAttribute('aria-current')
		).toBeNull();
	});

	it('marks the active Folder row and renders the scope pill', async () => {
		const { container } = await mountSidebar({
			search: parseLibrarySearch({ folder: 'f1' }),
			folders,
			counts,
		});
		const active = linkByHref(container, 'folder=f1');
		expect(active?.getAttribute('aria-current')).toBe('page');
		expect(container.textContent).toContain('Folder scope');
		const trigger = byName(container, 'Folder scope, Whole subtree');
		expect(trigger?.textContent).toBe('Subtree');
	});

	it('shows the scope pill even with no Folder selected', async () => {
		const { container } = await mountSidebar({ folders, counts });
		expect(container.textContent).toContain('Folder scope');
		expect(byName(container, 'Folder scope, Whole subtree')).not.toBeNull();
	});

	it('keeps the scope pill 36 px on mobile and 24 px at desktop', async () => {
		const { container } = await mountSidebar({ folders, counts });
		const trigger = byName(container, 'Folder scope, Whole subtree');
		expect(trigger?.getAttribute('class')).toContain('h-9');
		expect(trigger?.getAttribute('class')).toContain('md:h-6');
	});

	it('sizes the new-Folder input and button to the sidebar scale', async () => {
		const { container } = await mountSidebar({ folders, counts });
		const input = container.querySelector<HTMLInputElement>(
			'input[aria-label="Folder name"]'
		);
		expect(input?.getAttribute('class')).toContain('h-9');
		expect(input?.getAttribute('class')).toContain('md:h-8');
		const create = byName(container, 'Create folder');
		expect(create?.getAttribute('class')).toContain('h-9');
		expect(create?.getAttribute('class')).toContain('md:h-8');
		expect(create?.getAttribute('class')).toContain('justify-start');
	});

	it('applies the picked Folder scope through the URL', async () => {
		const { container } = await mountSidebar({
			search: parseLibrarySearch({ folder: 'f1' }),
			folders,
			counts,
		});
		const trigger = byName(container, 'Folder scope, Whole subtree');
		act(() => {
			trigger?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		});
		const radios = [
			...document.querySelectorAll<HTMLElement>('[role="radio"]'),
		];
		expect(radios.map((radio) => radio.textContent)).toEqual([
			'Whole subtree',
			'This folder only',
		]);
		expect(radios[0]?.getAttribute('aria-checked')).toBe('true');
		expect(radios[1]?.getAttribute('aria-checked')).toBe('false');
		act(() => {
			radios[1]?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		});
		await act(async () => {
			await Promise.resolve();
		});
		expect(window.location.search).toContain('folderScope=direct');
	});

	it('keeps the scope choice in the URL with no Folder active', async () => {
		const { container } = await mountSidebar({ folders, counts });
		const trigger = byName(container, 'Folder scope, Whole subtree');
		act(() => {
			trigger?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		});
		const [, direct] = [
			...document.querySelectorAll<HTMLElement>('[role="radio"]'),
		];
		act(() => {
			direct?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		});
		await act(async () => {
			await Promise.resolve();
		});
		expect(window.location.search).toContain('folderScope=direct');
		expect(window.location.search).not.toContain('folder=');
	});

	it('folder disclosure is a sibling button, never nested in the link', async () => {
		const { container } = await mountSidebar({ folders });
		const disclosure = container.querySelector<HTMLButtonElement>(
			'button[aria-expanded]'
		);
		expect(disclosure?.getAttribute('aria-expanded')).toBe('false');
		expect(disclosure?.closest('a')).toBeNull();
		expect(disclosure?.parentElement?.querySelector('a')).not.toBeNull();
		act(() => {
			disclosure?.click();
		});
		expect(
			container
				.querySelector('button[aria-expanded]')
				?.getAttribute('aria-expanded')
		).toBe('true');
		expect(container.textContent).toContain('2026');
	});

	it('Tag rows filter the library and mark the active tag', async () => {
		const { container } = await mountSidebar({
			search: parseLibrarySearch({ tags: 'sun' }),
			tags,
			counts,
		});
		const sun =
			[...container.querySelectorAll<HTMLAnchorElement>('a')].find((anchor) =>
				anchor.textContent?.startsWith('sun')
			) ?? null;
		expect(sun?.getAttribute('href')).toBe('/?tags=sun');
		expect(sun?.getAttribute('aria-current')).toBe('page');
		expect(sun?.textContent).toContain('7');
	});

	it('creates a Folder under the active Folder (root otherwise)', async () => {
		const onCreateFolder = vi.fn(() => Promise.resolve(undefined));
		const { container } = await mountSidebar({
			onCreateFolder,
			search: parseLibrarySearch({ folder: 'f1' }),
			folders,
		});
		const input = container.querySelector<HTMLInputElement>(
			'input[aria-label="Folder name"]'
		);
		expect(input).not.toBeNull();
		act(() => {
			if (input) {
				const setValue = Object.getOwnPropertyDescriptor(
					HTMLInputElement.prototype,
					'value'
				)?.set;
				setValue?.call(input, 'New set');
				input.dispatchEvent(new Event('input', { bubbles: true }));
			}
		});
		await act(async () => {
			container
				.querySelector('form')
				?.dispatchEvent(
					new Event('submit', { bubbles: true, cancelable: true })
				);
			await Promise.resolve();
		});
		expect(onCreateFolder).toHaveBeenCalledWith('New set', 'f1');
	});
});

describe('LibrarySidebar mobile drawer (#65)', () => {
	it('renders nothing below 768 until it is opened', async () => {
		const { container, rerender } = await mountSidebar({ mode: 'drawer' });
		expect(container.querySelector('aside')).toBeNull();
		rerender({ open: true });
		expect(container.querySelector('aside')).not.toBeNull();
	});

	it('opens as a modal dialog with full rows, ignoring the rail flag', async () => {
		const { container } = await mountSidebar({
			collapsed: true,
			mode: 'drawer',
			open: true,
			tags: [{ id: 't1', name: 'sun', aliases: [] }],
		});
		const drawer = container.querySelector('[role="dialog"]');
		expect(drawer?.tagName).toBe('ASIDE');
		expect(drawer?.getAttribute('aria-modal')).toBe('true');
		expect(drawer?.getAttribute('aria-label')).toBe('Library navigation');
		expect(drawer?.className).toContain('w-[260px]');
		expect(byName(container, 'All items')?.textContent).toContain('All items');
		expect(byName(container, 'sun')).not.toBeNull();
		expect(container.querySelector('input[type="range"]')).not.toBeNull();
	});

	it('focuses its close control on open and closes on Escape', async () => {
		const onClose = vi.fn();
		const { container } = await mountSidebar({
			mode: 'drawer',
			onClose,
			open: true,
		});
		const close = byName(
			container.querySelector<HTMLElement>('[role="dialog"]') ?? container,
			'Close navigation'
		);
		expect(document.activeElement).toBe(close);
		press('Escape');
		expect(onClose).toHaveBeenCalledTimes(1);
	});

	it('closes from the backdrop, which is never tabbable', async () => {
		const onClose = vi.fn();
		const { container } = await mountSidebar({
			mode: 'drawer',
			onClose,
			open: true,
		});
		const backdrop = container.querySelector<HTMLButtonElement>(
			'button[tabindex="-1"]'
		);
		expect(backdrop?.getAttribute('aria-label')).toBe('Close navigation');
		act(() => {
			backdrop?.click();
		});
		expect(onClose).toHaveBeenCalledTimes(1);
	});

	it('traps Tab inside the drawer and wraps both directions', async () => {
		const { container } = await mountSidebar({ mode: 'drawer', open: true });
		const drawer = container.querySelector<HTMLElement>('[role="dialog"]');
		if (!drawer) {
			throw new Error('drawer missing');
		}
		const focusable = focusableWithin(drawer);
		const [first] = focusable;
		const last = focusable.at(-1);
		last?.focus();
		const forward = press('Tab');
		expect(forward.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(first);
		const backward = press('Tab', true);
		expect(backward.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(last);
	});

	it('returns focus to the origin when it closes', async () => {
		const origin = document.createElement('button');
		origin.textContent = 'origin';
		document.body.appendChild(origin);
		origin.focus();
		const { rerender } = await mountSidebar({
			mode: 'drawer',
			open: true,
		});
		expect(document.activeElement).not.toBe(origin);
		rerender({ open: false });
		expect(document.activeElement).toBe(origin);
		origin.remove();
	});

	it('is the same drawer on Trash, with Trash current and library links bare (#63)', async () => {
		const { container } = await mountSidebar(
			{ current: 'trash', mode: 'drawer', open: true },
			'/trash'
		);
		const drawer = container.querySelector('[role="dialog"]');
		expect(drawer?.getAttribute('aria-label')).toBe('Library navigation');
		expect(byName(container, 'Trash')?.getAttribute('aria-current')).toBe(
			'page'
		);
		// Library rows keep library semantics on Trash: no Trash query leaks.
		expect(byName(container, 'All items')?.getAttribute('href')).toBe('/');
		expect(
			byName(container, 'All items')?.getAttribute('aria-current')
		).toBeNull();
	});
});

describe('LibrarySidebar footer (#56)', () => {
	it('drives density from the footer range', async () => {
		const onDensityChange = vi.fn();
		const { container } = await mountSidebar({ onDensityChange });
		const range = container.querySelector<HTMLInputElement>(
			'input[type="range"]'
		);
		expect(range?.getAttribute('aria-label')).toBe('Density');
		expect(range?.value).toBe('180');
		act(() => {
			if (range) {
				const setValue = Object.getOwnPropertyDescriptor(
					HTMLInputElement.prototype,
					'value'
				)?.set;
				setValue?.call(range, '240');
				range.dispatchEvent(new Event('input', { bubbles: true }));
			}
		});
		expect(onDensityChange).toHaveBeenCalledTimes(1);
	});

	it('shows the account, Jobs and Log out in both themes', async () => {
		const onLogout = vi.fn();
		const { container } = await mountSidebar({ onLogout });
		expect(container.textContent).toContain('alexis');
		expect(byName(container, 'Jobs')?.getAttribute('href')).toBe('/jobs');
		act(() => {
			byName(container, 'Log out')?.click();
		});
		expect(onLogout).toHaveBeenCalledTimes(1);
	});

	it('matches Log out to the sidebar control height', async () => {
		const { container } = await mountSidebar();
		const logout = byName(container, 'Log out');
		expect(logout?.getAttribute('class')).toContain('h-9');
		expect(logout?.getAttribute('class')).toContain('md:h-8');
		expect(logout?.getAttribute('class')).not.toContain('md:h-7');
	});
});
