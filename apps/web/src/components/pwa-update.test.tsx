// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';
import { OfflineBanner } from './pwa-update';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

/** Mount the banner with a forced `navigator.onLine` value. */
function mount(online: boolean): HTMLElement {
	Object.defineProperty(navigator, 'onLine', {
		configurable: true,
		value: online,
	});
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	act(() => {
		root?.render(<OfflineBanner />);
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

describe('OfflineBanner (#15/#65)', () => {
	it('renders nothing while online', () => {
		const mounted = mount(true);
		expect(mounted.textContent).toBe('');
	});

	it('announces the offline state through role=status', () => {
		const mounted = mount(false);
		const strip = mounted.querySelector('[role="status"]');
		expect(strip).not.toBeNull();
		expect(strip?.textContent).toContain('You are offline');
	});

	it('uses the accent tokens on the page ground, never the primary fill', () => {
		const mounted = mount(false);
		const strip = mounted.querySelector('[role="status"]');
		expect(strip?.className).toContain('bg-accent');
		expect(strip?.className).toContain('text-accent-foreground');
		expect(strip?.className).not.toContain('bg-primary');
	});
});
