import { crc32, deflateSync } from 'node:zlib';
import { expect, test } from '@playwright/test';

/**
 * Library surface states (#61) and the Smart views (#57) at the browser
 * seam: the empty-library Import call to action opens the shared dialog,
 * zero results offers "Drop all filters" with no Import CTA, and Untagged
 * filters the grid, survives a reload and survives a sort change. The
 * classifier itself is table-tested in src/lib/surface-state.test.ts.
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
async function csrfFor(page: import('@playwright/test').Page): Promise<string> {
	await page.goto('/');
	const cookies = await page.context().cookies();
	const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
	if (!csrf) {
		throw new Error('smart view seed: no CSRF cookie');
	}
	return csrf;
}

/** Upload one uniquely named PNG and return its new Item id. */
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
			`smart view seed upload failed (${upload.status()}): ${await upload.text()}`
		);
	}
	const body = (await upload.json()) as {
		items: { item_id?: string }[];
		new_items: number;
	};
	const itemId = body.items[0]?.item_id;
	if (body.new_items < 1 || !itemId) {
		throw new Error(`smart view seed created no Item: ${JSON.stringify(body)}`);
	}
	return itemId;
}

const EMPTY_FACETS = {
	total: 0,
	tags: [],
	types: [],
	extensions: [],
	shapes: [],
	favorite: [],
	folders: [],
	source_domains: [],
};

test('empty library offers Import and opens the dialog', async ({ page }) => {
	// The shared e2e library is seeded; an empty library is the one state
	// that cannot be reached by filtering, so both reads return zero.
	await page.route('**/search**', async (route) => {
		const path = new URL(route.request().url()).pathname;
		if (path === '/search') {
			await route.fulfill({
				json: { items: [], total: 0, next_cursor: null },
			});
			return;
		}
		if (path === '/search/facets') {
			await route.fulfill({ json: EMPTY_FACETS });
			return;
		}
		await route.continue();
	});

	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/');

	const state = page.locator('[data-surface-state="empty-library"]');
	await expect(state).toBeVisible();
	await expect(
		state.getByRole('heading', { name: 'Your library is empty' })
	).toBeVisible();

	const cta = state.getByRole('button', { name: 'Import' });
	await expect(cta).toBeVisible();
	await cta.click();
	await expect(page.getByRole('dialog')).toBeVisible();
	await expect(
		page.getByRole('heading', { name: 'Import files' })
	).toBeVisible();
});

test('zero results offers Drop all filters and no Import CTA', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/?q=zz-no-such-item-zz');

	const state = page.locator('[data-surface-state="zero-results"]');
	await expect(state).toBeVisible();
	await expect(
		state.getByRole('heading', { name: 'No matches' })
	).toBeVisible();
	await expect(
		state.getByRole('button', { name: 'Drop all filters' })
	).toBeVisible();
	await expect(state.getByRole('button', { name: 'Import' })).toHaveCount(0);
});

test('smart view: Untagged filters the grid, survives reload and a sort change', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	const csrf = await csrfFor(page);

	// Two Items share a prefix: one tagged, one untagged.
	const tagged = await seedItem(page, csrf, 'smartview-e2e-tagged', 180);
	const untagged = await seedItem(page, csrf, 'smartview-e2e-untagged', 181);
	const taggedResponse = await page.request.patch(`/items/${tagged}`, {
		headers: { 'X-CSRF-Token': csrf },
		data: { tags: ['smartview-e2e-tag'] },
	});
	if (!taggedResponse.ok()) {
		throw new Error(
			`smart view seed tag failed (${taggedResponse.status()}): ${await taggedResponse.text()}`
		);
	}

	// Both Items match the keyword; Home shows 2.
	await page.goto('/?q=smartview-e2e');
	await expect(page.getByText('2 items', { exact: true })).toBeVisible();
	await expect(
		page.getByRole('link', { name: 'smartview-e2e-tagged' })
	).toBeVisible();

	// Untagged narrows to the untagged Item, in the URL.
	await page
		.getByRole('complementary', { name: 'Library navigation' })
		.getByRole('link', { name: 'Untagged' })
		.click();
	await expect(page).toHaveURL(/view=untagged/u);
	await expect(page).toHaveURL(/q=smartview-e2e/u);
	await expect(page.getByText('1 item', { exact: true })).toBeVisible();
	await expect(
		page.getByRole('link', { name: 'smartview-e2e-untagged' })
	).toBeVisible();
	await expect(
		page.getByRole('link', { name: 'smartview-e2e-tagged' })
	).toHaveCount(0);

	// A reload keeps the Smart view and the filtered grid.
	await page.reload();
	await expect(page).toHaveURL(/view=untagged/u);
	await expect(
		page.getByRole('link', { name: 'smartview-e2e-untagged' })
	).toBeVisible();
	await expect(
		page.getByRole('link', { name: 'smartview-e2e-tagged' })
	).toHaveCount(0);

	// Changing sort keeps the view active.
	await page.getByRole('button', { name: 'Sort, Newest first' }).click();
	await page.getByRole('radio', { name: 'Name' }).click();
	await expect(page).toHaveURL(/sort=title_desc/u);
	await page.getByRole('button', { name: 'Sort, Title Z–A' }).click();
	await page.getByRole('button', { name: 'Ascending' }).click();
	await expect(page).toHaveURL(/sort=title_asc/u);
	await expect(page).toHaveURL(/view=untagged/u);
	await expect(
		page.getByRole('link', { name: 'smartview-e2e-untagged' })
	).toBeVisible();
	await expect(
		page.getByRole('link', { name: 'smartview-e2e-tagged' })
	).toHaveCount(0);
	expect(untagged).not.toBe(tagged);
});
