// @vitest-environment jsdom
import type { FolderResponse } from '@nagame/api-client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, useCallback, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ImportDialog } from './import-dialog';

const uploadFileWithProgress = vi.fn();

vi.mock('@/lib/api', async (importOriginal) => {
	const actual = await importOriginal<typeof import('@/lib/api')>();
	return {
		...actual,
		uploadFileWithProgress: (...args: unknown[]) =>
			uploadFileWithProgress(...args),
	};
});

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const FOLDERS = [
	{ id: 'f1', name: 'Trips', path: 'Trips' },
	{ id: 'f2', name: '2026', path: 'Trips/2026' },
] as FolderResponse[];

/** Controlled host: closing the dialog must actually unmount it. */
function Harness() {
	const [open, setOpen] = useState(true);
	const onChange = useCallback((next: boolean) => {
		onOpenChange(next);
		setOpen(next);
	}, []);
	return <ImportDialog folders={FOLDERS} onOpenChange={onChange} open={open} />;
}

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;
let client: QueryClient;
let onOpenChange: (open: boolean) => void;

/** Let Base UI and React flush their async effects (a macrotask). */
async function flush(): Promise<void> {
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 0);
		});
	});
}

/** Mount a state-owning host for the controlled dialog. */
function mount(): HTMLElement {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	onOpenChange = vi.fn();
	act(() => {
		root?.render(
			<QueryClientProvider client={client}>
				<Harness />
			</QueryClientProvider>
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

/** Type a FileList-like selection into the file input and fire its change. */
function chooseFiles(names: string[]): void {
	const input = document.querySelector<HTMLInputElement>('#import-files');
	Object.defineProperty(input, 'files', {
		configurable: true,
		value: names.map(
			(name) => new File(['x'.repeat(2048)], name, { type: 'image/png' })
		),
	});
	act(() => {
		input?.dispatchEvent(new Event('change', { bubbles: true }));
	});
}

/** A button by its exact text (the form lives in the dialog portal). */
function button(name: string): HTMLElement | null {
	return (
		[...document.querySelectorAll('button')].find(
			(candidate) => candidate.textContent?.trim() === name
		) ?? null
	);
}

beforeEach(() => {
	uploadFileWithProgress.mockReset();
	client = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
});

afterEach(() => {
	act(() => {
		root?.unmount();
	});
	container?.remove();
	container = null;
	root = null;
});

describe('ImportDialog (#60)', () => {
	it('opens the shared form with the Save-to Folder paths', async () => {
		mount();
		await flush();
		const dialog = popup();
		expect(dialog).not.toBeNull();
		const labelledBy = dialog?.getAttribute('aria-labelledby') ?? '';
		expect(document.querySelector(`[id="${labelledBy}"]`)?.textContent).toBe(
			'Import'
		);
		expect(
			[...(dialog?.querySelectorAll('h2') ?? [])].at(-1)?.textContent
		).toBe('Import files');
		expect(dialog?.querySelector('#import-files')).not.toBeNull();
		const options = [...(dialog?.querySelectorAll('option') ?? [])].map(
			(option) => option.textContent
		);
		expect(options).toEqual(['Library root', 'Trips', 'Trips/2026']);
	});

	it('separates the Save-to footer bar with its label and primary action', async () => {
		mount();
		await flush();
		const dialog = popup();
		const select = dialog?.querySelector('#import-folder');
		const footer = select?.closest('.bg-muted');
		expect(footer?.className).toContain('bg-muted');
		expect(footer?.className).toContain('border-t');
		const label = document.querySelector<HTMLLabelElement>(
			'label[for="import-folder"]'
		);
		expect(label?.textContent).toBe('Save to');
		expect(footer?.contains(label)).toBe(true);
		const start = button('Start import');
		expect(footer?.contains(start)).toBe(true);
		expect(start?.className).toContain('ml-auto');
	});

	it('invalidates the library and closes after a clean batch', async () => {
		uploadFileWithProgress.mockResolvedValue({
			new_items: 1,
			duplicates: [],
			errors: [],
		});
		const invalidate = vi.spyOn(client, 'invalidateQueries');
		mount();
		await flush();
		chooseFiles(['a.png']);
		click(button('Start import'));
		await flush();
		expect(invalidate).toHaveBeenCalled();
		expect(onOpenChange).toHaveBeenCalledWith(false);
		expect(popup()).toBeNull();
	});

	it('stays open with the failure list when a file fails', async () => {
		const { ImportUploadError } =
			await vi.importActual<typeof import('@/lib/api')>('@/lib/api');
		uploadFileWithProgress.mockRejectedValue(
			new ImportUploadError(400, 'invalid_folder')
		);
		mount();
		await flush();
		chooseFiles(['a.png']);
		click(button('Start import'));
		await flush();
		expect(onOpenChange).not.toHaveBeenCalled();
		expect(popup()).not.toBeNull();
		expect(popup()?.textContent).toContain('Invalid folder path');
	});

	it('closes from its Close button', async () => {
		mount();
		await flush();
		const close = popup()?.querySelector<HTMLElement>(
			'[aria-label="Close import dialog"]'
		);
		click(close);
		await flush();
		expect(onOpenChange).toHaveBeenCalledWith(false);
		expect(popup()).toBeNull();
	});
});
