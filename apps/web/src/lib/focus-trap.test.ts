// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { focusableWithin, wrapTabWithin } from './focus-trap';

/** Dialog root fixture: tabbables mixed with disabled / tabindex=-1 rows. */
function dialogRoot(): HTMLElement {
	const root = document.createElement('div');
	root.innerHTML = [
		'<button type="button" id="first">first</button>',
		'<button type="button" disabled>disabled</button>',
		'<input id="middle" />',
		'<span tabindex="-1" id="skipped">skipped</span>',
		'<a href="https://example.com" id="last">last</a>',
	].join('');
	document.body.appendChild(root);
	return root;
}

/** KeyboardEvent factory for the wrap handler. */
function tabEvent(shiftKey = false): KeyboardEvent {
	return new KeyboardEvent('keydown', {
		key: 'Tab',
		shiftKey,
		cancelable: true,
	});
}

describe('focusableWithin', () => {
	it('lists tabbable descendants, skipping disabled and tabindex=-1', () => {
		const root = dialogRoot();
		expect(focusableWithin(root).map((el) => el.id)).toEqual([
			'first',
			'middle',
			'last',
		]);
	});
});

describe('wrapTabWithin', () => {
	it('wraps Tab on the last focusable to the first', () => {
		const root = dialogRoot();
		const [first, , last] = focusableWithin(root);
		last?.focus();
		const event = tabEvent();
		wrapTabWithin(event, root);
		expect(event.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(first);
	});

	it('wraps Shift+Tab on the first focusable to the last', () => {
		const root = dialogRoot();
		const [first, , last] = focusableWithin(root);
		first?.focus();
		const event = tabEvent(true);
		wrapTabWithin(event, root);
		expect(event.defaultPrevented).toBe(true);
		expect(document.activeElement).toBe(last);
	});

	it('leaves mid-dialog Tab and non-Tab keys alone', () => {
		const root = dialogRoot();
		const [, middle] = focusableWithin(root);
		middle?.focus();
		const tab = tabEvent();
		wrapTabWithin(tab, root);
		expect(tab.defaultPrevented).toBe(false);
		expect(document.activeElement).toBe(middle);
		const esc = new KeyboardEvent('keydown', { key: 'Escape' });
		wrapTabWithin(esc, root);
		expect(document.activeElement).toBe(middle);
	});

	it('is a no-op without a root or focusables', () => {
		const event = tabEvent();
		expect(() => wrapTabWithin(event, null)).not.toThrow();
		expect(event.defaultPrevented).toBe(false);
		const empty = document.createElement('div');
		document.body.appendChild(empty);
		expect(() => wrapTabWithin(tabEvent(), empty)).not.toThrow();
	});
});
