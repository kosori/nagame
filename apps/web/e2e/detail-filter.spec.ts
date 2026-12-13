import { crc32, deflateSync } from 'node:zlib';
import { expect, test } from '@playwright/test';

/**
 * Detail Filter tab (#37) at sheet width: gallery tile -> detail ->
 * Filter sheet -> apply a tag facet -> filtered gallery -> Back ->
 * the same detail Item renders again. Its own spec (like
 * jump-to-date.spec.ts) because it seeds + tags its own Item; the
 * 1024px viewport exercises the <1280 InspectorHost sheet + its trap.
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

test('detail Filter: apply tag facet -> filtered gallery -> Back -> detail', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1024, height: 800 });
	await page.goto('/');

	const cookies = await page.context().cookies();
	const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
	if (!csrf) {
		throw new Error('detail-filter seed: no CSRF cookie');
	}
	const upload = await page.request.post('/imports/upload', {
		headers: { 'X-CSRF-Token': csrf },
		multipart: {
			file: {
				name: 'detail-filter-e2e.png',
				mimeType: 'image/png',
				buffer: solidPng(201),
			},
		},
	});
	if (!upload.ok()) {
		throw new Error(
			`detail-filter seed upload failed (${upload.status()}): ${await upload.text()}`
		);
	}

	// Tag the seeded Item from its detail Properties (sheet at 1024px).
	await page.goto('/?q=detail-filter-e2e');
	const tile = page.getByRole('link', { name: 'detail-filter-e2e' });
	await expect(tile).toBeVisible();
	await tile.focus();
	await page.keyboard.press('Enter');
	await expect(
		page.getByRole('heading', { name: 'detail-filter-e2e' })
	).toBeVisible();
	await page.getByRole('button', { name: 'Properties' }).click();
	const tagInput = page.getByPlaceholder('Add a tag, then Enter');
	await tagInput.fill('e2e-detail-filter');
	await tagInput.press('Enter');
	await page.getByRole('button', { name: 'Save' }).click();
	await expect(
		page.getByRole('button', { name: 'Remove tag e2e-detail-filter' })
	).toBeVisible();

	// Fresh visit so facet counts include the new tag; the tile click
	// carries the gallery search (?q=...) into the detail Filter tab.
	await page.goto('/?q=detail-filter-e2e');
	const freshTile = page.getByRole('link', { name: 'detail-filter-e2e' });
	await expect(freshTile).toBeVisible();
	await freshTile.focus();
	await page.keyboard.press('Enter');
	await expect(
		page.getByRole('heading', { name: 'detail-filter-e2e' })
	).toBeVisible();
	await page.getByRole('button', { name: 'Properties' }).click();
	await page.getByRole('tab', { name: 'Filter' }).click();
	await page.getByRole('button', { name: /e2e-detail-filter/u }).click();

	// Facet apply leaves detail for the filtered gallery (push).
	await expect(page).toHaveURL(/tags=e2e-detail-filter/u);
	await expect(
		page.getByRole('link', { name: 'detail-filter-e2e' })
	).toBeVisible();

	// Browser Back returns to the same detail Item.
	await page.goBack();
	await expect(page).toHaveURL(/\/items\//u);
	await expect(
		page.getByRole('heading', { name: 'detail-filter-e2e' })
	).toBeVisible();
});
