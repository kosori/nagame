import { crc32, deflateSync } from 'node:zlib';
import { expect, test } from '@playwright/test';

/**
 * True jump-to-date (#36): a >1-page library (page size 100) jump lands
 * the resolved target in the viewport. Placement: its own spec, not
 * golden-paths.spec.ts — that file is exactly the three #15 golden
 * paths, while this seeds 101 Items whose only job is crossing a page
 * boundary, which would slow and couple the golden paths.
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

test('jump-to-date: jump across a page boundary lands the target in the viewport', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/');

	const cookies = await page.context().cookies();
	const csrf = cookies.find((cookie) => cookie.name === 'nagame_csrf')?.value;
	if (!csrf) {
		throw new Error('jump-to-date seed: no CSRF cookie');
	}

	// Seed 101 distinct Items (> one 100-item page), oldest first by upload.
	for (let index = 0; index < 101; index += 1) {
		// biome-ignore lint/performance/noAwaitInLoops: sequential by design — created_at order must follow upload order
		const upload = await page.request.post('/imports/upload', {
			headers: { 'X-CSRF-Token': csrf },
			multipart: {
				file: {
					name: `jump-e2e-${String(index).padStart(3, '0')}.png`,
					mimeType: 'image/png',
					buffer: solidPng(index),
				},
			},
		});
		if (!upload.ok()) {
			throw new Error(
				`jump-e2e seed upload ${index} failed (${upload.status()}): ${await upload.text()}`
			);
		}
	}

	// The resolve the UI will run (same AST + filters, created_asc first):
	// its Title is the expected landing target, tie-safe by construction.
	const resolve = await page.request.post('/search', {
		data: {
			query: {
				schema_version: 1,
				scope: { kind: 'library' },
				all: [{ field: 'keyword', op: 'contains', value: 'jump-e2e' }],
				any: [],
				none: [],
			},
			sort: 'created_asc',
			limit: 1,
			cursor: null,
		},
	});
	if (!resolve.ok()) {
		throw new Error(`jump-e2e resolve failed (${resolve.status()})`);
	}
	const resolved = (await resolve.json()) as {
		items: { title: string }[];
		total: number;
	};
	expect(resolved.total).toBe(101);
	const targetTitle = resolved.items[0]?.title ?? '';
	expect(targetTitle).not.toBe('');

	// Default sort is newest-first: the target (oldest) sits on page 2.
	await page.goto('/?q=jump-e2e');
	await expect(page.getByText('101 items')).toBeVisible();

	const today = await page.evaluate(() =>
		new Date().toLocaleDateString('en-CA')
	);
	await page.getByLabel('Added after').fill(today);
	await page.getByRole('button', { name: 'Jump to date' }).click();

	const tile = page.getByRole('link', { name: targetTitle });
	await expect
		.poll(
			async () =>
				tile.evaluate((element) => {
					const tileRect = element.getBoundingClientRect();
					const scroller = element.closest('.overflow-y-auto');
					if (!scroller) {
						return false;
					}
					const container = scroller.getBoundingClientRect();
					return (
						tileRect.bottom > container.top &&
						tileRect.top < container.bottom &&
						tileRect.right > container.left &&
						tileRect.left < container.right
					);
				}),
			{ message: `${targetTitle} should land in the gallery viewport` }
		)
		.toBe(true);
});
