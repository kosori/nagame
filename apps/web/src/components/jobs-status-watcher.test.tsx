// @vitest-environment jsdom
import type { JobsStatusResponse } from '@nagame/api-client';
import {
	QueryClient,
	QueryClientProvider,
	useQuery,
} from '@tanstack/react-query';
import { act, StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { JobsStatusWatcher } from './jobs-status-watcher';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const mocks = vi.hoisted(() => ({
	meQueryFn: vi.fn(),
	jobsQueryFn: vi.fn(),
}));

vi.mock('@/lib/api', async () => {
	const { queryOptions } = await import('@tanstack/react-query');
	return {
		meQueryOptions: () =>
			queryOptions({
				queryKey: ['auth.me'] as const,
				queryFn: mocks.meQueryFn,
			}),
		jobsStatusQueryOptions: () =>
			queryOptions({
				queryKey: ['jobs.status'] as const,
				queryFn: mocks.jobsQueryFn,
				refetchInterval: 1000,
			}),
	};
});

/** Jobs payload sequence: a counter walking the mock's script. */
let jobsScript: JobsStatusResponse[] = [];
let jobsIndex = 0;

/** Payload with one light lane at the given counts. */
function payload(counts: Record<string, number>): JobsStatusResponse {
	return { lanes: [{ lane: 'light', paused: false, counts }] };
}

/** Probe sharing the jobs query key, like the Jobs page does. */
function JobsProbe() {
	useQuery({
		queryKey: ['jobs.status'] as const,
		queryFn: mocks.jobsQueryFn,
		refetchInterval: 1000,
	});
	return null;
}

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

/** Mount the watcher (optionally + a same-key probe) in StrictMode. */
function mount(withProbe = false): QueryClient {
	const queryClient = new QueryClient({
		defaultOptions: { queries: { retry: false } },
	});
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	act(() => {
		root?.render(
			<QueryClientProvider client={queryClient}>
				<StrictMode>
					<JobsStatusWatcher />
					{withProbe ? <JobsProbe /> : null}
				</StrictMode>
			</QueryClientProvider>
		);
	});
	return queryClient;
}

/**
 * Flush pending fetches/renders/effects in small clock steps (the
 * React scheduler macrotask + chained auth→jobs fetches need several
 * cycles; steps stay far below the 1000ms poll interval).
 */
async function flush(): Promise<void> {
	await act(async () => {
		await vi.advanceTimersByTimeAsync(100);
	});
}

/** Advance the fake clock (fires poll intervals) inside act(), then settle. */
async function advance(ms: number): Promise<void> {
	await act(async () => {
		await vi.advanceTimersByTimeAsync(ms);
	});
	await flush();
}

beforeEach(() => {
	vi.useFakeTimers();
	jobsIndex = 0;
	mocks.meQueryFn.mockReset();
	mocks.jobsQueryFn.mockReset();
	mocks.meQueryFn.mockResolvedValue({ id: 'owner' });
	mocks.jobsQueryFn.mockImplementation(() => {
		const item = jobsScript[Math.min(jobsIndex, jobsScript.length - 1)];
		jobsIndex += 1;
		return Promise.resolve(item as JobsStatusResponse);
	});
});

afterEach(() => {
	if (root) {
		act(() => {
			root?.unmount();
		});
	}
	root = null;
	container?.remove();
	container = null;
	vi.clearAllTimers();
	vi.useRealTimers();
	vi.clearAllMocks();
});

describe('JobsStatusWatcher (#38)', () => {
	it('invalidates items.list exactly once per completion edge (StrictMode-safe)', async () => {
		jobsScript = [
			payload({ queued: 1, done: 0 }),
			payload({ queued: 1, done: 0 }),
			payload({ queued: 0, done: 1 }),
			payload({ queued: 0, done: 1 }),
			payload({ queued: 1, done: 1 }),
			payload({ queued: 0, done: 2 }),
		];
		const queryClient = mount();
		const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

		await flush();
		expect(invalidate).not.toHaveBeenCalled();

		await advance(1000); // stagnant poll: no edge
		expect(invalidate).not.toHaveBeenCalled();

		await advance(1000); // drained + done rose: one edge
		expect(invalidate).toHaveBeenCalledTimes(1);
		expect(invalidate).toHaveBeenCalledWith({
			queryKey: ['items.list'],
		});

		await advance(1000); // stagnant again: still one
		await advance(1000); // reactivation: no edge
		expect(invalidate).toHaveBeenCalledTimes(1);

		await advance(1000); // done rose again: second edge
		expect(invalidate).toHaveBeenCalledTimes(2);
	});

	it('never polls jobs status before auth.me succeeds', async () => {
		mocks.meQueryFn.mockRejectedValue(new Error('unauthenticated'));
		jobsScript = [payload({ queued: 1 })];
		const queryClient = mount();
		const invalidate = vi.spyOn(queryClient, 'invalidateQueries');

		await flush();
		await advance(5000);

		expect(mocks.jobsQueryFn).not.toHaveBeenCalled();
		expect(invalidate).not.toHaveBeenCalled();
	});

	it('shares one fetch stream with a same-key observer (Jobs page)', async () => {
		jobsScript = [payload({ queued: 1, done: 0 })];
		mount(true);

		await flush();
		const baseline = mocks.jobsQueryFn.mock.calls.length;

		await advance(3000);
		// 3 interval ticks on the shared cache entry, not doubled by the probe.
		expect(mocks.jobsQueryFn.mock.calls.length - baseline).toBeLessThanOrEqual(
			3
		);
	});
});
