// @vitest-environment jsdom
import type { TrashPreviewResponse } from '@nagame/api-client';
import { act, useCallback, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { EmptyTrashDialog } from './empty-trash-dialog';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const PREVIEW: TrashPreviewResponse = {
	trashed_count: 3,
	trashed_bytes: 4096,
	eligible_count: 1,
	eligible_bytes: 1024,
};

type DialogProps = Parameters<typeof EmptyTrashDialog>[0];

type Harness = {
	container: HTMLElement;
	unmount: () => void;
};

let harness: Harness | null = null;
let onOpenChange: (open: boolean) => void;

/** Controlled host so a successful submit actually closes the dialog. */
function Host({
	onConfirm,
	preview = PREVIEW,
}: {
	onConfirm: (confirm: string) => Promise<void>;
	preview?: TrashPreviewResponse;
}) {
	const [open, setOpen] = useState(true);
	const onChange = useCallback((next: boolean) => {
		onOpenChange(next);
		setOpen(next);
	}, []);
	return (
		<EmptyTrashDialog
			onConfirm={onConfirm}
			onOpenChange={onChange}
			open={open}
			preview={preview}
		/>
	);
}

/** Let Base UI finish its open/close focus effects (a macrotask). */
async function flush(): Promise<void> {
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 0);
		});
	});
}

/** Mount the controlled dialog with a fake confirm handler. */
function mount(overrides: Partial<DialogProps> = {}): Harness {
	const onConfirm = overrides.onConfirm ?? (async () => undefined);
	containerSetup();
	act(() => {
		root?.render(
			<Host onConfirm={onConfirm} preview={overrides.preview ?? PREVIEW} />
		);
	});
	const mounted: Harness = {
		container: container as HTMLElement,
		unmount: () => {
			act(() => {
				root?.unmount();
			});
			container?.remove();
			container = null;
			root = null;
		},
	};
	harness = mounted;
	return mounted;
}

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

/** Fresh body-level container (Base UI portals the popup into body). */
function containerSetup(): void {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
}

/** The open dialog popup, if any. */
function popup(): HTMLElement | null {
	return document.querySelector<HTMLElement>('[role="dialog"]');
}

/** The typed-confirmation field inside the popup. */
function confirmField(): HTMLInputElement {
	return document.querySelector<HTMLInputElement>(
		'#empty-trash-confirm'
	) as HTMLInputElement;
}

/** The dialog submit button. */
function submitButton(): HTMLButtonElement | null {
	return (
		popup()?.querySelector<HTMLButtonElement>('button[type="submit"]') ?? null
	);
}

/** Type into a controlled input inside act(). */
function type(value: string): void {
	const field = confirmField();
	act(() => {
		const setter = Object.getOwnPropertyDescriptor(
			HTMLInputElement.prototype,
			'value'
		)?.set;
		setter?.call(field, value);
		field.dispatchEvent(new Event('input', { bubbles: true }));
	});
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
	onOpenChange = vi.fn();
	vi.restoreAllMocks();
});

describe('EmptyTrashDialog controls on the shared scale (#70)', () => {
	it('uses the vendored Input for the confirmation field', () => {
		mount();
		const field = confirmField();
		expect(field.id).toBe('empty-trash-confirm');
		expect(field.getAttribute('data-slot')).toBe('input');
		expect(field.getAttribute('placeholder')).toBe('empty');
		expect(field.getAttribute('autocomplete')).toBe('off');
		expect(field.getAttribute('class')).toContain('h-8');
		expect(field.getAttribute('class')).toContain('px-2.5');
	});

	it('gives Cancel and the destructive submit the same footer size', () => {
		mount();
		const cancel = [...(popup()?.querySelectorAll('button') ?? [])].find(
			(candidate) => candidate.textContent === 'Cancel'
		);
		const submit = submitButton();
		expect(cancel?.getAttribute('class')).toContain('border-border');
		expect(cancel?.getAttribute('class')).toContain('h-9');
		expect(submit?.getAttribute('class')).toContain('h-9');
		expect(submit?.getAttribute('class')).toContain('text-destructive');
	});
});

describe('EmptyTrashDialog (#62)', () => {
	it('shows the preview counts inside the dialog', () => {
		const mounted = mount();
		expect(popup()).not.toBeNull();
		expect(mounted.container.ownerDocument.body.textContent).toContain(
			'3 trashed (4.0 KB)'
		);
	});

	it('keeps submit enabled and rejects an uppercase confirmation on submit', async () => {
		const onConfirm = vi.fn(async () => undefined);
		mount({ onConfirm });
		expect(submitButton()?.disabled).toBe(false);
		type('EMPTY');
		click(submitButton());
		await flush();
		expect(onConfirm).not.toHaveBeenCalled();
		expect(popup()?.querySelector('[role="alert"]')?.textContent).toContain(
			'Type "empty" exactly'
		);
		const field = popup()?.querySelector<HTMLInputElement>(
			'#empty-trash-confirm'
		);
		expect(field?.getAttribute('aria-invalid')).toBe('true');
		expect(field?.getAttribute('aria-describedby')).toBe(
			'empty-trash-confirm-error'
		);
		expect(onOpenChange).not.toHaveBeenCalledWith(false);
	});

	it('accepts the exact lowercase token and closes', async () => {
		const onConfirm = vi.fn(async () => undefined);
		mount({ onConfirm });
		type('empty');
		click(submitButton());
		await flush();
		expect(onConfirm).toHaveBeenCalledWith('empty');
		expect(onOpenChange).toHaveBeenCalledWith(false);
	});

	it('keeps the dialog open and the error inside when the API rejects', async () => {
		const onConfirm = vi.fn(() =>
			Promise.reject(new Error('empty trash failed'))
		);
		mount({ onConfirm });
		type('empty');
		click(submitButton());
		await flush();
		expect(popup()?.querySelector('[role="alert"]')?.textContent).toContain(
			'Could not empty trash'
		);
		expect(onOpenChange).not.toHaveBeenCalledWith(false);
	});
});
