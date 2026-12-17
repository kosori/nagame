// @vitest-environment jsdom
import type * as React from 'react';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { InspectorMode } from '@/lib/inspector';
import { InspectorHost } from './inspector';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type Harness = {
	container: HTMLElement;
	rerender: (props: {
		mode?: InspectorMode;
		open?: boolean;
		onClose?: () => void;
		collapsed?: boolean;
		status?: React.ReactNode;
	}) => void;
	unmount: () => void;
};

let harness: Harness | null = null;

/** Mount an origin button + InspectorHost sheet in jsdom. */
function mountSheet(onClose: () => void): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	const render = (
		mode: InspectorMode,
		open: boolean,
		close: () => void,
		collapsed = false,
		status?: React.ReactNode
	) =>
		act(() => {
			root.render(
				<div>
					<button type='button'>origin tile</button>
					<InspectorHost
						collapsed={collapsed}
						mode={mode}
						onClose={close}
						open={open}
						status={status}
					>
						<button type='button'>child one</button>
						<button type='button'>child two</button>
					</InspectorHost>
				</div>
			);
		});
	render('sheet', false, onClose);
	const origin = container.querySelector('button');
	origin?.focus();
	render('sheet', true, onClose);
	const mounted: Harness = {
		container,
		rerender: ({
			mode = 'sheet',
			open = true,
			onClose: close = onClose,
			collapsed = false,
			status,
		}) => {
			render(mode, open, close, collapsed, status);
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

/** Dispatch a keydown on window inside act(). */
function press(key: string, shiftKey = false): KeyboardEvent {
	const event = new KeyboardEvent('keydown', {
		key,
		shiftKey,
		bubbles: true,
		cancelable: true,
	});
	act(() => {
		window.dispatchEvent(event);
	});
	return event;
}

/** Focusable buttons inside the sheet dialog, in DOM order. */
function sheetButtons(container: HTMLElement): HTMLButtonElement[] {
	const dialog = container.querySelector('[role="dialog"]');
	if (!dialog) {
		return [];
	}
	return [...dialog.querySelectorAll<HTMLButtonElement>('button')];
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	vi.clearAllMocks();
});

describe('InspectorHost sheet Tab trap (#25)', () => {
	it('marks the sheet modal and keeps the backdrop out of the tab order', () => {
		const { container } = mountSheet(vi.fn());
		const dialog = container.querySelector('[role="dialog"]');
		expect(dialog?.getAttribute('aria-modal')).toBe('true');
		const backdrop =
			container.querySelector<HTMLButtonElement>('div.fixed > button');
		expect(backdrop?.tabIndex).toBe(-1);
		// Initial focus lands on the sheet close button (first focusable).
		const [first] = sheetButtons(container);
		expect(document.activeElement).toBe(first);
	});

	it('wraps Tab from the last focusable back to the first', () => {
		const { container } = mountSheet(vi.fn());
		const buttons = sheetButtons(container);
		const first = buttons.at(0);
		const last = buttons.at(-1);
		last?.focus();
		const event = press('Tab');
		expect(event.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(first);
	});

	it('wraps Shift+Tab from the first focusable back to the last', () => {
		const { container } = mountSheet(vi.fn());
		const buttons = sheetButtons(container);
		const first = buttons.at(0);
		const last = buttons.at(-1);
		first?.focus();
		const event = press('Tab', true);
		expect(event.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(last);
	});

	it('closes on Esc and returns focus to the origin on close', () => {
		const onClose = vi.fn();
		const { container, rerender } = mountSheet(onClose);
		const origin = container.querySelector('button');
		press('Escape');
		expect(onClose).toHaveBeenCalledTimes(1);
		rerender({ open: false });
		expect(document.activeElement).toBe(origin);
	});

	it('releases the trap when resized to docked mode (>=1280)', () => {
		const onClose = vi.fn();
		const { container, rerender } = mountSheet(onClose);
		rerender({ mode: 'docked' });
		// Docked aside replaces the sheet: no dialog/backdrop remains.
		expect(container.querySelector('[role="dialog"]')).toBeNull();
		expect(container.querySelector('aside')).not.toBeNull();
		press('Escape');
		expect(onClose).not.toHaveBeenCalled();
		const buttons = [
			...container.querySelectorAll<HTMLButtonElement>('button'),
		];
		const last = buttons.at(-1);
		last?.focus();
		const event = press('Tab');
		expect(event.defaultPrevented).toBe(false);
		expect(document.activeElement).toBe(last);
	});

	it('does not steal focus when onClose identity changes while open', () => {
		const { container, rerender } = mountSheet(vi.fn());
		const buttons = sheetButtons(container);
		const chip = buttons.at(-1);
		chip?.focus();
		expect(document.activeElement).toBe(chip);
		// Gallery recreates onClose on every search change: a fresh
		// callback identity must not re-run the open effect / refocus.
		rerender({ onClose: () => undefined });
		expect(document.activeElement).toBe(chip);
	});

	it('traps the bottom (route) sheet the same way', () => {
		const onClose = vi.fn();
		const { container, rerender } = mountSheet(onClose);
		rerender({ mode: 'route' });
		const dialog = container.querySelector('[role="dialog"]');
		expect(dialog?.getAttribute('aria-modal')).toBe('true');
		const buttons = sheetButtons(container);
		buttons.at(-1)?.focus();
		const event = press('Tab');
		expect(event.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(buttons.at(0));
	});
});

describe('InspectorHost shell status (#59)', () => {
	it('renders jump status in the docked shell before the panels', () => {
		const { container, rerender } = mountSheet(vi.fn());
		rerender({
			mode: 'docked',
			status: <p data-status='jump'>Jumping…</p>,
		});
		const aside = container.querySelector('aside');
		const status = aside?.querySelector('[data-status="jump"]');
		expect(status).not.toBeNull();
		expect(status?.nextElementSibling).not.toBeNull();
	});

	it('renders jump status in the sheet shell so tab switches cannot swallow it', () => {
		const { container, rerender } = mountSheet(vi.fn());
		rerender({
			mode: 'sheet',
			status: <p data-status='jump'>No item on or after that date.</p>,
		});
		const dialog = container.querySelector('[role="dialog"]');
		expect(
			dialog?.querySelector('[data-status="jump"]')?.textContent
		).toContain('No item on or after that date.');
	});
});

describe('InspectorHost docked collapse (#56)', () => {
	it('renders the docked aside at 296px, expanded by default', () => {
		const { container, rerender } = mountSheet(vi.fn());
		rerender({ mode: 'docked' });
		const aside = container.querySelector('aside');
		expect(aside).not.toBeNull();
		expect(aside?.className).toContain('w-[296px]');
		expect(container.textContent).toContain('child one');
	});

	it('renders the right sheet at the same 296px width as the docked pane', () => {
		const { container, rerender } = mountSheet(vi.fn());
		const sheet = container.querySelector('[role="dialog"]');
		expect(sheet?.className).toContain('w-[296px]');
		rerender({ mode: 'route' });
		expect(container.querySelector('[role="dialog"]')?.className).toContain(
			'w-full'
		);
	});

	it('hides only the docked pane when collapsed', () => {
		const { container, rerender } = mountSheet(vi.fn());
		rerender({ mode: 'docked', collapsed: true });
		expect(container.querySelector('aside')).toBeNull();
		expect(container.querySelector('[role="dialog"]')).toBeNull();
		rerender({ mode: 'docked', collapsed: false });
		expect(container.querySelector('aside')).not.toBeNull();
	});

	it('leaves the sheet behaviour alone when collapsed', () => {
		const { container, rerender } = mountSheet(vi.fn());
		rerender({ mode: 'sheet', open: true, collapsed: true });
		expect(container.querySelector('[role="dialog"]')).not.toBeNull();
		rerender({ mode: 'route', open: true, collapsed: true });
		expect(container.querySelector('[role="dialog"]')).not.toBeNull();
	});
});
