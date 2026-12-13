import type { LaneStatusResponse } from '@nagame/api-client';
import { describe, expect, it } from 'vitest';
import { aiStateLabel, jobStateChips, laneSummary, liveSummary } from './jobs';

describe('jobStateChips', () => {
	it('shows queued/running/failed/done counts from the lane API', () => {
		const chips = jobStateChips({
			lane: 'light',
			paused: false,
			counts: { queued: 3, running: 1, done: 5, failed: 2, cancelled: 0 },
		});
		expect(chips).toContainEqual({
			key: 'queued',
			label: 'Queued',
			value: '3',
		});
		expect(chips).toContainEqual({
			key: 'running',
			label: 'Running',
			value: '1',
		});
		expect(chips).toContainEqual({
			key: 'failed',
			label: 'Failed',
			value: '2',
		});
		expect(chips).toContainEqual({ key: 'done', label: 'Done', value: '5' });
	});

	it('marks a paused lane and an active lane', () => {
		expect(
			jobStateChips({ lane: 'ai', paused: true, counts: {} }).some(
				(c) => c.key === 'paused' && c.label === 'Paused'
			)
		).toBe(true);
		expect(
			jobStateChips({ lane: 'ai', paused: false, counts: {} }).some(
				(c) => c.key === 'paused'
			)
		).toBe(false);
	});

	it('derives partial only when some done and some not-yet-done work exists', () => {
		const partial = (counts: Record<string, number>) =>
			jobStateChips({ lane: 'ai', paused: false, counts }).some(
				(c) => c.key === 'partial'
			);
		expect(partial({ done: 4, queued: 2 })).toBe(true);
		expect(partial({ done: 4, failed: 1 })).toBe(true);
		expect(partial({ done: 4 })).toBe(false);
		expect(partial({ queued: 2 })).toBe(false);
		expect(partial({})).toBe(false);
	});
});

describe('laneSummary', () => {
	it('is one polite sentence naming lane + active counts', () => {
		const s = laneSummary({
			lane: 'light',
			paused: false,
			counts: { queued: 2, running: 0, done: 1, failed: 0, cancelled: 0 },
		});
		expect(s).toContain('light');
		expect(s).toContain('2 queued');
	});
});

describe('liveSummary', () => {
	const lanes: LaneStatusResponse[] = [
		{
			lane: 'light',
			paused: false,
			counts: { queued: 2, running: 0, done: 1, failed: 0, cancelled: 0 },
		},
		{ lane: 'ai', paused: true, counts: { queued: 1 } },
	];

	it('joins lane summaries into one page-level sentence', () => {
		expect(liveSummary(lanes)).toBe(
			'light: 2 queued, 0 running, 0 failed, 1 done, 0 cancelled. ' +
				'ai: 1 queued, 0 running, 0 failed, 0 done, 0 cancelled, paused'
		);
	});

	it('is empty for no lanes and stable across stagnant polls', () => {
		expect(liveSummary([])).toBe('');
		expect(liveSummary(lanes)).toBe(liveSummary(lanes));
	});
});

describe('aiStateLabel', () => {
	it('maps item_ai_state statuses onto catalogue labels', () => {
		expect(aiStateLabel('pending')).toBe('Queued');
		expect(aiStateLabel('running')).toBe('Running');
		expect(aiStateLabel('done')).toBe('Done');
		expect(aiStateLabel('failed')).toBe('Failed');
		expect(aiStateLabel('skipped')).toBe('Skipped');
	});
});
