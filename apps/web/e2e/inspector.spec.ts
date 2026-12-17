import type { Page } from '@playwright/test';
import { expect, test } from '@playwright/test';

/**
 * Inspector acceptance at the browser seam (#59): empty Properties stats
 * (three limit-1 counts + the Folder list), real tab keyboard behaviour,
 * and the one visibility rule across collapse and the docked → sheet
 * resize. Its own spec because it asserts request shape and viewport
 * changes that the golden paths deliberately do not touch.
 */

const EMPTY_AST = {
	schema_version: 1,
	scope: { kind: 'library' },
	all: [],
	any: [],
	none: [],
} as const;

/** Limit-1 total for one AST through the real API. */
async function countFor(
	page: Page,
	all: readonly { field: string; op: string; value: unknown }[]
): Promise<number> {
	const response = await page.request.post('/search', {
		data: {
			query: { ...EMPTY_AST, all },
			limit: 1,
			cursor: null,
			sort: 'created_desc',
		},
	});
	if (!response.ok()) {
		throw new Error(`stats count failed (${response.status()})`);
	}
	return ((await response.json()) as { total: number }).total;
}

/** Stat card value by name. */
function stat(page: Page, name: string) {
	return page.locator(`[data-stat="${name}"] dd`);
}

test('empty inspector: stats, tab keyboard and collapse rule', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	const limitOneRequests: string[] = [];
	page.on('request', (request) => {
		if (request.method() !== 'POST' || !request.url().endsWith('/search')) {
			return;
		}
		const body = request.postDataJSON() as {
			limit?: number;
			query?: { all?: unknown };
		};
		if (body.limit === 1) {
			limitOneRequests.push(JSON.stringify(body.query?.all ?? []));
		}
	});

	await page.goto('/');
	const pane = page.getByRole('complementary', { name: 'Properties' });
	await expect(pane).toBeVisible();
	await expect(page.getByRole('tab', { name: 'Properties' })).toHaveAttribute(
		'aria-selected',
		'true'
	);

	await Promise.all(
		['items', 'folders', 'favorites', 'untagged'].map((name) =>
			expect(stat(page, name)).not.toHaveText('—')
		)
	);

	// At most the three documented stats reads (Items, Favorites, Untagged).
	expect(limitOneRequests.length).toBeLessThanOrEqual(3);
	expect(limitOneRequests.length).toBeGreaterThanOrEqual(2);

	const tags = (await (await page.request.get('/tags')).json()) as {
		name: string;
	}[];
	const folders = (await (await page.request.get('/folders')).json()) as {
		id: string;
	}[];
	const emptyItems = await countFor(page, []);
	const favorites = await countFor(page, [
		{ field: 'favorite', op: 'is', value: true },
	]);
	const untagged =
		tags.length === 0
			? emptyItems
			: await countFor(page, [
					{
						field: 'tags',
						op: 'lacks',
						value: tags.map((tag) => tag.name).sort(),
					},
				]);

	await expect(stat(page, 'items')).toHaveText(String(emptyItems));
	await expect(stat(page, 'folders')).toHaveText(String(folders.length));
	await expect(stat(page, 'favorites')).toHaveText(String(favorites));
	await expect(stat(page, 'untagged')).toHaveText(String(untagged));

	// One tab stop, arrow/Home/End activation, aria-controls only mounted.
	const propertiesTab = page.getByRole('tab', { name: 'Properties' });
	const filterTab = page.getByRole('tab', { name: 'Filter' });
	await expect(propertiesTab).toHaveAttribute('tabindex', '0');
	await expect(filterTab).toHaveAttribute('tabindex', '-1');
	await expect(filterTab).not.toHaveAttribute('aria-controls');
	await propertiesTab.focus();
	await page.keyboard.press('ArrowRight');
	await expect(filterTab).toHaveAttribute('aria-selected', 'true');
	await expect(filterTab).toHaveAttribute('tabindex', '0');
	await expect(propertiesTab).not.toHaveAttribute('aria-controls');
	await expect(page).toHaveURL(/inspectorTab=filter/u);
	await page.keyboard.press('Home');
	await expect(propertiesTab).toHaveAttribute('aria-selected', 'true');
	await page.keyboard.press('End');
	await expect(filterTab).toHaveAttribute('aria-selected', 'true');

	// Collapse hides only the docked pane; the tab stays in the URL.
	await page.getByRole('button', { name: 'Hide inspector' }).click();
	await expect(
		page.getByRole('complementary', { name: 'Filter' })
	).toBeHidden();
	await expect(page).toHaveURL(/inspectorTab=filter/u);
});

test('selection clears a docked collapse but keeps the tab', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/?q=seeded-sample');
	await expect(page.getByRole('link', { name: 'seeded-sample' })).toBeVisible();

	await page.getByRole('tab', { name: 'Filter' }).click();
	await page.getByRole('button', { name: 'Hide inspector' }).click();
	await expect(
		page.getByRole('complementary', { name: 'Filter' })
	).toBeHidden();

	const tile = page.getByRole('link', { name: 'seeded-sample' });
	await tile.focus();
	const select = page.getByRole('button', { name: 'seeded-sample' });
	await select.focus();
	await page.keyboard.press('Enter');

	await expect(page).toHaveURL(/selectedItem=/u);
	await expect(page).toHaveURL(/inspectorTab=filter/u);
	await expect(
		page.getByRole('complementary', { name: 'Filter' })
	).toBeVisible();
	await expect(page.getByRole('tab', { name: 'Filter' })).toHaveAttribute(
		'aria-selected',
		'true'
	);
});

test('docked-collapsed resize to sheet does not auto-open; open is explicit', async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto('/?q=seeded-sample');
	await expect(page.getByRole('link', { name: 'seeded-sample' })).toBeVisible();

	// Store a tab, then collapse the docked pane.
	await page.getByRole('tab', { name: 'Filter' }).click();
	await page.getByRole('button', { name: 'Hide inspector' }).click();
	await expect(
		page.getByRole('complementary', { name: 'Filter' })
	).toBeHidden();

	// Resize into the sheet range: the stale collapse keeps it shut.
	await page.setViewportSize({ width: 1100, height: 900 });
	const open = page.getByRole('button', { name: 'Open inspector' });
	await expect(open).toBeVisible();
	await expect(page.getByRole('dialog')).toHaveCount(0);

	// Explicit open writes/keeps the tab and clears the collapse.
	await open.click();
	const sheet = page.getByRole('dialog', { name: 'Filter' });
	await expect(sheet).toBeVisible();
	await expect(page.getByRole('tab', { name: 'Filter' })).toHaveAttribute(
		'aria-selected',
		'true'
	);
	await page.keyboard.press('Escape');
	await expect(page.getByRole('dialog')).toHaveCount(0);
});
