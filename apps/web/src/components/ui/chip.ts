import { chipHeight } from '@/lib/control';

/**
 * Shared chip recipe (#68): 28 px pill with a border and tight padding.
 * Facet chips, inspector suggestion chips and tag chips compose this with
 * their selected/disabled colours via `cn`; the base appearance is fixed.
 */
export const chipClass = `rounded-chip inline-flex ${chipHeight} items-center gap-1 border px-2.5 text-xs transition-colors`;
