// @vitest-environment jsdom
import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from '@tanstack/react-router';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { NotFoundComponent } from './__root';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

/** Mount an unmatched URL on a minimal router carrying the real 404. */
async function mountNotFound(): Promise<HTMLElement> {
	const rootRoute = createRootRoute({ notFoundComponent: NotFoundComponent });
	const indexRoute = createRoute({
		getParentRoute: () => rootRoute,
		path: '/',
		component: () => <p>library</p>,
	});
	const router = createRouter({
		history: createMemoryHistory({ initialEntries: ['/missing-page'] }),
		routeTree: rootRoute.addChildren([indexRoute]),
	});
	vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	await act(async () => {
		root?.render(<RouterProvider router={router} />);
		await Promise.resolve();
	});
	return container;
}

afterEach(() => {
	act(() => {
		root?.unmount();
	});
	container?.remove();
	container = null;
	root = null;
	vi.restoreAllMocks();
});

describe('NotFoundComponent (#65)', () => {
	it('renders the themed 404 copy for an unmatched path', async () => {
		const mounted = await mountNotFound();
		const main = mounted.querySelector('main');
		expect(main).not.toBeNull();
		expect(main?.textContent).toContain('Not found');
	});

	it('sits on the page ground with the theme tokens', async () => {
		const mounted = await mountNotFound();
		const main = mounted.querySelector('main');
		expect(main?.className).toContain('bg-background');
		expect(main?.className).toContain('text-foreground');
		expect(main?.className).toContain('min-h-dvh');
	});

	it('offers a way back to the library', async () => {
		const mounted = await mountNotFound();
		const back = mounted.querySelector('main a');
		expect(back?.getAttribute('href')).toBe('/');
		expect(back?.textContent).toBe('Go to the library');
		expect(back?.className).toContain('text-primary');
	});

	it('lays out as a left-aligned column with top padding (design)', async () => {
		const mounted = await mountNotFound();
		const main = mounted.querySelector('main');
		expect(main?.className).not.toContain('items-center');
		const block = main?.firstElementChild;
		expect(block?.className).toContain('items-start');
		expect(block?.className).toContain('pt-24');
		expect(block?.className).toContain('max-w-5xl');
	});
});
