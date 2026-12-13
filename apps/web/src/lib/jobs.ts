import type { LaneStatusResponse } from '@nagame/api-client';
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
