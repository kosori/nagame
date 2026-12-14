import { isImportActive, whenImportIdle } from './import-activity';

/**
 * PWA registration + prompt-for-update glue (#15). The SW updates to
 * `waiting` on its own; the app only ever applies an update after the
 * user accepts the prompt AND no import is in flight — a reload is
 * never automatic, and is deferred (not dropped) during imports.
 */

/** Minimal structural view of a waiting registration (test-friendly). */
export type WaitingRegistration = {
	waiting: { postMessage: (message: unknown) => void } | null;
};

/** Post SKIP_WAITING to the waiting worker, when one exists. */
export function postSkipWaiting(registration: WaitingRegistration): boolean {
	if (!registration.waiting) {
		return false;
	}
	registration.waiting.postMessage({ type: 'SKIP_WAITING' });
	return true;
}

/**
 * Apply a waiting update once imports are idle: resolves immediately
 * when idle, otherwise waits for the import tracker to settle. The
 * caller flips its reload-on-controllerchange flag before awaiting.
 */
export async function applySwUpdateWhenIdle(
	registration: WaitingRegistration
): Promise<boolean> {
	if (isImportActive()) {
		await whenImportIdle();
	}
	return postSkipWaiting(registration);
}

/**
 * Register the SW (production builds only) and report each update that
 * reaches the `waiting` state. The first install (no controller yet)
 * is not an update, so it never prompts.
 */
export async function registerPwa(
	onWaiting: (registration: ServiceWorkerRegistration) => void
): Promise<void> {
	if (!('serviceWorker' in navigator && import.meta.env.PROD)) {
		return;
	}
	const registration = await navigator.serviceWorker.register('/sw.js');
	if (registration.waiting && navigator.serviceWorker.controller) {
		onWaiting(registration);
	}
	registration.addEventListener('updatefound', () => {
		const { installing } = registration;
		if (!installing) {
			return;
		}
		installing.addEventListener('statechange', () => {
			if (
				installing.state === 'installed' &&
				navigator.serviceWorker.controller
			) {
				onWaiting(registration);
			}
		});
	});
}
