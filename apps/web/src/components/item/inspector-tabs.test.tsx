// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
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

	it('wires tabs to tabpanels with aria-controls/labelledby', () => {
		const { container } = mountTabs('properties', vi.fn());
		const tabs = [...container.querySelectorAll('[role="tab"]')];
		expect(tabs).toHaveLength(2);
		for (const tab of tabs) {
			expect(tab.id).toBeTruthy();
			expect(tab.getAttribute('aria-controls')).toBeTruthy();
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
