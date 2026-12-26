// @vitest-environment jsdom
import type { ItemResponse } from '@nagame/api-client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { chipClass } from '@/components/ui/chip';
import { InspectorPanel } from './inspector';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
	folders: vi.fn(),
	tags: vi.fn(),
}));

vi.mock('@/lib/api', async (importOriginal) => {
	const actual = await importOriginal<typeof import('@/lib/api')>();
	const { queryOptions } = await import('@tanstack/react-query');
	return {
		...actual,
		foldersQueryOptions: () =>
			queryOptions({
				queryKey: ['folders.list'] as const,
				queryFn: mocks.folders,
			}),
		tagsQueryOptions: () =>
			queryOptions({
				queryKey: ['tags.list'] as const,
				queryFn: mocks.tags,
			}),
	};
});

/** One Item fixture (mirrors the quicklook.test factory shape). */
function item(overrides: Partial<ItemResponse> = {}): ItemResponse {
	return {
		id: '01ITEM',
		sha256: 'ab'.repeat(32),
		ext: 'jpg',
		mime: 'image/jpeg',
		size_bytes: 2048,
		title: 'Original title',
		submitted_filename: 'original.jpg',
		filename_mismatch: false,
		width: 800,
		height: 400,
		duration_ms: null,
		favorite: false,
		rating: null,
		source_url: null,
		notes: null,
		provenance: [],
		media: { kind: 'image', previewable: true },
		preview_status: 'ready',
		thumbhash: null,
		folder_ids: ['f1'],
		created_at: '2026-01-01T00:00:00Z',
		imported_at: '2026-01-02T00:00:00Z',
		taken_at: null,
		deleted_at: null,
		stack_id: null,
		tags: ['landscape'],
		...overrides,
	} as ItemResponse;
}

type Harness = { container: HTMLElement; unmount: () => void };

let harness: Harness | null = null;

/** Mount the inspector panel for a set of Items. */
function mount(items: ItemResponse[]): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	act(() => {
		root.render(
			<QueryClientProvider
				client={
					new QueryClient({ defaultOptions: { queries: { retry: false } } })
				}
			>
				<InspectorPanel items={items} />
			</QueryClientProvider>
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

/** Flush pending queries and React commits. */
async function flush(): Promise<void> {
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 0);
		});
	});
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 0);
		});
	});
}

/** A button by its exact text. */
function button(container: HTMLElement, name: string): HTMLElement | null {
	return (
		[...container.querySelectorAll('button')].find(
			(candidate) => candidate.textContent?.trim() === name
		) ?? null
	);
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.clearAllMocks();
	mocks.folders.mockReset();
	mocks.tags.mockReset();
});

describe('ItemInspector fields on the shared scale (#70)', () => {
	it('uses the vendored Input recipe for title, tags and source URL', async () => {
		mocks.folders.mockResolvedValue([
			{ id: 'f1', name: 'Trips', path: 'Trips' },
		]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item()]);
		await flush();
		const title = container.querySelector<HTMLInputElement>(
			'form input:not([type="date"])'
		);
		expect(title?.getAttribute('data-slot')).toBe('input');
		expect(title?.getAttribute('class')).toContain('h-8');
		expect(title?.getAttribute('class')).toContain('px-2.5');
		const tagInput = container.querySelector<HTMLInputElement>(
			'input[aria-label="Tags"]'
		);
		expect(tagInput?.getAttribute('data-slot')).toBe('input');
		// No native datalist arrow: suggestions are the chip row below the field.
		expect(tagInput?.getAttribute('list')).toBeNull();
		expect(container.querySelector('datalist')).toBeNull();
		const source = [
			...container.querySelectorAll<HTMLInputElement>('input'),
		].at(-1);
		expect(source?.getAttribute('data-slot')).toBe('input');
	});

	it('keeps the notes textarea on the matching field recipe', () => {
		mocks.folders.mockResolvedValue([]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item()]);
		const notes = container.querySelector<HTMLTextAreaElement>('textarea');
		const className = notes?.getAttribute('class') ?? '';
		expect(className).toContain('min-h-20');
		expect(className).toContain('px-2.5');
		expect(className).toContain('py-1.5');
		expect(className).toContain('rounded-control');
		expect(className).toContain('border-input');
	});

	it('uses the vendored Checkbox for Folder membership rows and keeps toggling', async () => {
		mocks.folders.mockResolvedValue([
			{ id: 'f1', name: 'Trips', path: 'Trips' },
		]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item()]);
		await flush();
		const checkbox = container.querySelector<HTMLElement>(
			'[role="checkbox"][aria-label="Trips"]'
		);
		expect(checkbox?.getAttribute('aria-checked')).toBe('true');
		act(() => {
			checkbox?.dispatchEvent(
				new MouseEvent('click', { bubbles: true, cancelable: true })
			);
		});
		expect(checkbox?.getAttribute('aria-checked')).toBe('false');
	});

	it('renders tag chips with the shared chip recipe', () => {
		mocks.folders.mockResolvedValue([]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item()]);
		const chip = [...container.querySelectorAll('span')].find(
			(span) => span.textContent === 'landscape'
		);
		expect(chip?.getAttribute('class')).toContain(chipClass);
	});

	it('renders every inspector action at the default 32px button size', async () => {
		mocks.folders.mockResolvedValue([]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item()]);
		await flush();
		for (const name of [
			'Add to favorites',
			'Save',
			'Move to trash',
			'Remove tag landscape',
		]) {
			const action = button(container, name);
			if (name === 'Remove tag landscape') {
				const className = action?.getAttribute('class') ?? '';
				expect(className).not.toContain('h-7');
				continue;
			}
			const className = action?.getAttribute('class') ?? '';
			expect(className, name).toContain('h-8');
			expect(className, name).not.toContain('h-7');
		}
	});
});

describe('AggregateInspector bulk controls (#70)', () => {
	it('uses the vendored Input and Select wrapper, keeping ids', async () => {
		mocks.folders.mockResolvedValue([
			{ id: 'f1', name: 'Trips', path: 'Trips' },
		]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item(), item({ id: '02ITEM' })]);
		await flush();
		const bulkTag = container.querySelector<HTMLInputElement>('#bulk-add-tag');
		expect(bulkTag?.getAttribute('data-slot')).toBe('input');
		expect(bulkTag?.getAttribute('class')).toContain('h-8');

		const bulkFolder =
			container.querySelector<HTMLSelectElement>('#bulk-add-folder');
		expect(bulkFolder?.options[0]?.textContent).toBe('Folders');
		expect(bulkFolder?.options[1]?.textContent).toBe('Trips');
		const wrapper = bulkFolder?.parentElement;
		expect(wrapper?.className).toContain('relative');
		expect(wrapper?.querySelector('svg[aria-hidden="true"]')).not.toBeNull();

		act(() => {
			const select = bulkFolder as HTMLSelectElement;
			select.value = 'f1';
			select.dispatchEvent(new Event('change', { bubbles: true }));
		});
		expect(bulkFolder?.value).toBe('f1');
	});

	it('renders combined tags and folders as shared chips', async () => {
		mocks.folders.mockResolvedValue([
			{ id: 'f1', name: 'Trips', path: 'Trips' },
		]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item(), item({ id: '02ITEM' })]);
		await flush();
		const chips = [...container.querySelectorAll('span')].filter((span) =>
			(span.getAttribute('class') ?? '').includes('rounded-chip')
		);
		expect(chips.length).toBeGreaterThanOrEqual(2);
		for (const chip of chips) {
			expect(chip.getAttribute('class')).toContain(chipClass);
		}
	});

	it('keeps every bulk action at the default 32px button size', async () => {
		mocks.folders.mockResolvedValue([]);
		mocks.tags.mockResolvedValue([]);
		const { container } = mount([item(), item({ id: '02ITEM' })]);
		await flush();
		const actions = [...container.querySelectorAll('button')].filter(
			(candidate) =>
				['Clear selection', 'Set favorite on all', 'Save'].includes(
					candidate.textContent?.trim() ?? ''
				)
		);
		expect(actions.length).toBeGreaterThanOrEqual(3);
		for (const action of actions) {
			const className = action.getAttribute('class') ?? '';
			expect(className).toContain('h-8');
			expect(className).not.toContain('h-7');
		}
	});
});
