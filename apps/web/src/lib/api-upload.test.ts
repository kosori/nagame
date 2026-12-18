// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ImportUploadError, uploadFileWithProgress } from './api';

/** Minimal XMLHttpRequest stand-in: records the request, replayable events. */
class FakeXhr {
	static last: FakeXhr | null = null;
	readonly upload: {
		onprogress: ((event: ProgressEvent) => void) | null;
	} = { onprogress: null };
	onload: (() => void) | null = null;
	onerror: (() => void) | null = null;
	status = 0;
	responseText = '';
	readonly requestHeaders = new Map<string, string>();
	readonly sent: FormData[] = [];
	private readonly methodUrl: string[] = [];

	constructor() {
		FakeXhr.last = this;
	}

	open(method: string, url: string): void {
		this.methodUrl.push(method, url);
	}

	setRequestHeader(name: string, value: string): void {
		this.requestHeaders.set(name, value);
	}

	send(body: FormData): void {
		this.sent.push(body);
	}

	/** Replay an upload progress event as the browser would. */
	emitProgress(loaded: number, total: number): void {
		this.upload.onprogress?.({
			lengthComputable: true,
			loaded,
			total,
		} as ProgressEvent);
	}

	/** Replay a completed response. */
	respond(status: number, body: unknown): void {
		this.status = status;
		this.responseText = typeof body === 'string' ? body : JSON.stringify(body);
		this.onload?.();
	}

	get method(): string | undefined {
		return this.methodUrl[0];
	}

	get url(): string | undefined {
		return this.methodUrl[1];
	}
}

/** Install the XHR stub for one test. */
function stubXhr(): void {
	FakeXhr.last = null;
	vi.stubGlobal('XMLHttpRequest', FakeXhr);
}

/** One uploadable file. */
function sampleFile(): File {
	return new File(['bytes'], 'beach.png', { type: 'image/png' });
}

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

describe('uploadFileWithProgress (#60)', () => {
	it('sends the chosen Folder path as a form field, not an id', async () => {
		stubXhr();
		const promise = uploadFileWithProgress(sampleFile(), {
			endpoint: '/imports/upload',
			folder: 'Trips/2026',
		});
		const xhr = FakeXhr.last as FakeXhr;
		expect(xhr.method).toBe('POST');
		expect(xhr.url).toBe('/imports/upload');
		const form = xhr.sent[0] as FormData;
		expect(form.get('folder')).toBe('Trips/2026');
		expect(form.get('file')).toBeInstanceOf(File);
		xhr.respond(201, { new_items: 1, duplicates: [], errors: [] });
		await expect(promise).resolves.toMatchObject({ new_items: 1 });
	});

	it('omits the folder field for the library root', async () => {
		stubXhr();
		const promise = uploadFileWithProgress(sampleFile(), {
			endpoint: '/imports/zip',
		});
		const xhr = FakeXhr.last as FakeXhr;
		expect((xhr.sent[0] as FormData).has('folder')).toBe(false);
		xhr.respond(201, { new_items: 1, duplicates: [], errors: [] });
		await promise;
	});

	it('reports upload byte progress', async () => {
		stubXhr();
		const onProgress = vi.fn();
		const promise = uploadFileWithProgress(sampleFile(), {
			endpoint: '/imports/upload',
			onProgress,
		});
		const xhr = FakeXhr.last as FakeXhr;
		xhr.emitProgress(512, 2048);
		expect(onProgress).toHaveBeenCalledWith({ loaded: 512, total: 2048 });
		xhr.respond(201, { new_items: 1, duplicates: [], errors: [] });
		await promise;
	});

	it('surfaces the API error detail for a rejected upload', async () => {
		stubXhr();
		const promise = uploadFileWithProgress(sampleFile(), {
			endpoint: '/imports/upload',
			folder: '../etc',
		});
		const xhr = FakeXhr.last as FakeXhr;
		xhr.respond(400, { detail: 'invalid_folder' });
		const error = await promise.catch((reason: unknown) => reason);
		expect(error).toBeInstanceOf(ImportUploadError);
		expect((error as ImportUploadError).status).toBe(400);
		expect((error as ImportUploadError).detail).toBe('invalid_folder');
	});

	it('sends the CSRF double-submit header', async () => {
		stubXhr();
		// biome-ignore lint/suspicious/noDocumentCookie: jsdom fixture for the CSRF cookie read
		document.cookie = 'nagame_csrf=token-123';
		const promise = uploadFileWithProgress(sampleFile(), {
			endpoint: '/imports/upload',
		});
		const xhr = FakeXhr.last as FakeXhr;
		expect(xhr.requestHeaders.get('X-CSRF-Token')).toBe('token-123');
		xhr.respond(201, { new_items: 1, duplicates: [], errors: [] });
		await promise;
	});
});
