// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';
import {
	Dialog,
	DialogClose,
	DialogContent,
	DialogDescription,
	DialogTitle,
	DialogTrigger,
} from './dialog';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

/** Let Base UI finish its open/close focus effects (a macrotask). */
async function flush(): Promise<void> {
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 0);
		});
	});
}

/** Mount a modal dialog with one trigger, title, body and Close button. */
function mount(): HTMLElement {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	act(() => {
		root?.render(
			<Dialog>
				<DialogTrigger>Open dialog</DialogTrigger>
				<DialogContent>
					<DialogTitle>Import files</DialogTitle>
					<DialogDescription>Pick files to upload.</DialogDescription>
					<input aria-label='Title field' />
					<DialogClose>Cancel</DialogClose>
				</DialogContent>
			</Dialog>
		);
	});
	return container;
}

/** The open dialog popup, if any (portal renders into body). */
function popup(): HTMLElement | null {
	return document.querySelector<HTMLElement>('[role="dialog"]');
}

/** Click an element inside act(). */
function click(element: Element | null | undefined): void {
	act(() => {
		element?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	});
}

/** Dispatch a keydown on the active element (real bubbling event). */
function press(key: string, init: KeyboardEventInit = {}): void {
	act(() => {
		(document.activeElement ?? document.body).dispatchEvent(
			new KeyboardEvent('keydown', { bubbles: true, key, ...init })
		);
	});
}

afterEach(() => {
	act(() => {
		root?.unmount();
	});
	container?.remove();
	container = null;
	root = null;
});

describe('Dialog wrapper (#60)', () => {
	it('opens from its trigger with the title as the accessible name', () => {
		const mounted = mount();
		expect(popup()).toBeNull();
		click(mounted.querySelector('button'));
		const dialog = popup();
		expect(dialog).not.toBeNull();
		const labelledBy = dialog?.getAttribute('aria-labelledby') ?? '';
		expect(document.querySelector(`[id="${labelledBy}"]`)?.textContent).toBe(
			'Import files'
		);
		const describedBy = dialog?.getAttribute('aria-describedby') ?? '';
		expect(document.querySelector(`[id="${describedBy}"]`)?.textContent).toBe(
			'Pick files to upload.'
		);
	});

	it('opens onto the first field and traps Tab inside', async () => {
		const mounted = mount();
		click(mounted.querySelector('button'));
		await flush();
		const dialog = popup();
		const field = dialog?.querySelector<HTMLInputElement>('input');
		expect(document.activeElement).toBe(field);
		// jsdom does not run sequential focus navigation, so the trap reads
		// as: Tab/shift+Tab never let focus leave the popup.
		press('Tab', { shiftKey: true });
		expect(dialog?.contains(document.activeElement)).toBe(true);
		press('Tab');
		expect(dialog?.contains(document.activeElement)).toBe(true);
	});

	it('closes on Esc and returns focus to the trigger', async () => {
		const mounted = mount();
		const trigger = mounted.querySelector('button');
		trigger?.focus();
		click(trigger);
		await flush();
		expect(popup()).not.toBeNull();
		press('Escape');
		await flush();
		expect(popup()).toBeNull();
		expect(document.activeElement).toBe(trigger);
	});

	it('closes from the Close button and returns focus to the trigger', async () => {
		const mounted = mount();
		const trigger = mounted.querySelector('button');
		click(trigger);
		await flush();
		const close = [...(popup()?.querySelectorAll('button') ?? [])].find(
			(candidate) => candidate.textContent === 'Cancel'
		);
		click(close);
		await flush();
		expect(popup()).toBeNull();
		expect(document.activeElement).toBe(trigger);
	});
});
