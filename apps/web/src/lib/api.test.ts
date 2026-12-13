// @vitest-environment jsdom
import type { JobsStatusResponse } from '@nagame/api-client';
import { afterEach, describe, expect, it } from 'vitest';
import { jobsStatusQueryOptions } from './api';

type FakeQuery = {
	state: { data: JobsStatusResponse | undefined; dataUpdatedAt: number };
};

/** Payload with one lane at the given counts. */
function payload(counts: Record<string, number>): JobsStatusResponse {
	return { lanes: [{ lane: 'light', paused: false, counts }] };
}

/** One stable fake Query (identity matters: the tracker keys on it). */
function fakeQuery(): FakeQuery {
	return { state: { data: undefined, dataUpdatedAt: 0 } };
}

/** The option's refetchInterval callback, widened to the fake Query shape. */
function intervalFn(): (query: FakeQuery) => number | false {
	const options = jobsStatusQueryOptions();
	return options.refetchInterval as unknown as (
		query: FakeQuery
	) => number | false;
}

/** Point the fake query at a poll result and ask for the next interval. */
function poll(
	query: FakeQuery,
	fn: (query: FakeQuery) => number | false,
	data: JobsStatusResponse,
	dataUpdatedAt: number
): number | false {
	query.state = { data, dataUpdatedAt };
	return fn(query);
}

/** Stub document.visibilityState for the hidden-tab guard. */
function setVisibility(state: string): void {
	Object.defineProperty(document, 'visibilityState', {
		configurable: true,
		get: () => state,
	});
}

afterEach(() => {
	setVisibility('visible');
});

describe('jobsStatusQueryOptions polling (#38)', () => {
	it('never polls in background by default', () => {
		expect(jobsStatusQueryOptions().refetchIntervalInBackground).toBe(false);
	});

	it('backs off 2s→4s→8s→15s on stagnant polls and resets on change', () => {
		const query = fakeQuery();
		const fn = intervalFn();
		const active = payload({ queued: 1, done: 0 });
		expect(poll(query, fn, active, 1000)).toBe(2000);
		// Recomputing for the same data must not double-count the poll.
		expect(fn(query)).toBe(2000);
		expect(poll(query, fn, active, 2000)).toBe(4000);
		expect(poll(query, fn, active, 3000)).toBe(8000);
		expect(poll(query, fn, active, 4000)).toBe(15_000);
		expect(poll(query, fn, active, 5000)).toBe(15_000);
		// Counts changed → straight back to 2s.
		expect(poll(query, fn, payload({ queued: 0, running: 1 }), 6000)).toBe(
			2000
		);
	});

	it('rests when no lane is active', () => {
		const query = fakeQuery();
		const fn = intervalFn();
		expect(poll(query, fn, payload({ done: 3 }), 1000)).toBe(false);
		expect(poll(query, fn, payload({}), 2000)).toBe(false);
	});

	it('explicitly pauses while the tab is hidden', () => {
		const query = fakeQuery();
		const fn = intervalFn();
		setVisibility('hidden');
		expect(poll(query, fn, payload({ running: 1 }), 1000)).toBe(false);
		setVisibility('visible');
		expect(poll(query, fn, payload({ running: 1 }), 2000)).toBe(2000);
	});
});
