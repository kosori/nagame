import type { JobsStatusResponse } from '@nagame/api-client';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import { jobsStatusQueryOptions, meQueryOptions } from '@/lib/api';
import { completionTransition } from '@/lib/jobs';

/**
 * Global jobs completion watcher (#38): null-render. Polls jobs status
 * (the same `jobs.status` cache entry the Jobs page uses, so one fetch
 * stream) only after `auth.me` succeeds — no pre-login 401 polling —
 * and invalidates the gallery list (`items.list` prefix, NOT `items`)
 * exactly once per completion edge. The previous-payload ref makes the
 * edge StrictMode-safe and resets on logout (enabled → false).
 */
export function JobsStatusWatcher() {
	const queryClient = useQueryClient();
	const me = useQuery(meQueryOptions());
	const enabled = me.isSuccess;
	const jobs = useQuery({ ...jobsStatusQueryOptions(), enabled });
	const prevRef = useRef<JobsStatusResponse | undefined>(undefined);

	useEffect(() => {
		if (!enabled) {
			prevRef.current = undefined;
			return;
		}
		const next = jobs.data;
		if (!next) {
			return;
		}
		const prev = prevRef.current;
		prevRef.current = next;
		if (prev && completionTransition(prev, next)) {
			void queryClient.invalidateQueries({ queryKey: ['items.list'] });
		}
	}, [enabled, jobs.data, queryClient]);

	return null;
}
