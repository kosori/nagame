import type {
	JobsStatusResponse,
	LaneStatusResponse,
} from '@nagame/api-client';
import { en } from './en';

/**
 * Jobs-view derivations (#15): lane state chips + one-sentence live
 * summary from `GET /jobs/status`, and catalogue labels for per-Item
 * `item_ai_state` rows. `partial` is derived honestly — never stored:
 * a lane is partial when some work is done and some is not.
 */

/** One display chip on the jobs page (label + count/flag value). */
export type JobChip = { key: string; label: string; value: string };

const COUNT_KEYS = [
	'queued',
	'running',
	'failed',
	'done',
	'cancelled',
] as const;

/** Catalogue label for a state key, falling back to the raw key. */
function stateLabel(key: string): string {
	return en.jobsPage.states[key] ?? key;
}

/** Ordered chips for one lane: paused flag, counts, derived partial. */
export function jobStateChips(lane: LaneStatusResponse): JobChip[] {
	const chips: JobChip[] = [];
	if (lane.paused) {
		chips.push({
			key: 'paused',
			label: stateLabel('paused'),
			value: en.jobsPage.paused,
		});
	}
	for (const key of COUNT_KEYS) {
		const count = lane.counts[key] ?? 0;
		chips.push({
			key,
			label: stateLabel(key),
			value: String(count),
		});
	}
	if (isPartial(lane)) {
		chips.push({
			key: 'partial',
			label: stateLabel('partial'),
			value: en.jobsPage.partial,
		});
	}
	return chips;
}

/** True when a lane has finished work and unfinished work (derived partial). */
export function isPartial(lane: LaneStatusResponse): boolean {
	const done = lane.counts.done ?? 0;
	const unfinished =
		(lane.counts.queued ?? 0) +
		(lane.counts.running ?? 0) +
		(lane.counts.failed ?? 0);
	return done > 0 && unfinished > 0;
}

/** One polite aria-live sentence: lane name plus its active counts. */
export function laneSummary(lane: LaneStatusResponse): string {
	const parts = COUNT_KEYS.map(
		(key) => `${lane.counts[key] ?? 0} ${stateLabel(key).toLowerCase()}`
	);
	const pausedNote = lane.paused ? `, ${en.jobsPage.paused.toLowerCase()}` : '';
	return `${lane.lane}: ${parts.join(', ')}${pausedNote}`;
}

/**
 * Joined one-sentence-per-lane summary for the page-level live region.
 * Pure/deterministic: a stagnant poll yields the identical string, so
 * the DOM text node never changes and nothing re-announces.
 */
export function liveSummary(lanes: readonly LaneStatusResponse[]): string {
	const list = Array.isArray(lanes) ? lanes : [];
	return en.jobsPage.liveSummary(list.map((lane) => laneSummary(lane)));
}

/** Backoff ladder (#38): stagnant long jobs poll at most every 15s, so a completion can be detected up to 15s late — accepted in the design. */
const POLL_BACKOFF_MS = [2000, 4000, 8000, 15_000] as const;

/** True when any lane has queued or running work. */
export function hasActiveLanes(
	lanes: readonly LaneStatusResponse[] | null | undefined
): boolean {
	if (!lanes) {
		return false;
	}
	return lanes.some(
		(lane) => (lane.counts.queued ?? 0) + (lane.counts.running ?? 0) > 0
	);
}

/** Stable signature of every lane's counts (+paused), for change detection. */
export function countsSignature(
	lanes: readonly LaneStatusResponse[] | null | undefined
): string {
	if (!lanes) {
		return '';
	}
	return lanes
		.map(
			(lane) =>
				`${lane.lane}:${lane.paused ? 1 : 0}:${COUNT_KEYS.map((key) => lane.counts[key] ?? 0).join(',')}`
		)
		.join('|');
}

/**
 * Poll interval (#38): 2s→4s→8s→15s cap over consecutive unchanged
 * polls (`unchangedPolls` resets to 0 when counts change); `false`
 * when nothing is active so idle polling rests entirely.
 */
export function nextPollMs({
	active,
	unchangedPolls,
}: {
	active: boolean;
	unchangedPolls: number;
}): number | false {
	if (!active) {
		return false;
	}
	const step = Math.min(
		Math.max(unchangedPolls, 0),
		POLL_BACKOFF_MS.length - 1
	);
	return POLL_BACKOFF_MS[step] ?? 15_000;
}

/** Total done count across lanes, for completion edge-detection. */
function totalDone(status: JobsStatusResponse): number {
	return status.lanes.reduce((sum, lane) => sum + (lane.counts.done ?? 0), 0);
}

/**
 * Completion edge (#38): true exactly on the poll where work drains
 * (any lane queued/running >0 → all zero) or the done count rises.
 * Initial load, stagnant, and reactivation polls are not edges.
 */
export function completionTransition(
	prev: JobsStatusResponse | undefined,
	next: JobsStatusResponse | undefined
): boolean {
	if (!(prev && next)) {
		return false;
	}
	if (totalDone(next) > totalDone(prev)) {
		return true;
	}
	return hasActiveLanes(prev.lanes) && !hasActiveLanes(next.lanes);
}

/** Catalogue label for one `item_ai_state` status (pending reads as queued). */
export function aiStateLabel(status: string): string {
	switch (status) {
		case 'pending':
			return stateLabel('queued');
		case 'running':
			return stateLabel('running');
		case 'done':
			return stateLabel('done');
		case 'failed':
			return stateLabel('failed');
		case 'skipped':
			return stateLabel('skipped');
		default:
			return status;
	}
}
