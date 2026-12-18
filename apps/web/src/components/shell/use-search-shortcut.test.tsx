// @vitest-environment jsdom
import { act, createRef } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';
import { useSearchShortcut } from './use-search-shortcut';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;
const inputRef = createRef<HTMLInputElement>();

/** Minimal harness: one search input wired to the shortcut hook. */
function Harness() {
	useSearchShortcut(inputRef);
	return <input ref={inputRef} type='search' />;
}

/** Mount an input wired to the `/` shortcut hook. */
function mountSearch(): HTMLInputElement {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);

	act(() => {
		root?.render(<Harness />);
	});
	const input = container.querySelector('input');
	if (!input) {
		throw new Error('no input');
	}
	return input;
}

/** Press one key on the document. */
function press(
	key: string,
	target: EventTarget = document.body
): KeyboardEvent {
	const event = new KeyboardEvent('keydown', {
		bubbles: true,
		cancelable: true,
		key,
	});
	act(() => {
		target.dispatchEvent(event);
	});
	return event;
}

afterEach(() => {
	act(() => {
		root?.unmount();
	});
	container?.remove();
	container = null;
	root = null;
});

describe('useSearchShortcut (#63)', () => {
	it('focuses and selects search on /', () => {
		const input = mountSearch();
		const event = press('/');
		expect(event.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(input);
	});

	it('types / normally inside a form field', () => {
		const input = mountSearch();
		const textarea = document.createElement('textarea');
		document.body.appendChild(textarea);
		const event = press('/', textarea);
		expect(event.defaultPrevented).toBe(false);
		expect(document.activeElement).not.toBe(input);
		textarea.remove();
	});

	it('ignores the shortcut with a modifier', () => {
		const input = mountSearch();
		const event = new KeyboardEvent('keydown', {
			bubbles: true,
			cancelable: true,
			ctrlKey: true,
			key: '/',
		});
		act(() => {
			document.body.dispatchEvent(event);
		});
		expect(event.defaultPrevented).toBe(false);
		expect(document.activeElement).not.toBe(input);
	});
});
