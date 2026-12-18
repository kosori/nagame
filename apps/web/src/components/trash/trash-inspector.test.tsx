// @vitest-environment jsdom
import type { TrashItemResponse } from '@nagame/api-client';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { TrashInspector } from './trash-inspector';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

/** One trashed Item fixture with the purge fields the inspector reads. */
function trashItem(
	overrides: Partial<TrashItemResponse> = {}
): TrashItemResponse {
	return {
		id: 't1',
		sha256: 'ab'.repeat(32),
		ext: 'jpg',
		mime: 'image/jpeg',
		size_bytes: 2048,
		title: 'Sunset',
		submitted_filename: 'sunset.jpg',
		filename_mismatch: false,
		width: 1920,
		height: 1080,
		duration_ms: null,
		favorite: false,
		rating: null,
		source_url: null,
		notes: null,
		provenance: [],
		media: {},
		preview_status: 'ready',
		thumbhash: null,
		folder_ids: [],
		created_at: '2026-01-01T00:00:00Z',
		imported_at: '2026-01-02T00:00:00Z',
		taken_at: null,
		deleted_at: '2026-01-03T00:00:00Z',
		stack_id: null,
		tags: ['sun'],
		days_remaining: 30,
		purge_at: '2026-02-02T00:00:00Z',
		...overrides,
	} as TrashItemResponse;
}

type InspectorProps = Parameters<typeof TrashInspector>[0];

type Harness = {
	container: HTMLElement;
	unmount: () => void;
};

let harness: Harness | null = null;

/** Mount the trash inspector with injectable state. */
function mount(overrides: Partial<InspectorProps> = {}): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	act(() => {
		root.render(
			<TrashInspector
				onRestore={vi.fn()}
				preview={undefined}
				previewError={false}
				previewPending={false}
				restoreError={false}
				restoring={false}
				selected={null}
				{...overrides}
			/>
		);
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

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.restoreAllMocks();
});

describe('TrashInspector empty state (#62)', () => {
	it('shows the trash count, bytes and the 30-day retention sentence', () => {
		const { container } = mount({
			preview: {
				trashed_count: 3,
				trashed_bytes: 3072,
				eligible_count: 1,
				eligible_bytes: 1024,
			},
		});
		const text = container.textContent ?? '';
		expect(text).toContain('3');
		expect(text).toContain('3.0 KB');
		expect(text).toContain('30 days');
	});

	it('renders a dash instead of a spinner while the preview loads', () => {
		const { container } = mount({ previewPending: true });
		const text = container.textContent ?? '';
		expect(text).toContain('—');
	});

	it('keeps a Properties tab and panel in the empty state', () => {
		const { container } = mount();
		const tab = container.querySelector('[role="tab"]');
		expect(tab?.getAttribute('aria-selected')).toBe('true');
		expect(tab?.textContent).toBe('Properties');
		expect(container.querySelector('[role="tabpanel"]')).not.toBeNull();
	});

	it('adds a Filter tab over the trash facets, Properties still first', () => {
		const { container } = mount({ filter: <p>Facet chips</p> });
		const tabs = [...container.querySelectorAll<HTMLElement>('[role="tab"]')];
		expect(tabs.map((tab) => tab.textContent)).toEqual([
			'Properties',
			'Filter',
		]);
		click(tabs[1]);
		expect(tabs[1]?.getAttribute('aria-selected')).toBe('true');
		expect(container.textContent).toContain('Facet chips');
		// Read-only: the Filter panel is the only new surface, no form.
		expect(container.querySelector('form')).toBeNull();
	});

	it('lists only the shortcuts that actually work on Trash', () => {
		const { container } = mount();
		const section = container.querySelector('section[aria-label="Shortcuts"]');
		expect(section).not.toBeNull();
		expect(section?.querySelectorAll('dt')).toHaveLength(6);
		const text = section?.textContent ?? '';
		expect(text).toContain('Select item');
		expect(text).toContain('Enter / Space');
		expect(text).toContain('Search');
		expect(text).toContain('Move focus');
		expect(text).toContain('Row start / end');
		expect(text).toContain('Jump rows');
		expect(text).toContain('Close / back');
		// No dead keys: QuickLook/Space and the X toggle do not exist here.
		expect(text).not.toContain('QuickLook');
		expect(text).not.toContain('Toggle select');
	});
});

describe('TrashInspector selected state (#62)', () => {
	it('shows read-only metadata, trash dates and Restore as the action', () => {
		const { container } = mount({ selected: trashItem() });
		const text = container.textContent ?? '';
		expect(text).toContain('Sunset');
		expect(text).toContain('Trashed');
		expect(text).toContain('Purge after');
		expect(text).toContain('30 days left before purge');
		expect(text).toContain('Technical');
		const restore = [...container.querySelectorAll('button')].find(
			(button) => button.textContent === 'Restore'
		);
		expect(restore).not.toBeUndefined();
		expect(restore?.className).toContain('bg-primary');
	});

	it('never renders the editable Item form', () => {
		const { container } = mount({ selected: trashItem() });
		expect(container.querySelector('form')).toBeNull();
		expect(container.querySelectorAll('input, textarea, select')).toHaveLength(
			0
		);
		expect(container.textContent).not.toContain('Save');
	});

	it('restores on click and reports a failed restore inside the panel', () => {
		const onRestore = vi.fn();
		const { container } = mount({ onRestore, selected: trashItem() });
		click(
			[...container.querySelectorAll('button')].find(
				(button) => button.textContent === 'Restore'
			)
		);
		expect(onRestore).toHaveBeenCalledOnce();

		const failed = mount({ restoreError: true, selected: trashItem() });
		expect(
			failed.container.querySelector('[role="alert"]')?.textContent
		).toContain('Could not restore');
	});
});
