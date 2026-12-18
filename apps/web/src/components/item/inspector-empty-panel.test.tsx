// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { InspectorEmptyPanel } from './inspector';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
	items: vi.fn(),
	favorites: vi.fn(),
	untagged: vi.fn(),
	folders: vi.fn(),
}));

vi.mock('@/lib/api', async (importOriginal) => {
	const actual = await importOriginal<typeof import('@/lib/api')>();
	const { queryOptions } = await import('@tanstack/react-query');
	return {
		...actual,
		libraryCountQueryOptions: (search: { favorite?: boolean }) =>
			queryOptions({
				queryKey: [
					'items.list',
					'count',
					search.favorite ? 'favorites' : 'items',
				] as const,
				queryFn: search.favorite ? mocks.favorites : mocks.items,
			}),
		untaggedCountQueryOptions: () =>
			queryOptions({
				queryKey: ['items.list', 'count', 'untagged'] as const,
				queryFn: mocks.untagged,
			}),
		foldersQueryOptions: () =>
			queryOptions({
				queryKey: ['folders.list'] as const,
				queryFn: mocks.folders,
			}),
	};
});

type PanelProps = Parameters<typeof InspectorEmptyPanel>[0];

type Harness = {
	container: HTMLElement;
	unmount: () => void;
};

let harness: Harness | null = null;

/** Mount the empty Properties panel with marker handlers. */
function mount(overrides: Partial<PanelProps> = {}): Harness {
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
				<InspectorEmptyPanel
					jumpPending={false}
					onDateChange={vi.fn()}
					onJump={vi.fn()}
					statsEnabled={true}
					tagNames={['sun']}
					{...overrides}
				/>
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
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 0);
		});
	});
}

/** Stat card value by its data-stat name. */
function stat(container: HTMLElement, name: string): string {
	const card = container.querySelector(`[data-stat="${name}"]`);
	return card?.querySelector('dd')?.textContent ?? '';
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.clearAllMocks();
	mocks.items.mockReset();
	mocks.favorites.mockReset();
	mocks.untagged.mockReset();
	mocks.folders.mockReset();
});

describe('InspectorEmptyPanel stats (#59)', () => {
	it('shows the four limit-1 counts and the Folder list length', async () => {
		mocks.items.mockResolvedValue(142);
		mocks.favorites.mockResolvedValue(9);
		mocks.untagged.mockResolvedValue(27);
		mocks.folders.mockResolvedValue([{ id: 'f' }, { id: 'g' }, { id: 'h' }]);
		const { container } = mount();
		await flush();
		expect(stat(container, 'items')).toBe('142');
		expect(stat(container, 'favorites')).toBe('9');
		expect(stat(container, 'untagged')).toBe('27');
		expect(stat(container, 'folders')).toBe('3');
	});

	it('renders an em dash while counts are pending', () => {
		mocks.items.mockReturnValue(new Promise(() => undefined));
		mocks.favorites.mockReturnValue(new Promise(() => undefined));
		mocks.untagged.mockReturnValue(new Promise(() => undefined));
		mocks.folders.mockReturnValue(new Promise(() => undefined));
		const { container } = mount();
		for (const name of ['items', 'folders', 'favorites', 'untagged']) {
			expect(stat(container, name)).toBe('—');
		}
	});

	it('renders an em dash when a count fails', async () => {
		mocks.items.mockRejectedValue(new Error('nope'));
		mocks.favorites.mockRejectedValue(new Error('nope'));
		mocks.untagged.mockRejectedValue(new Error('nope'));
		mocks.folders.mockRejectedValue(new Error('nope'));
		const { container } = mount();
		await flush();
		for (const name of ['items', 'folders', 'favorites', 'untagged']) {
			expect(stat(container, name)).toBe('—');
		}
	});

	it('does not fetch when the docked empty pane is not visible', () => {
		mocks.items.mockResolvedValue(1);
		mocks.favorites.mockResolvedValue(1);
		mocks.untagged.mockResolvedValue(1);
		mocks.folders.mockResolvedValue([]);
		const { container } = mount({ statsEnabled: false });
		expect(mocks.items).not.toHaveBeenCalled();
		expect(mocks.favorites).not.toHaveBeenCalled();
		expect(mocks.untagged).not.toHaveBeenCalled();
		expect(mocks.folders).not.toHaveBeenCalled();
		expect(stat(container, 'items')).toBe('—');
	});

	it('treats an empty tag registry as every Item being untagged', async () => {
		mocks.items.mockResolvedValue(42);
		mocks.favorites.mockResolvedValue(4);
		mocks.folders.mockResolvedValue([]);
		const { container } = mount({ tagNames: [] });
		await flush();
		expect(stat(container, 'items')).toBe('42');
		expect(stat(container, 'untagged')).toBe('42');
		expect(mocks.untagged).not.toHaveBeenCalled();
	});

	it('leaves Untagged as a dash until the tag list has loaded', () => {
		mocks.items.mockResolvedValue(42);
		mocks.favorites.mockResolvedValue(4);
		mocks.folders.mockResolvedValue([]);
		const { container } = mount({ tagNames: undefined });
		expect(stat(container, 'untagged')).toBe('—');
	});
});

describe('InspectorEmptyPanel date filter (#70)', () => {
	it('renders the date input and Jump to date at the same 32px height', () => {
		mocks.items.mockResolvedValue(0);
		mocks.favorites.mockResolvedValue(0);
		mocks.untagged.mockResolvedValue(0);
		mocks.folders.mockResolvedValue([]);
		const { container } = mount({ after: '2026-01-01' });
		const date =
			container.querySelector<HTMLInputElement>('input[type="date"]');
		expect(date?.getAttribute('aria-label')).toBe('Added after');
		expect(date?.getAttribute('data-slot')).toBe('input');
		expect(date?.getAttribute('class')).toContain('h-8');
		const jump = [...container.querySelectorAll('button')].find(
			(candidate) => candidate.textContent === 'Jump to date'
		);
		const jumpClass = jump?.getAttribute('class') ?? '';
		expect(jumpClass).toContain('h-8');
		expect(jumpClass).not.toContain('h-7');
	});

	it('keeps the date input and Jump to date disabled while a jump runs', () => {
		mocks.items.mockResolvedValue(0);
		mocks.favorites.mockResolvedValue(0);
		mocks.untagged.mockResolvedValue(0);
		mocks.folders.mockResolvedValue([]);
		const { container } = mount({ after: '2026-01-01', jumpPending: true });
		const date =
			container.querySelector<HTMLInputElement>('input[type="date"]');
		expect(date?.disabled).toBe(true);
		const jump = [...container.querySelectorAll('button')].find(
			(candidate) => candidate.textContent === 'Jump to date'
		);
		expect(jump?.hasAttribute('disabled')).toBe(true);
	});
});

describe('InspectorEmptyPanel shortcuts (#59)', () => {
	it('lists exactly the seven real library shortcuts', () => {
		mocks.items.mockResolvedValue(0);
		mocks.favorites.mockResolvedValue(0);
		mocks.untagged.mockResolvedValue(0);
		mocks.folders.mockResolvedValue([]);
		const { container } = mount();
		const section = container.querySelector('section[aria-label="Shortcuts"]');
		expect(section).not.toBeNull();
		expect(section?.querySelectorAll('dt')).toHaveLength(7);
		expect(section?.textContent).toContain('QuickLook');
		expect(section?.textContent).toContain('Space');
		expect(section?.textContent).toContain('Search');
		expect(section?.textContent).toContain('Toggle select');
		expect(section?.textContent).toContain('Move focus');
		expect(section?.textContent).toContain('Row start / end');
		expect(section?.textContent).toContain('Jump rows');
		expect(section?.textContent).toContain('Close / back');
	});
});
