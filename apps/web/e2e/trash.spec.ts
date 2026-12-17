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

type ZipEntry = { name: string; data: Buffer };

/** Minimal stored (uncompressed) zip: enough to seed a full trash page. */
function zipStored(entries: ZipEntry[]): Buffer {
	const local: Buffer[] = [];
	const central: Buffer[] = [];
	let offset = 0;
	for (const entry of entries) {
		const name = Buffer.from(entry.name, 'utf8');
		const crc = crc32(entry.data);
		const header = Buffer.alloc(30);
		header.writeUInt32LE(0x04_03_4b_50, 0);
		header.writeUInt16LE(20, 4);
		header.writeUInt32LE(crc, 14);
		header.writeUInt32LE(entry.data.length, 18);
		header.writeUInt32LE(entry.data.length, 22);
		header.writeUInt16LE(name.length, 26);
		local.push(header, name, entry.data);
		const directory = Buffer.alloc(46);
		directory.writeUInt32LE(0x02_01_4b_50, 0);
		directory.writeUInt16LE(20, 4);
		directory.writeUInt16LE(20, 6);
		directory.writeUInt32LE(crc, 16);
		directory.writeUInt32LE(entry.data.length, 20);
		directory.writeUInt32LE(entry.data.length, 24);
		directory.writeUInt16LE(name.length, 28);
		directory.writeUInt32LE(offset, 42);
		central.push(directory, name);
		offset += header.length + name.length + entry.data.length;
	}
	const directory = Buffer.concat(central);
	const eocd = Buffer.alloc(22);
	eocd.writeUInt32LE(0x06_05_4b_50, 0);
	eocd.writeUInt16LE(entries.length, 8);
	eocd.writeUInt16LE(entries.length, 10);
	eocd.writeUInt32LE(directory.length, 12);
	eocd.writeUInt32LE(offset, 16);
	return Buffer.concat([...local, directory, eocd]);
}

/** Import a whole zip of uniquely named PNGs and return the new Item ids. */
async function seedZip(
	page: import('@playwright/test').Page,
	csrf: string,
	prefix: string,
	count: number
): Promise<string[]> {
	const entries: ZipEntry[] = Array.from({ length: count }, (_, index) => ({
		name: `${prefix}-${String(index + 1).padStart(2, '0')}.png`,
		// Red 120–174 avoids the other specs' PNG seeds (0–100, 201, 211–213)
		// so content-hash dedupe cannot swallow a member.
		data: solidPng(120 + index),
	}));
	const upload = await page.request.post('/imports/zip', {
		headers: { 'X-CSRF-Token': csrf },
		multipart: {
			file: {
				name: `${prefix}.zip`,
				mimeType: 'application/zip',
				buffer: zipStored(entries),
			},
		},
	});
	if (!upload.ok()) {
		throw new Error(
			`trash zip seed failed (${upload.status()}): ${await upload.text()}`
		);
	}
	const body = (await upload.json()) as {
		items: { item_id?: string }[];
		new_items: number;
	};
	const ids = body.items
		.map((item) => item.item_id)
		.filter((id): id is string => Boolean(id));
	if (body.new_items !== count || ids.length !== count) {
		throw new Error(
			`trash zip seeded ${body.new_items} new / ${ids.length} of ${count} Items`
		);
	}
	return ids;
}

/** Bulk-trash a set of Item ids through the real API. */
async function bulkTrash(
	page: import('@playwright/test').Page,
	csrf: string,
	itemIds: string[]
): Promise<void> {
	const trashed = await page.request.post('/items/bulk-trash', {
		headers: { 'X-CSRF-Token': csrf },
		data: { item_ids: itemIds },
	});
	if (!trashed.ok()) {
		throw new Error(
			`trash seed failed (${trashed.status()}): ${await trashed.text()}`
		);
	}
}

/** CSRF token from the logged-in browser context. */
async function csrfFor(page: import('@playwright/test').Page): Promise<string> {
	await page.goto('/');
	const cookies = await page.context().cookies();
	const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
	if (!csrf) {
		throw new Error('trash seed: no CSRF cookie');
	}
	return csrf;
}

/** Select the first trash tile and restore it from the read-only inspector. */
async function restoreFirstTile(
	page: import('@playwright/test').Page
): Promise<void> {
	await page.locator('[data-gallery-scroller] [data-item-id]').first().click();
	await page
		.getByRole('complementary', { name: 'Properties' })
		.getByRole('button', { name: 'Restore' })
		.click();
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

test('trash query: filter, reload, sort and pagination (#63)', async ({
	page,
}) => {
	test.setTimeout(120_000);
	await page.setViewportSize({ width: 1440, height: 900 });
	const csrf = await csrfFor(page);

	// 55 Items: one full trash page plus a five-Item last page.
	const prefix = 'trash-page';
	const ids = await seedZip(page, csrf, prefix, 55);
	await bulkTrash(page, csrf, ids);

	await page.goto('/trash');
	await expect(page.getByText('Showing 1–50 of 55')).toBeVisible();
	await expect(page.getByRole('button', { name: 'Previous' })).toBeDisabled();

	// Pagination: page 2 keeps offset local, the page falls back at the end.
	await page.getByRole('button', { name: 'Next' }).click();
	await expect(page.getByText('Showing 51–55 of 55')).toBeVisible();
	await expect(page.getByRole('button', { name: 'Next' })).toBeDisabled();

	// Sort: a trash sort pushes history and resets the offset to page 1.
	await page.getByRole('button', { name: 'Sort, Newest trashed' }).click();
	await page.getByRole('radio', { name: 'Title Z–A' }).click();
	await expect(page).toHaveURL(/sort=title_desc/u);
	await expect(page.getByText('Showing 1–50 of 55')).toBeVisible();

	// Search: debounced and URL-backed, surviving a full reload.
	await page.getByLabel('Search items').fill(`${prefix}-01`);
	await expect(page).toHaveURL(/q=trash-page-01/u);
	await expect(page.getByText('Showing 1–1 of 1')).toBeVisible();
	await page.reload();
	await expect(page).toHaveURL(/q=trash-page-01/u);
	await expect(page.getByText('Showing 1–1 of 1')).toBeVisible();
	await expect(
		page.getByRole('button', { name: `${prefix}-01` })
	).toBeVisible();

	// Filter: trash-scoped facets join the URL, and the whole query survives a
	// reload (q + sort + type all still active).
	await page.getByRole('button', { name: /^Filter/u }).click();
	await page.getByRole('button', { name: 'Images 1' }).click();
	await expect(page).toHaveURL(/type=image/u);
	await page.reload();
	await expect(page).toHaveURL(/q=trash-page-01/u);
	await expect(page).toHaveURL(/sort=title_desc/u);
	await expect(page).toHaveURL(/type=image/u);
	await expect(
		page.getByRole('button', { name: 'Filter, 2 active' })
	).toBeVisible();
	await expect(
		page.getByRole('button', { name: `${prefix}-01` })
	).toBeVisible();

	// Zero matches is its own state, not an empty trash.
	await page.getByLabel('Search items').fill('no-such-trash-item');
	await expect(page.getByRole('heading', { name: 'No matches' })).toBeVisible();
	await expect(
		page.getByText(/Nothing matches all of these filters/u)
	).toBeVisible();
	await expect(page.getByRole('button', { name: 'Empty trash' })).toBeEnabled();
	await page.getByRole('button', { name: 'Drop all filters' }).click();
	await expect(page.getByText('Showing 1–50 of 55')).toBeVisible();

	// Restore the whole last page: every restore shrinks the total, and the
	// final one clamps the offset back to the last real page.
	await page.getByRole('button', { name: 'Next' }).click();
	await expect(page.getByText('Showing 51–55 of 55')).toBeVisible();
	await restoreFirstTile(page);
	await expect(page.getByText('Showing 51–54 of 54')).toBeVisible();
	await restoreFirstTile(page);
	await expect(page.getByText('Showing 51–53 of 53')).toBeVisible();
	await restoreFirstTile(page);
	await expect(page.getByText('Showing 51–52 of 52')).toBeVisible();
	await restoreFirstTile(page);
	await expect(page.getByText('Showing 51–51 of 51')).toBeVisible();
	// The fifth restore leaves exactly 50: offset 50 no longer exists and
	// falls back to page 1.
	await restoreFirstTile(page);
	await expect(page.getByText('Showing 1–50 of 50')).toBeVisible();
	await expect(page.getByRole('button', { name: 'Previous' })).toBeDisabled();

	// Leave an empty trash for the next spec: it asserts exact totals.
	const emptied = await page.request.post('/trash/empty', {
		headers: { 'X-CSRF-Token': csrf },
		data: { confirm: 'empty' },
	});
	expect(emptied.ok()).toBe(true);
});

test('trash query: restore under a filter and a deleted Folder bookmark (#63)', async ({
	page,
}) => {
	test.setTimeout(120_000);
	await page.setViewportSize({ width: 1440, height: 900 });
	const csrf = await csrfFor(page);

	const folderResponse = await page.request.post('/folders', {
		headers: { 'X-CSRF-Token': csrf },
		data: { name: 'trash-bookmark', parent_id: null },
	});
	if (!folderResponse.ok()) {
		throw new Error(
			`trash folder seed failed (${folderResponse.status()}): ${await folderResponse.text()}`
		);
	}
	const folder = (await folderResponse.json()) as { id: string };

	const ids = [
		await seedItem(page, csrf, 'trash-filter-a', 230),
		await seedItem(page, csrf, 'trash-filter-b', 231),
		await seedItem(page, csrf, 'trash-filter-c', 232),
	];
	// File one Item, then delete the Folder: the bookmark below points at an
	// id that no longer exists.
	await page.request.patch(`/items/${ids[0]}`, {
		headers: { 'X-CSRF-Token': csrf },
		data: { folder_ids: [folder.id] },
	});
	const deleted = await page.request.delete(`/folders/${folder.id}`, {
		headers: { 'X-CSRF-Token': csrf },
	});
	if (!deleted.ok()) {
		throw new Error(
			`trash folder delete failed (${deleted.status()}): ${await deleted.text()}`
		);
	}
	await bulkTrash(page, csrf, ids);

	// A Folder parameter for a deleted Folder is cleared, not fatal.
	await page.goto(`/trash?folder=${folder.id}`);
	await expect(page).not.toHaveURL(/folder=/u);
	await expect(page.getByText('Showing 1–3 of 3')).toBeVisible();

	// Restore under an active filter: the row and its page go, the filtered
	// total drops to zero, and the state is no-matches (trash is not empty).
	await page.getByLabel('Search items').fill('trash-filter-b');
	await expect(page.getByText('Showing 1–1 of 1')).toBeVisible();
	await page.getByRole('button', { name: 'trash-filter-b' }).click();
	const pane = page.getByRole('complementary', { name: 'Properties' });
	await pane.getByRole('button', { name: 'Restore' }).click();
	await expect(page.getByRole('heading', { name: 'No matches' })).toBeVisible();
	await expect(
		page.getByRole('heading', { name: 'Trash is empty' })
	).toHaveCount(0);
	await expect(page.getByRole('button', { name: 'Empty trash' })).toBeEnabled();

	// Dropping filters returns the rest of the trash (the restored Item is
	// back in the library, not in trash).
	await page.getByRole('button', { name: 'Drop all filters' }).click();
	await expect(page.getByText('Showing 1–2 of 2')).toBeVisible();
	await expect(
		page.getByRole('button', { name: 'trash-filter-a' })
	).toBeVisible();
	await expect(
		page.getByRole('button', { name: 'trash-filter-c' })
	).toBeVisible();
	await expect(
		page.getByRole('button', { name: 'trash-filter-b' })
	).toHaveCount(0);
});
