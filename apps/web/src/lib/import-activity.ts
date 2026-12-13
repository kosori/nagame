/**
 * Import-activity tracker (#15): counts in-flight web imports so the
 * PWA update prompt never triggers a reload mid-import. The import
 * page calls `beginImport()` for a whole batch and the returned end
 * function (idempotent) when the batch settles.
 */

let activeCount = 0;
const listeners = new Set<() => void>();

/** Notify subscribers after every count change. */
function emit(): void {
	for (const listener of listeners) {
		listener();
	}
}

/** True while at least one import batch is uploading/processing. */
export function isImportActive(): boolean {
	return activeCount > 0;
}

/** Mark an import batch active; returns its idempotent end function. */
export function beginImport(): () => void {
	activeCount += 1;
	emit();
	let ended = false;
	return () => {
		if (ended) {
			return;
		}
		ended = true;
		activeCount = Math.max(0, activeCount - 1);
		emit();
	};
}

/** Subscribe to import-activity changes; returns the unsubscribe function. */
export function subscribeImportActivity(listener: () => void): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}

/** Resolve once no import is active (immediately when already idle). */
export function whenImportIdle(): Promise<void> {
	if (!isImportActive()) {
		return Promise.resolve();
	}
	return new Promise((resolve) => {
		const off = subscribeImportActivity(() => {
			if (!isImportActive()) {
				off();
				resolve();
			}
		});
	});
}
