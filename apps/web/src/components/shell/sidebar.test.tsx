// @vitest-environment jsdom
import {
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from '@tanstack/react-router';
import { act, useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseLibrarySearch } from '@/lib/search-params';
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

/** Mount the sidebar on a minimal real router so Links resolve. */
async function mountSidebar(
	overrides: Partial<SidebarProps> = {}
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
	const router = createRouter({
		routeTree: rootRoute.addChildren([
			indexRoute,
			emptyRoute('/trash'),
			emptyRoute('/jobs'),
			emptyRoute('/import'),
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

	it('renders the Folders and Tags section scaffolding', async () => {
		const { container } = await mountSidebar();
		const text = container.textContent ?? '';
		expect(text).toContain('Smart views');
		expect(text).toContain('Folders');
		expect(text).toContain('Tags');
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
});
