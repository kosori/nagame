import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { TrashPagination } from './trash';

/** Static-render the pagination bar (node harness: no DOM queries). */
function render(
	overrides: Partial<Parameters<typeof TrashPagination>[0]> = {}
): string {
	return renderToStaticMarkup(
		<TrashPagination
			end={50}
			nextDisabled={false}
			onNext={vi.fn()}
			onPrevious={vi.fn()}
			previousDisabled={false}
			start={1}
			total={55}
			{...overrides}
		/>
	);
}

describe('TrashPagination control scale (#69)', () => {
	it('sizes Previous and Next at the default button size, not compact', () => {
		const html = render();
		for (const label of ['Previous', 'Next']) {
			const match = html.match(
				new RegExp(`<button[^>]*>${label}</button>`, 'u')
			);
			expect(match, label).not.toBeNull();
			expect(match?.[0], label).toContain('h-8');
			expect(match?.[0], label).not.toContain('h-7');
		}
	});

	it('keeps the page range label between the buttons', () => {
		const html = render();
		expect(html).toContain('Showing 1–50 of 55');
		expect(html.indexOf('Previous')).toBeLessThan(html.indexOf('Showing'));
		expect(html.indexOf('Showing')).toBeLessThan(html.indexOf('Next'));
	});

	it('disables a button when its direction has no page', () => {
		const html = render({ nextDisabled: true, previousDisabled: true });
		expect(html.match(/<button[^>]*disabled=""/gu)).toHaveLength(2);
	});
});
