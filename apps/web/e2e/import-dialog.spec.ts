import { crc32, deflateSync } from 'node:zlib';
import type { Page } from '@playwright/test';
import { expect, test } from '@playwright/test';

/**
 * Import dialog (#60) at the browser seam: the topbar Import button opens
 * the shared form, uploads land in the library root without a Save-to
 * Folder and inside the chosen Folder with one. Its own spec because it
 * seeds and files Items the golden paths deliberately do not touch.
 */

/** One PNG chunk: length + type + data + CRC (node:zlib crc32). */
function pngChunk(type: string, data: Buffer): Buffer {
	const length = Buffer.alloc(4);
	length.writeUInt32BE(data.length);
	const body = Buffer.concat([Buffer.from(type, 'ascii'), data]);
	const crc = Buffer.alloc(4);
	crc.writeUInt32BE(crc32(body));
	return Buffer.concat([length, body, crc]);
}

/** A distinct valid 1x1 RGB PNG per red-channel value (unique bytes = unique Items). */
function solidPng(red: number): Buffer {
	const ihdr = Buffer.alloc(13);
	ihdr.writeUInt32BE(1, 0);
	ihdr.writeUInt32BE(1, 4);
	ihdr[8] = 8;
	ihdr[9] = 2;
	const scanline = Buffer.from([0, red, 128, 64]);
	return Buffer.concat([
		Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
		pngChunk('IHDR', ihdr),
		pngChunk('IDAT', deflateSync(scanline)),
		pngChunk('IEND', Buffer.alloc(0)),
	]);
}

/** CSRF token from the logged-in browser context. */
async function csrfFor(page: Page): Promise<string> {
	await page.goto('/');
	const cookies = await page.context().cookies();
	const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
	if (!csrf) {
		throw new Error('import dialog seed: no CSRF cookie');
	}
	return csrf;
}

/** The uploaded Item's folder memberships, resolved by unique title. */
async function folderIdsOf(page: Page, title: string): Promise<string[]> {
	const response = await page.request.post('/search', {
		data: {
			query: {
				schema_version: 1,
				scope: { kind: 'library' },
				all: [{ field: 'keyword', op: 'contains', value: title }],
				any: [],
				none: [],
			},
			limit: 5,
			cursor: null,
			sort: 'created_desc',
		},
	});
	if (!response.ok()) {
		throw new Error(`import dialog lookup failed (${response.status()})`);
	}
	const body = (await response.json()) as {
		items: { title: string; folder_ids: string[] }[];
	};
	const item = body.items.find((entry) => entry.title === title);
	if (!item) {
		throw new Error(`import dialog: Item ${title} not found`);
	}
	return item.folder_ids;
}

/** Upload one file through the topbar Import dialog; resolves when it closes. */
async function importThroughDialog(
	page: Page,
	title: string,
	red: number,
	folderPath: string | null
): Promise<void> {
	await page.getByRole('button', { name: 'Import', exact: true }).click();
	const dialog = page.getByRole('dialog', { name: 'Import files' });
	await expect(dialog).toBeVisible();
	await dialog.locator('#import-files').setInputFiles({
		buffer: solidPng(red),
		mimeType: 'image/png',
		name: `${title}.png`,
	});
	if (folderPath) {
		await dialog.locator('#import-folder').selectOption(folderPath);
	}
	await dialog.getByRole('button', { name: 'Start import' }).click();
	await expect(dialog).toBeHidden({ timeout: 15_000 });
}

test('import dialog: topbar Import files into the root and into a Folder', async ({
	page,
}) => {
	test.setTimeout(60_000);
	await page.setViewportSize({ width: 1440, height: 900 });
	const csrf = await csrfFor(page);

	const folderResponse = await page.request.post('/folders', {
		headers: { 'X-CSRF-Token': csrf },
		data: { name: 'import-dialog-e2e', parent_id: null },
	});
	if (!folderResponse.ok()) {
		throw new Error(
			`import dialog folder seed failed (${folderResponse.status()}): ${await folderResponse.text()}`
		);
	}
	const folder = (await folderResponse.json()) as { id: string; path: string };

	await page.goto('/');
	await importThroughDialog(page, 'import-dialog-root', 185, null);
	expect(await folderIdsOf(page, 'import-dialog-root')).toEqual([]);

	await importThroughDialog(page, 'import-dialog-filed', 186, folder.path);
	expect(await folderIdsOf(page, 'import-dialog-filed')).toEqual([folder.id]);
});
