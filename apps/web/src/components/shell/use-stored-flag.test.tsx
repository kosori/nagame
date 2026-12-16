// @vitest-environment jsdom
import { act, useCallback } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';
import { readStoredFlag } from '@/lib/shell';
import { useStoredFlag } from './use-stored-flag';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

const KEY = 'nagame.test-flag';

function Probe({ fallback }: { fallback: boolean }) {
	const [value, setValue] = useStoredFlag(KEY, fallback);
	const onClick = useCallback(() => {
		setValue(!value);
	}, [setValue, value]);
	return (
		<button onClick={onClick} type='button'>
			{String(value)}
		</button>
	);
}

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

function mount(fallback: boolean): HTMLButtonElement {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	act(() => {
		root?.render(<Probe fallback={fallback} />);
	});
	const button = container.querySelector('button');
	if (!button) {
		throw new Error('probe did not render');
	}
	return button;
}

afterEach(() => {
	act(() => {
		root?.unmount();
	});
	container?.remove();
	container = null;
	root = null;
	window.localStorage.clear();
});

describe('useStoredFlag (#56)', () => {
	it('starts from the fallback when nothing is stored', () => {
		expect(mount(true).textContent).toBe('true');
	});

	it('wins over the fallback once a value is stored', () => {
		window.localStorage.setItem(KEY, 'false');
		expect(mount(true).textContent).toBe('false');
	});

	it('persists every change so the layout survives a reload', () => {
		const button = mount(false);
		act(() => {
			button.click();
		});
		expect(button.textContent).toBe('true');
		expect(readStoredFlag(KEY)).toBe(true);
	});
});
