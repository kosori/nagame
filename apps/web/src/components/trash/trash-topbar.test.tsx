// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { TrashTopbar } from './trash-topbar';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type TopbarProps = Parameters<typeof TrashTopbar>[0];

type Harness = {
	container: HTMLElement;
	rerender: (props: Partial<TopbarProps>) => void;
	unmount: () => void;
};

let harness: Harness | null = null;

const DEFAULTS: TopbarProps = {
	collapsedSidebar: false,
	emptyDisabled: false,
	inspectorCollapsed: false,
	inspectorMode: 'docked',
	inspectorOpen: true,
	onEmptyTrash: vi.fn(),
	onToggleInspector: vi.fn(),
	onToggleSidebar: vi.fn(),
};

/** Mount the trash topbar with injectable handlers. */
function mount(overrides: Partial<TopbarProps> = {}): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	const render = (props: TopbarProps) =>
		act(() => {
			root.render(<TrashTopbar {...props} />);
		});
	let current: TopbarProps = { ...DEFAULTS, ...overrides };
	render(current);
	const mounted: Harness = {
		container,
		rerender: (next) => {
			current = { ...current, ...next };
			render(current);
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

/** Button/link with the given accessible name. */
function byName(container: HTMLElement, name: string): HTMLElement | null {
	return (
		[...container.querySelectorAll<HTMLElement>('button, a')].find(
			(candidate) =>
				candidate.getAttribute('aria-label') === name ||
				candidate.textContent?.trim() === name
		) ?? null
	);
}

/** Click inside act(). */
function click(element: Element | null | undefined): void {
	act(() => {
		element?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	});
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.clearAllMocks();
});

describe('TrashTopbar (#62)', () => {
	it('titles the page Trash and offers no Import or search', () => {
		const { container } = mount();
		expect(container.querySelector('h1')?.textContent).toBe('Trash');
		expect(byName(container, 'Import')).toBeNull();
		expect(container.querySelector('input')).toBeNull();
	});

	it('gates the single Empty trash trigger on the preview total', () => {
		const onEmptyTrash = vi.fn();
		const { container, rerender } = mount({
			emptyDisabled: true,
			onEmptyTrash,
		});
		const trigger = byName(container, 'Empty trash');
		expect((trigger as HTMLButtonElement | null)?.disabled).toBe(true);
		click(trigger);
		expect(onEmptyTrash).not.toHaveBeenCalled();

		rerender({ emptyDisabled: false });
		const enabled = byName(container, 'Empty trash');
		expect((enabled as HTMLButtonElement | null)?.disabled).toBe(false);
		click(enabled);
		expect(onEmptyTrash).toHaveBeenCalledOnce();
	});

	it('toggles the sidebar and the inspector with honest labels', () => {
		const onToggleSidebar = vi.fn();
		const onToggleInspector = vi.fn();
		const { container, rerender } = mount({
			onToggleInspector,
			onToggleSidebar,
		});
		click(byName(container, 'Collapse sidebar'));
		expect(onToggleSidebar).toHaveBeenCalledOnce();
		click(byName(container, 'Hide inspector'));
		expect(onToggleInspector).toHaveBeenCalledOnce();

		rerender({ inspectorCollapsed: true });
		expect(byName(container, 'Show inspector')).not.toBeNull();

		rerender({ inspectorMode: 'sheet' });
		expect(byName(container, 'Open inspector')).not.toBeNull();
	});
});
