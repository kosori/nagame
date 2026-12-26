// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { tabsListClass, tabsTriggerClass } from '@/components/ui/tabs';
import type { LibraryInspectorTab } from '@/lib/search-params';
import { InspectorTabs } from './inspector';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type Harness = {
	container: HTMLElement;
	rerender: (tab: LibraryInspectorTab) => void;
	unmount: () => void;
};

let harness: Harness | null = null;

/** Mount controlled InspectorTabs with marker panes in jsdom. */
function mountTabs(
	tab: LibraryInspectorTab,
	onTabChange: (tab: LibraryInspectorTab) => void
): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	const render = (current: LibraryInspectorTab) =>
		act(() => {
			root.render(
				<InspectorTabs
					filter={<p>filter pane</p>}
					onTabChange={onTabChange}
					properties={<p>properties pane</p>}
					tab={current}
				/>
			);
		});
	render(tab);
	const mounted: Harness = {
		container,
		rerender: render,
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

/** Click the tab button with the given accessible name. */
function clickTab(container: HTMLElement, name: string): void {
	const button = [...container.querySelectorAll('button')].find(
		(candidate) => candidate.textContent === name
	);
	act(() => {
		button?.click();
	});
}

/** The tab button with the given accessible name. */
function tab(container: HTMLElement, name: string): HTMLButtonElement {
	const button = [
		...container.querySelectorAll<HTMLButtonElement>('[role="tab"]'),
	].find((candidate) => candidate.textContent === name);
	if (!button) {
		throw new Error(`missing tab ${name}`);
	}
	return button;
}

/** Dispatch a keydown on one tab button. */
function pressTab(button: HTMLButtonElement, key: string): KeyboardEvent {
	const event = new KeyboardEvent('keydown', {
		key,
		bubbles: true,
		cancelable: true,
	});
	act(() => {
		button.dispatchEvent(event);
	});
	return event;
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.clearAllMocks();
});

describe('InspectorTabs (controlled)', () => {
	it('renders the prop-selected pane only', () => {
		const { container } = mountTabs('filter', vi.fn());
		expect(container.textContent).toContain('filter pane');
		expect(container.textContent).not.toContain('properties pane');
		const selected = [...container.querySelectorAll('button')].filter(
			(button) => button.getAttribute('aria-selected') === 'true'
		);
		expect(selected.map((button) => button.textContent)).toEqual(['Filter']);
	});

	it('wires the selected tab to its mounted tabpanel', () => {
		const { container } = mountTabs('properties', vi.fn());
		const tabs = [...container.querySelectorAll('[role="tab"]')];
		expect(tabs).toHaveLength(2);
		for (const tab of tabs) {
			expect(tab.id).toBeTruthy();
		}
		const selected = tabs.find(
			(tab) => tab.getAttribute('aria-selected') === 'true'
		);
		const panel = container.querySelector('[role="tabpanel"]');
		expect(panel?.id).toBe(selected?.getAttribute('aria-controls'));
		expect(panel?.getAttribute('aria-labelledby')).toBe(selected?.id);
		expect(panel?.textContent).toContain('properties pane');
	});

	it('reports tab clicks via onTabChange without switching itself', () => {
		const onTabChange = vi.fn();
		const { container, rerender } = mountTabs('properties', onTabChange);
		clickTab(container, 'Filter');
		expect(onTabChange).toHaveBeenCalledWith('filter');
		// Controlled: pane stays until the owner re-renders with the new tab.
		expect(container.textContent).toContain('properties pane');
		rerender('filter');
		expect(container.textContent).toContain('filter pane');
		expect(container.textContent).not.toContain('properties pane');
	});
});

describe('InspectorTabs segmented recipe (#68, #70)', () => {
	it('renders the tablist container with the shared segmented recipe', () => {
		const { container } = mountTabs('properties', vi.fn());
		const list = container.querySelector('[role="tablist"]');
		expect(list?.getAttribute('class')).toBe(tabsListClass);
	});

	it('styles tabs through aria-selected, never a primary fill', () => {
		const { container } = mountTabs('filter', vi.fn());
		for (const name of ['Properties', 'Filter']) {
			const className = tab(container, name).getAttribute('class') ?? '';
			expect(className).toBe(tabsTriggerClass);
			expect(className).toContain('aria-selected:bg-muted-strong');
			expect(className).toContain('aria-selected:text-foreground');
			expect(className).not.toContain('bg-primary');
			expect(className).not.toContain('text-primary-foreground');
			expect(className).not.toContain('py-1');
		}
	});
});

describe('InspectorTabs keyboard behaviour (#59)', () => {
	it('keeps one tab stop: only the selected tab is tabbable', () => {
		const { container, rerender } = mountTabs('properties', vi.fn());
		expect(tab(container, 'Properties').tabIndex).toBe(0);
		expect(tab(container, 'Filter').tabIndex).toBe(-1);
		rerender('filter');
		expect(tab(container, 'Properties').tabIndex).toBe(-1);
		expect(tab(container, 'Filter').tabIndex).toBe(0);
	});

	it('moves and activates on ArrowRight/ArrowLeft, wrapping', () => {
		const onTabChange = vi.fn();
		const { container, rerender } = mountTabs('properties', onTabChange);
		const right = pressTab(tab(container, 'Properties'), 'ArrowRight');
		expect(right.defaultPrevented).toBe(true);
		expect(onTabChange).toHaveBeenLastCalledWith('filter');
		expect(document.activeElement).toBe(tab(container, 'Filter'));
		rerender('filter');
		pressTab(tab(container, 'Filter'), 'ArrowRight');
		expect(onTabChange).toHaveBeenLastCalledWith('properties');
		rerender('properties');
		pressTab(tab(container, 'Properties'), 'ArrowLeft');
		expect(onTabChange).toHaveBeenLastCalledWith('filter');
	});

	it('moves to the first/last tab on Home/End', () => {
		const onTabChange = vi.fn();
		const { container, rerender } = mountTabs('properties', onTabChange);
		pressTab(tab(container, 'Properties'), 'End');
		expect(onTabChange).toHaveBeenLastCalledWith('filter');
		expect(document.activeElement).toBe(tab(container, 'Filter'));
		rerender('filter');
		pressTab(tab(container, 'Filter'), 'Home');
		expect(onTabChange).toHaveBeenLastCalledWith('properties');
		expect(document.activeElement).toBe(tab(container, 'Properties'));
	});

	it('points aria-controls only at the mounted panel', () => {
		const { container, rerender } = mountTabs('properties', vi.fn());
		expect(tab(container, 'Properties').getAttribute('aria-controls')).toBe(
			container.querySelector('[role="tabpanel"]')?.id
		);
		expect(tab(container, 'Filter').hasAttribute('aria-controls')).toBe(false);
		rerender('filter');
		expect(tab(container, 'Filter').getAttribute('aria-controls')).toBe(
			container.querySelector('[role="tabpanel"]')?.id
		);
		expect(tab(container, 'Properties').hasAttribute('aria-controls')).toBe(
			false
		);
	});
});
