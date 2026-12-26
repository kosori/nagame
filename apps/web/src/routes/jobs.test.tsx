import type { LaneStatusResponse } from '@nagame/api-client';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { JobsLanes } from './jobs';

const lanes: LaneStatusResponse[] = [
	{
		lane: 'light',
		paused: false,
		counts: { queued: 2, running: 0, done: 1, failed: 0, cancelled: 0 },
	},
	{ lane: 'ai', paused: true, counts: { queued: 1 } },
];

/** Static-render the lanes section (node harness: no DOM queries). */
function render(): string {
	return renderToStaticMarkup(<JobsLanes lanes={lanes} />);
}

describe('JobsLanes live region', () => {
	it('renders exactly one polite atomic live region with joined summaries', () => {
		const html = render();
		expect(html.match(/aria-live=/gu)).toHaveLength(1);
		expect(html).toContain('aria-live="polite"');
		expect(html).toContain('aria-atomic="true"');
		expect(html).toContain(
			'light: 2 queued, 0 running, 0 failed, 1 done, 0 cancelled. ' +
				'ai: 1 queued, 0 running, 0 failed, 0 done, 0 cancelled, paused'
		);
	});
});

describe('JobsLanes chips', () => {
	it('renders a flag chip once when its value repeats the label', () => {
		const html = render();
		expect(html).toContain('>Paused<');
		expect(html).not.toContain('Paused: Paused');
		expect(html).not.toContain('Partial: Partial');
	});

	it('keeps label: count for count chips', () => {
		const html = render();
		expect(html).toContain('Queued: 2');
	});
});
