import { segmentedTabHeight } from '@/lib/control';

/**
 * Segmented-control recipe (#68): class strings only. Behaviour stays in
 * `InspectorTabs` (URL-backed tab, roving tabindex, `aria-controls`,
 * arrow/Home/End), which composes these with `cn`. Literals, not `cn()`,
 * so `text-meta` is never merged away as a text colour.
 */

/** Tablist container: segmented pill on a card ground. */
export const tabsListClass =
	'rounded-control border-border bg-card inline-flex items-center gap-0.5 border p-0.5';

/** One tab: `aria-selected` drives the fill, muted until active. */
export const tabsTriggerClass = `${segmentedTabHeight} rounded-control text-meta text-muted-foreground aria-selected:bg-muted-strong aria-selected:text-foreground px-2`;
