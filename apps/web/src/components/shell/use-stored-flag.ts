import type * as React from 'react';
import { useCallback, useState } from 'react';
import { readStoredFlag, writeStoredFlag } from '@/lib/shell';

type StoredFlagSetter = (
	value: boolean | ((current: boolean) => boolean)
) => void;

/** Stored value when present, else the caller's fallback. */
function initialFlag(key: string, fallback: boolean): boolean {
	return readStoredFlag(key, fallback);
}

/**
 * Local view state persisted in local storage: the sidebar rail, the
 * docked inspector collapse and the gallery captions survive a reload
 * without entering the URL or a query key (spec #53). Writes are
 * best-effort, so a storage failure degrades to a session-only layout
 * instead of breaking the shell.
 */
export function useStoredFlag(
	key: string,
	fallback = false
): [boolean, React.Dispatch<React.SetStateAction<boolean>>] {
	const [value, setValue] = useState(() => initialFlag(key, fallback));
	const setFlag = useCallback<StoredFlagSetter>(
		(next) => {
			setValue((current) => {
				const resolved = typeof next === 'function' ? next(current) : next;
				writeStoredFlag(key, resolved);
				return resolved;
			});
		},
		[key]
	);
	return [value, setFlag];
}
