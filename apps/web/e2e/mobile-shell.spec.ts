import type { Locator, Page } from '@playwright/test';
import { expect, test } from '@playwright/test';

/**
 * Responsive shell (#65): the off-canvas drawer, tap-target and overflow
 * guarantees at 390 px, the bottom-sheet inspector below 768, the right
 * sheet and the 64 px rail at 1100 px, and the themed 404/offline states.
 * Every spec reuses the Item global setup ingests through the real API.
 */

const SEEDED = 'seeded-sample';

/** Document scroll overflow in CSS pixels; 0 means no horizontal scroll. */
function horizontalOverflow(page: Page): Promise<number> {
	return page.evaluate(
		() =>
			document.documentElement.scrollWidth -
			document.documentElement.clientWidth
	);
}

type TargetBox = { name: string; height: number; width: number };

/** Rendered boxes of the visible links and buttons inside a scope. */
function targetBoxes(scope: Locator): Promise<TargetBox[]> {
	return scope.locator('a, button').evaluateAll((elements) =>
		elements
			.filter((element) => {
				const rect = element.getBoundingClientRect();
				return (
					rect.width > 0 &&
					rect.height > 0 &&
					getComputedStyle(element).visibility !== 'hidden'
				);
			})
			.map((element) => {
				const rect = element.getBoundingClientRect();
				return {
					height: rect.height,
					name:
						element.getAttribute('aria-label') ??
						element.textContent?.trim() ??
						element.tagName,
					width: rect.width,
				};
			})
	);
}

/** True while keyboard focus sits inside the open modal dialog. */
function focusInsideDialog(page: Page): Promise<boolean> {
	return page.evaluate(
		() => document.activeElement?.closest('[role="dialog"]') !== null
	);
}

test.describe('390 px shell (#65)', () => {
	test.use({ viewport: { width: 390, height: 844 } });

	test('no horizontal scroll, 36 px targets and an off-canvas drawer', async ({
		page,
	}) => {
		await page.goto(`/?q=${SEEDED}`);
		await expect(page.getByRole('link', { name: SEEDED })).toBeVisible();
		expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0);

		const topbarTargets = await targetBoxes(page.locator('header'));
		expect(topbarTargets.length).toBeGreaterThan(3);
		for (const target of topbarTargets) {
			expect(
				target.height,
				`topbar target: ${target.name}`
			).toBeGreaterThanOrEqual(36);
		}

		// The tile select control is the most-tapped control on touch.
		const selectBox = await page
			.getByRole('button', { name: `Select ${SEEDED}` })
			.boundingBox();
		expect(selectBox?.height).toBeGreaterThanOrEqual(36);
		expect(selectBox?.width).toBeGreaterThanOrEqual(36);

		// Below 768 the sidebar is not a panel: it is closed until asked.
		await expect(
			page.getByRole('complementary', { name: 'Library navigation' })
		).toHaveCount(0);

		await page.getByRole('button', { name: 'Open navigation' }).click();
		const drawer = page.getByRole('dialog', { name: 'Library navigation' });
		await expect(drawer).toBeVisible();
		await expect(
			drawer.getByRole('button', { name: 'Close navigation' })
		).toBeFocused();

		const drawerTargets = await targetBoxes(drawer);
		expect(drawerTargets.length).toBeGreaterThan(5);
		for (const target of drawerTargets) {
			expect(
				target.height,
				`drawer target: ${target.name}`
			).toBeGreaterThanOrEqual(36);
		}
		expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0);

		// Tab is trapped inside the drawer.
		for (let press = 0; press < 20; press += 1) {
			// biome-ignore lint/performance/noAwaitInLoops: key presses are sequential by design
			await page.keyboard.press('Tab');
			expect(await focusInsideDialog(page)).toBe(true);
		}

		// Esc closes and returns focus to the opener.
		await page.keyboard.press('Escape');
		await expect(drawer).toBeHidden();
		await expect(
			page.getByRole('button', { name: 'Open navigation' })
		).toBeFocused();

		// The backdrop closes it too.
		await page.getByRole('button', { name: 'Open navigation' }).click();
		await expect(drawer).toBeVisible();
		await page.mouse.click(380, 700);
		await expect(drawer).toBeHidden();
	});

	test('library inspector is a bottom sheet below 768', async ({ page }) => {
		await page.goto(`/?q=${SEEDED}`);
		await page.getByRole('button', { name: `Select ${SEEDED}` }).click();
		const sheet = page.getByRole('dialog', { name: 'Properties' });
		await expect(sheet).toBeVisible();

		const box = await sheet.boundingBox();
		expect(box).not.toBeNull();
		// Full width, anchored to the bottom edge, never a right sheet.
		expect(box?.width).toBeGreaterThanOrEqual(388);
		expect((box?.y ?? 0) + (box?.height ?? 0)).toBeGreaterThanOrEqual(843);
		expect(box?.y ?? 0).toBeGreaterThan(0);

		for (let press = 0; press < 10; press += 1) {
			// biome-ignore lint/performance/noAwaitInLoops: key presses are sequential by design
			await page.keyboard.press('Tab');
			expect(await focusInsideDialog(page)).toBe(true);
		}

		await page.keyboard.press('Escape');
		await expect(sheet).toBeHidden();
	});

	test('detail inspector is a bottom sheet below 768', async ({ page }) => {
		await page.goto(`/?q=${SEEDED}`);
		const itemId = await page
			.locator('[data-item-id]')
			.first()
			.getAttribute('data-item-id');
		await page.goto(`/items/${itemId}`);
		await expect(page.getByRole('heading', { name: SEEDED })).toBeVisible();
		expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0);

		await page.getByRole('button', { name: 'Properties' }).click();
		const sheet = page.getByRole('dialog', { name: 'Properties' });
		await expect(sheet).toBeVisible();
		const box = await sheet.boundingBox();
		expect(box).not.toBeNull();
		expect(box?.width).toBeGreaterThanOrEqual(388);
		expect((box?.y ?? 0) + (box?.height ?? 0)).toBeGreaterThanOrEqual(843);

		await page.keyboard.press('Escape');
		await expect(sheet).toBeHidden();
		await expect(
			page.getByRole('button', { name: 'Properties' })
		).toBeFocused();
	});

	test('trash sidebar is the same off-canvas drawer below 768', async ({
		page,
	}) => {
		await page.goto('/trash');
		await expect(
			page.getByRole('heading', { name: 'Trash', level: 1 })
		).toBeVisible();
		expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0);

		// Below 768 the sidebar is closed until asked, not docked.
		await expect(
			page.getByRole('complementary', { name: 'Library navigation' })
		).toHaveCount(0);

		await page.getByRole('button', { name: 'Open navigation' }).click();
		const drawer = page.getByRole('dialog', { name: 'Library navigation' });
		await expect(drawer).toBeVisible();
		await expect(
			drawer.getByRole('button', { name: 'Close navigation' })
		).toBeFocused();
		// Trash stays current while the library rows navigate away.
		await expect(drawer.getByRole('link', { name: 'Trash' })).toHaveAttribute(
			'aria-current',
			'page'
		);
		expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0);

		for (let press = 0; press < 12; press += 1) {
			// biome-ignore lint/performance/noAwaitInLoops: key presses are sequential by design
			await page.keyboard.press('Tab');
			expect(await focusInsideDialog(page)).toBe(true);
		}

		await page.keyboard.press('Escape');
		await expect(drawer).toBeHidden();
		await expect(
			page.getByRole('button', { name: 'Open navigation' })
		).toBeFocused();
	});

	test('404 and the offline strip stay themed', async ({ page }) => {
		await page.goto('/no-such-page');
		await expect(
			page.getByRole('heading', { name: 'Not found' })
		).toBeVisible();
		expect(await horizontalOverflow(page)).toBeLessThanOrEqual(0);

		const grounds = await page.evaluate(() => {
			const main = document.querySelector('main');
			if (!main) {
				throw new Error('404: no main element');
			}
			return {
				main: getComputedStyle(main).backgroundColor,
				page: getComputedStyle(document.body).backgroundColor,
			};
		});
		expect(grounds.main).toBe(grounds.page);

		await page.goto('/');
		// Wait for the shell to mount before firing the offline event.
		await expect(page.getByLabel('Search items')).toBeVisible();
		await page.evaluate(() => {
			window.dispatchEvent(new Event('offline'));
		});
		const strip = page.getByRole('status');
		await expect(strip).toBeVisible();
		await expect(strip).toContainText('You are offline');

		const colors = await page.evaluate(() => {
			const stripElement = document.querySelector('[role="status"]');
			if (!stripElement) {
				throw new Error('offline strip missing');
			}
			const primary = document.createElement('div');
			primary.className = 'bg-primary';
			const accent = document.createElement('div');
			accent.className = 'bg-accent';
			document.body.append(primary, accent);
			const background = (element: Element) =>
				getComputedStyle(element).backgroundColor;
			const read = {
				accent: background(accent),
				primary: background(primary),
				strip: background(stripElement),
			};
			primary.remove();
			accent.remove();
			return read;
		});
		expect(colors.strip).toBe(colors.accent);
		expect(colors.strip).not.toBe(colors.primary);
	});
});

test.describe('1100 px shell (#65)', () => {
	test.use({ viewport: { width: 1100, height: 800 } });

	test('keeps the panel sidebar, its 64 px rail and a right sheet', async ({
		page,
	}) => {
		await page.goto(`/?q=${SEEDED}`);
		const sidebar = page.getByRole('complementary', {
			name: 'Library navigation',
		});
		await expect(sidebar).toBeVisible();
		expect((await sidebar.boundingBox())?.width).toBeCloseTo(260, 0);

		// The rail exists from 768 up; the drawer never does.
		await page.getByRole('button', { name: 'Collapse sidebar' }).click();
		await expect(
			page.getByRole('button', { name: 'Expand sidebar' })
		).toBeVisible();
		expect((await sidebar.boundingBox())?.width).toBeCloseTo(64, 0);
		await page.getByRole('button', { name: 'Expand sidebar' }).click();
		expect((await sidebar.boundingBox())?.width).toBeCloseTo(260, 0);

		await page.getByRole('button', { name: `Select ${SEEDED}` }).click();
		const sheet = page.getByRole('dialog', { name: 'Properties' });
		await expect(sheet).toBeVisible();
		const box = await sheet.boundingBox();
		expect(box).not.toBeNull();
		// 296 px-class inspector as a full-height sheet pinned right.
		expect((box?.x ?? 0) + (box?.width ?? 0)).toBeGreaterThanOrEqual(1099);
		expect(box?.y ?? 1).toBeLessThanOrEqual(1);
		expect(box?.height ?? 0).toBeGreaterThanOrEqual(799);
		expect(box?.width ?? 0).toBeGreaterThanOrEqual(300);
		expect(box?.width ?? 0).toBeLessThanOrEqual(340);
	});
});
