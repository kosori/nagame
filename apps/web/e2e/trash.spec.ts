import { crc32, deflateSync } from 'node:zlib';
import { expect, test } from '@playwright/test';

/**
 * Trash gallery shell (#62): seed three Items through the real API,
 * bulk-trash them, then select, restore and empty through the shell.
 * Its own spec because it mutates trash and must not disturb the golden
 * paths' seeded Item.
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

/** Upload one PNG and return its new Item id. */
async function seedItem(
	page: import('@playwright/test').Page,
	csrf: string,
	name: string,
	red: number
): Promise<string> {
	const upload = await page.request.post('/imports/upload', {
		headers: { 'X-CSRF-Token': csrf },
		multipart: {
			file: {
				name: `${name}.png`,
				mimeType: 'image/png',
				buffer: solidPng(red),
			},
		},
	});
	if (!upload.ok()) {
		throw new Error(
			`trash seed upload failed (${upload.status()}): ${await upload.text()}`
		);
	}
	const body = (await upload.json()) as {
		items: { item_id?: string }[];
		new_items: number;
	};
	const itemId = body.items[0]?.item_id;
	if (body.new_items < 1 || !itemId) {
		throw new Error(`trash seed created no Item: ${JSON.stringify(body)}`);
	}
	return itemId;
}

test('trash: tiles select, restore focuses, empty dialog types lowercase', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/');
	const cookies = await page.context().cookies();
	const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
	if (!csrf) {
		throw new Error('trash seed: no CSRF cookie');
	}

	const titles = ['trash-e2e-211', 'trash-e2e-212', 'trash-e2e-213'];
	// Uploads share one ingest staging directory, so seed sequentially.
	const itemIds = await titles.reduce<Promise<string[]>>(
		async (previous, title, index) => {
			const ids = await previous;
			ids.push(await seedItem(page, csrf, title, 211 + index));
			return ids;
		},
		Promise.resolve([])
	);
	const trashed = await page.request.post('/items/bulk-trash', {
		headers: { 'X-CSRF-Token': csrf },
		data: { item_ids: itemIds },
	});
	if (!trashed.ok()) {
		throw new Error(
			`trash seed failed (${trashed.status()}): ${await trashed.text()}`
		);
	}

	await page.goto('/trash');
	await expect(
		page.getByRole('heading', { name: 'Trash', level: 1 })
	).toBeVisible();
	await expect(page.getByRole('button', { name: 'Import' })).toHaveCount(0);

	// Trash tiles are buttons, never links or images.
	const gallery = page.locator('[data-gallery-scroller]');
	await Promise.all(
		titles.map((title) =>
			expect(page.getByRole('button', { name: title })).toBeVisible()
		)
	);
	await expect(gallery.locator('a')).toHaveCount(0);
	await expect(gallery.locator('img')).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Empty trash' })).toBeEnabled();
	await expect(page.getByText('Showing 1–3 of 3')).toBeVisible();
	await expect(page.getByRole('button', { name: 'Previous' })).toBeDisabled();
	await expect(page.getByRole('button', { name: 'Next' })).toBeDisabled();

	// Space on a focused tile must not open QuickLook.
	const first = page.getByRole('button', { name: titles[0] });
	await first.focus();
	await page.keyboard.press(' ');
	await expect(
		page.getByRole('dialog', { name: 'QuickLook preview' })
	).toHaveCount(0);

	// Selecting opens the read-only inspector: no editable form.
	const pane = page.getByRole('complementary', { name: 'Properties' });
	await expect(pane.getByRole('heading', { name: titles[0] })).toBeVisible();
	await expect(pane.getByText('Trashed')).toBeVisible();
	await expect(pane.getByText('Purge after')).toBeVisible();
	await expect(pane.locator('form')).toHaveCount(0);
	await expect(pane.locator('input, textarea, select')).toHaveCount(0);
	await expect(pane.getByRole('button', { name: 'Restore' })).toBeVisible();

	// Restore: row disappears, total shrinks, focus stays in the grid and
	// the polite status announces the restore.
	await pane.getByRole('button', { name: 'Restore' }).click();
	await expect(page.getByText('Showing 1–2 of 2')).toBeVisible();
	await expect(page.locator('p[role="status"]')).toHaveText(
		`Restored ${titles[0]} to the library`
	);
	await expect(page.getByRole('button', { name: titles[0] })).toHaveCount(0);
	await expect(gallery.locator('[data-item-id]:focus')).toHaveCount(1);

	// Uppercase is rejected on submit and the error stays inside the dialog.
	await page.getByRole('button', { name: 'Empty trash' }).click();
	const dialog = page.getByRole('dialog', { name: 'Empty trash now' });
	await expect(dialog).toBeVisible();
	await dialog.locator('#empty-trash-confirm').fill('EMPTY');
	await dialog.getByRole('button', { name: 'Empty trash permanently' }).click();
	await expect(dialog.getByRole('alert')).toContainText('Type "empty" exactly');
	await expect(dialog).toBeVisible();
	await expect(page.getByText('Showing 1–2 of 2')).toBeVisible();

	// Lowercase submits, closes, empties and lands focus on the heading.
	await dialog.locator('#empty-trash-confirm').fill('empty');
	await dialog.getByRole('button', { name: 'Empty trash permanently' }).click();
	await expect(dialog).toHaveCount(0);
	const emptyHeading = page.getByRole('heading', { name: 'Trash is empty' });
	await expect(emptyHeading).toBeVisible();
	await expect(emptyHeading).toContainText('Trash is empty');
	await expect(
		page.getByText(
			'Items you move to trash stay here for 30 days, then are permanently deleted.'
		)
	).toBeVisible();
	await expect(emptyHeading).toBeFocused();
	await expect(
		page.getByRole('button', { name: 'Empty trash' })
	).toBeDisabled();
});
