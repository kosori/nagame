// @vitest-environment jsdom
import type { FolderResponse } from '@nagame/api-client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { isImportActive } from '@/lib/import-activity';
import { ImportForm } from './import-form';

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

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;
let client: QueryClient;

/** Let React flush the async batch effects (a macrotask). */
async function flush(): Promise<void> {
	await act(async () => {
		await new Promise((resolve) => {
			setTimeout(resolve, 0);
		});
	});
}

/** Mount the shared import form. */
function mount(
	props: Partial<Parameters<typeof ImportForm>[0]> = {}
): HTMLElement {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	act(() => {
		root?.render(
			<QueryClientProvider client={client}>
				<ImportForm folders={FOLDERS} {...props} />
			</QueryClientProvider>
		);
	});
	return container;
}

/** The Choose files control (a button-styled label for the sr-only input). */
function chooseControl(mounted: HTMLElement): HTMLLabelElement | null {
	return mounted.querySelector<HTMLLabelElement>('label[for="import-files"]');
}

/** Type a FileList-like selection into the file input and fire its change. */
function chooseFiles(mounted: HTMLElement, names: string[]): void {
	const input = mounted.querySelector<HTMLInputElement>('#import-files');
	const files = names.map(
		(name) => new File(['x'.repeat(2048)], name, { type: 'image/png' })
	);
	Object.defineProperty(input, 'files', { configurable: true, value: files });
	act(() => {
		input?.dispatchEvent(new Event('change', { bubbles: true }));
	});
}

/** Click an element inside act(). */
function click(element: Element | null | undefined): void {
	act(() => {
		element?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	});
}

/** A button by its exact text. */
function button(mounted: HTMLElement, name: string): HTMLElement | null {
	return (
		[...mounted.querySelectorAll('button')].find(
			(candidate) => candidate.textContent?.trim() === name
		) ?? null
	);
}

/** The Save-to select. */
function folderSelect(mounted: HTMLElement): HTMLSelectElement | null {
	return mounted.querySelector<HTMLSelectElement>('#import-folder');
}

/** Pick a Save-to option the way a user does. */
function chooseFolder(mounted: HTMLElement, path: string): void {
	const select = folderSelect(mounted);
	act(() => {
		if (select) {
			select.value = path;
			select.dispatchEvent(new Event('change', { bubbles: true }));
		}
	});
}

/** A deferred import result for in-flight assertions. */
function deferredUpload() {
	let resolve: (value: unknown) => void = () => undefined;
	let reject: (reason: unknown) => void = () => undefined;
	const promise = new Promise((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, reject, resolve };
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

describe('ImportForm controls on the shared scale (#70)', () => {
	it('renders Choose files as a button-styled label for the sr-only input', () => {
		const mounted = mount();
		const label = chooseControl(mounted);
		if (!label) {
			throw new Error('expected the Choose files label');
		}
		expect(label.textContent).toBe('Choose files');
		const labelClass = label.getAttribute('class') ?? '';
		expect(labelClass).toContain('bg-background');
		expect(labelClass).toContain('border-border');
		expect(labelClass).not.toContain('border-transparent');
		expect(labelClass).toContain('h-8');
		expect(labelClass).toContain('cursor-pointer');
		const input = label.querySelector<HTMLInputElement>('input#import-files');
		expect(input?.type).toBe('file');
		expect(input?.getAttribute('class')).toContain('sr-only');
	});

	it('renders the Save-to control as a Select wrapper at the footer size', () => {
		const mounted = mount();
		const select = folderSelect(mounted);
		if (!select) {
			throw new Error('expected the Save-to select');
		}
		const wrapper = select.parentElement;
		expect(wrapper?.className).toContain('relative');
		expect(wrapper?.className).toContain('w-[212px]');
		expect(select.getAttribute('class')).toContain('h-9');
		expect(select.getAttribute('class')).toContain('appearance-none');
		expect(wrapper?.querySelector('svg[aria-hidden="true"]')).not.toBeNull();
	});

	it('renders Start import at the 36px footer size, right-aligned', () => {
		const mounted = mount();
		const start = button(mounted, 'Start import');
		expect(start?.getAttribute('class')).toContain('h-9');
		expect(start?.getAttribute('class')).not.toContain('h-8');
		expect(start?.getAttribute('class')).toContain('ml-auto');
	});
});

describe('ImportForm Save-to Folder (#60)', () => {
	it('lists the library root plus every Folder path', () => {
		const mounted = mount();
		const options = [...(folderSelect(mounted)?.options ?? [])].map(
			(option) => option.textContent
		);
		expect(options).toEqual(['Library root', 'Trips', 'Trips/2026']);
	});

	it('labels the Save-to select and keeps it in the muted footer bar', () => {
		const mounted = mount();
		const label = mounted.querySelector<HTMLLabelElement>(
			'label[for="import-folder"]'
		);
		expect(label?.textContent).toBe('Save to');
		const footer = folderSelect(mounted)?.closest('.bg-muted');
		expect(footer?.className).toContain('bg-muted');
		expect(footer?.className).toContain('border-t');
		expect(footer?.contains(button(mounted, 'Start import'))).toBe(true);
	});

	it('sends the picked Folder path with every file of the batch', async () => {
		uploadFileWithProgress.mockResolvedValue({
			new_items: 1,
			duplicates: [],
			errors: [],
		});
		const mounted = mount();
		chooseFiles(mounted, ['a.png', 'b.png']);
		chooseFolder(mounted, 'Trips/2026');
		click(button(mounted, 'Start import'));
		await flush();
		expect(uploadFileWithProgress).toHaveBeenCalledTimes(2);
		for (const [file, options] of uploadFileWithProgress.mock.calls) {
			expect((file as File).name).toMatch(/^[ab]\.png$/u);
			expect(options).toMatchObject({ folder: 'Trips/2026' });
		}
	});

	it('sends no folder for the library root', async () => {
		uploadFileWithProgress.mockResolvedValue({
			new_items: 1,
			duplicates: [],
			errors: [],
		});
		const mounted = mount();
		chooseFiles(mounted, ['a.png']);
		click(button(mounted, 'Start import'));
		await flush();
		expect(uploadFileWithProgress.mock.calls[0]?.[1]).toMatchObject({
			folder: undefined,
		});
	});
});

describe('ImportForm progress (#60)', () => {
	it('shows per-file byte progress and files done over total', async () => {
		const first = deferredUpload();
		const second = deferredUpload();
		uploadFileWithProgress
			.mockReturnValueOnce(first.promise)
			.mockReturnValueOnce(second.promise);
		const mounted = mount();
		chooseFiles(mounted, ['a.png', 'b.png']);
		click(button(mounted, 'Start import'));
		await flush();
		expect(mounted.textContent).toContain('0 of 2 files done');

		const progress = uploadFileWithProgress.mock.calls[0]?.[1] as {
			onProgress: (next: { loaded: number; total: number }) => void;
		};
		act(() => {
			progress.onProgress({ loaded: 512, total: 2048 });
		});
		expect(mounted.textContent).toContain('512 B of 2.0 KB');
		const bar = mounted.querySelector('[role="progressbar"]');
		expect(bar?.getAttribute('aria-valuenow')).toBe('25');

		await act(async () => {
			first.resolve({ new_items: 1, duplicates: [], errors: [] });
			await flush();
		});
		expect(mounted.textContent).toContain('1 of 2 files done');

		await act(async () => {
			second.resolve({ new_items: 1, duplicates: [], errors: [] });
			await flush();
		});
		expect(mounted.textContent).toContain('2 of 2 files done');
	});

	it('keeps the import active until the batch settles', async () => {
		const pending = deferredUpload();
		uploadFileWithProgress.mockReturnValueOnce(pending.promise);
		const mounted = mount();
		chooseFiles(mounted, ['a.png']);
		click(button(mounted, 'Start import'));
		expect(isImportActive()).toBe(true);
		await act(async () => {
			pending.resolve({ new_items: 1, duplicates: [], errors: [] });
			await flush();
		});
		expect(isImportActive()).toBe(false);
	});
});

describe('ImportForm failures (#60)', () => {
	it('lists an invalid Folder path as a per-file failure', async () => {
		const { ImportUploadError } =
			await vi.importActual<typeof import('@/lib/api')>('@/lib/api');
		uploadFileWithProgress.mockRejectedValueOnce(
			new ImportUploadError(400, 'invalid_folder')
		);
		const onSettled = vi.fn();
		const mounted = mount({ onSettled });
		chooseFiles(mounted, ['a.png']);
		click(button(mounted, 'Start import'));
		await flush();
		expect(mounted.textContent).toContain('Per-file failures');
		expect(mounted.textContent).toContain('Invalid folder path');
		expect(onSettled).toHaveBeenCalledWith({ failed: 1, total: 1 });
	});

	it('reports a clean batch as settled without failures', async () => {
		uploadFileWithProgress.mockResolvedValue({
			new_items: 2,
			duplicates: [],
			errors: [],
		});
		const onSettled = vi.fn();
		const mounted = mount({ onSettled });
		chooseFiles(mounted, ['a.png']);
		click(button(mounted, 'Start import'));
		await flush();
		expect(onSettled).toHaveBeenCalledWith({ failed: 0, total: 1 });
		expect(mounted.textContent).not.toContain('Per-file failures');
	});
});
