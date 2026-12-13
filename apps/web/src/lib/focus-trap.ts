/** Focusable descendants of a dialog root, for the Tab trap (#25). */
export function focusableWithin(root: HTMLElement): HTMLElement[] {
	return [
		...root.querySelectorAll<HTMLElement>(
			'button:not([disabled]), [href], input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])'
		),
	];
}

/**
 * Wrap Tab/Shift+Tab at the first/last focusable inside a dialog root
 * (extracted from QuickLook, shared with InspectorHost sheets #25).
 * No-op for other keys, a missing root, or a root with no focusables.
 */
export function wrapTabWithin(
	event: KeyboardEvent,
	root: HTMLElement | null
): void {
	if (event.key !== 'Tab' || !root) {
		return;
	}
	const focusable = focusableWithin(root);
	const [first] = focusable;
	const last = focusable.at(-1);
	if (!(first && last)) {
		return;
	}
	if (event.shiftKey && document.activeElement === first) {
		event.preventDefault();
		last.focus();
	} else if (!event.shiftKey && document.activeElement === last) {
		event.preventDefault();
		first.focus();
	}
}
