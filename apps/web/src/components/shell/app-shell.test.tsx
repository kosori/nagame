// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';
import { AppShell } from './app-shell';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

/** Mount the shell with marker panes. */
function mount(): HTMLElement {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	act(() => {
		root?.render(
			<AppShell
				sidebar={<aside data-pane='sidebar'>sidebar</aside>}
				topbar={<header data-pane='topbar'>topbar</header>}
			>
				<main data-pane='main'>gallery</main>
				<aside data-pane='inspector'>inspector</aside>
			</AppShell>
		);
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
});

describe('AppShell three-pane composition (#56)', () => {
	it('lays out sidebar · main · inspector in one viewport-height row', () => {
		const mounted = mount();
		const rootElement = mounted.firstElementChild;
		expect(rootElement?.className).toContain('h-dvh');
		expect(rootElement?.className).toContain('flex');
		const panes = [...mounted.querySelectorAll('[data-pane]')].map((pane) =>
			pane.getAttribute('data-pane')
		);
		expect(panes).toEqual(['sidebar', 'topbar', 'main', 'inspector']);
	});

	it('keeps the inspector a sibling of the main column, never in a scroller', () => {
		const mounted = mount();
		const main = mounted.querySelector('[data-pane="main"]');
		const inspector = mounted.querySelector('[data-pane="inspector"]');
		expect(main?.parentElement).toBe(inspector?.parentElement);
		const row = main?.parentElement;
		expect(row?.className).toContain('min-h-0');
		expect(
			row?.parentElement?.querySelector('[data-pane="topbar"]')
		).not.toBeNull();
	});
});
