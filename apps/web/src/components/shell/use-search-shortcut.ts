import type * as React from 'react';
import { useEffect } from 'react';

/** Is the keyboard target a form field where `/` should type, not focus search? */
function isFormTarget(target: EventTarget | null): boolean {
	return (
		target instanceof HTMLElement &&
		Boolean(target.closest('input, textarea, select, [contenteditable="true"]'))
	);
}

/**
 * Global `/` shortcut: focus and select the search field unless the user
 * is already typing somewhere. Shared by the library and Trash (#63), so
 * the key works wherever search exists.
 */
export function useSearchShortcut(
	ref: React.RefObject<HTMLInputElement | null>
): void {
	useEffect(() => {
		function onKeyDown(event: KeyboardEvent): void {
			if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) {
				return;
			}
			if (isFormTarget(event.target)) {
				return;
			}
			event.preventDefault();
			ref.current?.focus();
			ref.current?.select();
		}
		window.addEventListener('keydown', onKeyDown);
		return () => {
			window.removeEventListener('keydown', onKeyDown);
		};
	}, [ref]);
}
