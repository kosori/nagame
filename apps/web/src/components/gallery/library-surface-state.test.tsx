import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { LibrarySurfaceState } from './library-surface-state';

const noop = () => undefined;

/** Static-render one non-gallery library surface state. */
function render(
	state: Parameters<typeof LibrarySurfaceState>[0]['state']
): string {
	return renderToStaticMarkup(
		<LibrarySurfaceState
			captions
			density={180}
			onClearFilters={noop}
			onClearFolder={noop}
			onImport={noop}
			onRetry={noop}
			state={state}
		/>
	);
}

describe('LibrarySurfaceState icons (#61)', () => {
	it('puts a large muted aria-hidden icon above every empty heading', () => {
		for (const state of [
			'empty-library',
			'empty-folder',
			'zero-results',
		] as const) {
			const html = render(state);
			const icon = html.indexOf('size-12 md:size-16');
			const heading = html.indexOf('<h1');
			expect(icon, state).toBeGreaterThan(-1);
			expect(icon, state).toBeLessThan(heading);
			expect(html, state).toContain('aria-hidden="true"');
			expect(html, state).toContain('text-muted-foreground');
		}
	});

	it('keeps the heading text unchanged', () => {
		expect(render('empty-library')).toContain('Your library is empty');
		expect(render('empty-folder')).toContain('This folder is empty');
		expect(render('zero-results')).toContain('No matches');
	});
});
