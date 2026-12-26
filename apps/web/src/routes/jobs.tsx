import type { LaneStatusResponse } from '@nagame/api-client';
import { useQuery } from '@tanstack/react-query';
import { createFileRoute, Link } from '@tanstack/react-router';
import { useCallback } from 'react';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { itemAiStateQueryOptions, jobsStatusQueryOptions } from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import {
	aiStateLabel,
	jobStateChips,
	laneSummary,
	liveSummary,
} from '@/lib/jobs';

type JobsSearch = { item?: string };

/** Jobs route (#15): lane chips (queued/running/paused/failed/partial) + AI state. */
export const Route = createFileRoute('/jobs')({
	validateSearch: (raw: Record<string, unknown>): JobsSearch => ({
		item: typeof raw.item === 'string' && raw.item ? raw.item : undefined,
	}),
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: JobsPage,
});

/** One lane card: visible sentence summary plus state chips (no live region). */
function LaneCard({ lane }: { lane: LaneStatusResponse }) {
	return (
		<section className='bg-card border-border rounded-panel border p-4'>
			<h2 className='text-base font-semibold capitalize'>{lane.lane}</h2>
			<p className='text-meta text-muted-foreground mt-1'>
				{laneSummary(lane)}
			</p>
			<div className='mt-3 flex flex-wrap gap-1.5'>
				{jobStateChips(lane).map((chip) => (
					<span
						className='rounded-chip border-border bg-muted text-body px-2 py-0.5 text-sm'
						key={chip.key}
					>
						{chip.value === chip.label
							? chip.label
							: `${chip.label}: ${chip.value}`}
					</span>
				))}
			</div>
		</section>
	);
}

/**
 * Lane cards under the page's single polite+atomic live region: joined
 * lane summaries announced once per change (stagnant polls keep the
 * identical text, so nothing re-announces).
 */
export function JobsLanes({ lanes }: { lanes: LaneStatusResponse[] }) {
	return (
		<div className='flex flex-col gap-3'>
			<p aria-atomic='true' aria-live='polite' className='sr-only'>
				{liveSummary(lanes)}
			</p>
			{lanes.map((lane) => (
				<LaneCard key={lane.lane} lane={lane} />
			))}
		</div>
	);
}

/** Per-Item AI state section, deep-linked from the detail view. */
function ItemAiStateSection({ itemId }: { itemId: string }) {
	const aiState = useQuery(itemAiStateQueryOptions(itemId));
	const isLoadingAiState: boolean = aiState.isPending;
	const rows = aiState.data ?? [];
	const onRetryAiState = useCallback(() => {
		void aiState.refetch();
	}, [aiState]);
	return (
		<section className='bg-card border-border rounded-panel border p-4'>
			<h2 className='text-base font-semibold'>{en.jobsPage.aiStateTitle}</h2>
			{isLoadingAiState ? (
				<p className='text-meta text-muted-foreground mt-1' role='status'>
					{en.jobsPage.loading}
				</p>
			) : aiState.isError ? (
				<div className='mt-2 flex flex-col items-start gap-2'>
					<p className='text-sm' role='alert'>
						{en.jobsPage.loadError}
					</p>
					<Button onClick={onRetryAiState} type='button' variant='outline'>
						{en.jobsPage.retry}
					</Button>
				</div>
			) : rows.length === 0 ? (
				<p className='text-meta text-muted-foreground mt-1'>
					{en.jobsPage.noAiState}
				</p>
			) : (
				<ul className='mt-2 flex flex-col gap-1'>
					{rows.map((row) => (
						<li
							className='flex flex-wrap items-center gap-2 text-sm'
							key={row.kind}
						>
							<span className='font-medium'>{row.kind}</span>
							<span className='rounded-chip border-border bg-muted text-body px-2 py-0.5'>
								{aiStateLabel(row.status)}
							</span>
							{row.reason ? (
								<span className='text-meta text-muted-foreground'>
									{row.reason}
								</span>
							) : null}
						</li>
					))}
				</ul>
			)}
		</section>
	);
}

/**
 * Jobs dashboard (#15/#64): per-lane queued/running/paused/failed/partial
 * chips straight from `GET /jobs/status` (polls only while active), plus
 * per-Item AI state by deep link. Tokens only; no release-note prose.
 */
function JobsPage() {
	const search = Route.useSearch();
	const jobs = useQuery(jobsStatusQueryOptions());
	const lanes = jobs.data?.lanes ?? [];
	// Boolean alias: TanStack narrows `isPending` to never after the
	// `isError` check below, but pending is exactly the first-load state.
	const isLoadingJobs: boolean = jobs.isPending;

	const onRetry = useCallback(() => {
		void jobs.refetch();
	}, [jobs]);

	return (
		<main className='mx-auto flex w-full max-w-3xl flex-col gap-4 p-4 sm:p-6'>
			<Link className='text-primary w-fit text-sm hover:underline' to='/'>
				{en.jobsPage.back}
			</Link>
			<h1 className='text-xl font-semibold'>{en.jobsPage.title}</h1>
			<p className='text-muted-foreground max-w-prose text-sm'>
				{en.jobsPage.intro}
			</p>
			{jobs.isError ? (
				<div className='flex flex-col items-start gap-2'>
					<p className='text-sm' role='alert'>
						{en.jobsPage.loadError}
					</p>
					<Button onClick={onRetry} type='button' variant='outline'>
						{en.jobsPage.retry}
					</Button>
				</div>
			) : isLoadingJobs ? (
				<div className='flex flex-col gap-3' role='status'>
					<p className='text-meta text-muted-foreground'>
						{en.jobsPage.loading}
					</p>
					<Skeleton className='rounded-panel h-28' />
					<Skeleton className='rounded-panel h-28' />
				</div>
			) : lanes.length === 0 ? (
				<p className='text-muted-foreground text-sm'>{en.jobsPage.noLanes}</p>
			) : (
				<JobsLanes lanes={lanes} />
			)}
			{search.item ? <ItemAiStateSection itemId={search.item} /> : null}
		</main>
	);
}
