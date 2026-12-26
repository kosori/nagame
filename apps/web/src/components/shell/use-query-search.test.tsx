// @vitest-environment jsdom
import { act, useCallback, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { QUERY_DEBOUNCE_MS, useQuerySearch } from './use-query-search';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

type Search = { q: string; type?: string };

type Navigate = (next: Search, replace: boolean) => void;

/** Last rendered hook handle, for calling applySearch/clearFilters. */
let latestHook: ReturnType<typeof useQuerySearch<Search>> | null = null;

/** URL-like host: the navigated search becomes the next `search` prop. */
function Probe({
	initial,
	onNavigate,
	onChange,
}: {
	initial: Search;
	onNavigate: Navigate;
	onChange: () => void;
}) {
	const [search, setSearch] = useState<Search>(initial);
	const navigate = useCallback<Navigate>(
		(next, replace) => {
			onNavigate(next, replace);
			setSearch(next);
		},
		[onNavigate]
	);
	const hook = useQuerySearch<Search>({
		clearPatch: () => ({ q: '', type: undefined }),
		onChange,
		onNavigate: navigate,
		search,
	});
	latestHook = hook;
	return <input onChange={hook.onQChange} value={hook.qInput} />;
}

type Harness = {
	input: () => HTMLInputElement;
	apply: (patch: Partial<Search>) => void;
	clear: () => void;
	unmount: () => void;
};

let harness: Harness | null = null;

/** Mount the hook with a controlled search and marker callbacks. */
function mount(
	initial: Search,
	onNavigate: Navigate,
	onChange = vi.fn()
): Harness {
	const container = document.createElement('div');
	document.body.appendChild(container);
	const root = createRoot(container);
	act(() => {
		root.render(
			<Probe initial={initial} onChange={onChange} onNavigate={onNavigate} />
		);
	});
	const mounted: Harness = {
		input: () => container.querySelector('input') as HTMLInputElement,
		apply: (patch) => {
			act(() => {
				latestHook?.applySearch(patch);
			});
		},
		clear: () => {
			act(() => {
				latestHook?.clearFilters();
			});
		},
		unmount: () => {
			act(() => {
				root.unmount();
			});
			container.remove();
		},
	};
	harness = mounted;
	return mounted;
}

/** Type into the input inside act(). */
function type(input: HTMLInputElement, value: string): void {
	act(() => {
		const setter = Object.getOwnPropertyDescriptor(
			HTMLInputElement.prototype,
			'value'
		)?.set;
		setter?.call(input, value);
		input.dispatchEvent(new Event('input', { bubbles: true }));
	});
}

afterEach(() => {
	harness?.unmount();
	harness = null;
	latestHook = null;
	vi.useRealTimers();
});

describe('useQuerySearch (#63 shared query input)', () => {
	it('debounces typing and navigates with replace once', () => {
		vi.useFakeTimers();
		const onNavigate = vi.fn();
		const { input } = mount({ q: '' }, onNavigate);
		type(input(), 'la');
		type(input(), 'lake');
		act(() => {
			vi.advanceTimersByTime(QUERY_DEBOUNCE_MS - 1);
		});
		expect(onNavigate).not.toHaveBeenCalled();
		act(() => {
			vi.advanceTimersByTime(1);
		});
		expect(onNavigate).toHaveBeenCalledTimes(1);
		expect(onNavigate).toHaveBeenCalledWith({ q: 'lake' }, true);
	});

	it('pushes history for a filter patch and reports the change', () => {
		const onNavigate = vi.fn();
		const onChange = vi.fn();
		const { apply } = mount({ q: 'lake' }, onNavigate, onChange);
		apply({ type: 'image' });
		expect(onChange).toHaveBeenCalledOnce();
		expect(onNavigate).toHaveBeenCalledWith(
			{ q: 'lake', type: 'image' },
			false
		);
	});

	it('clears the typed field and every filter through the patch', () => {
		vi.useFakeTimers();
		const onNavigate = vi.fn();
		const { clear, input } = mount({ q: 'lake', type: 'image' }, onNavigate);
		clear();
		expect(input().value).toBe('');
		expect(onNavigate).toHaveBeenCalledWith({ q: '', type: undefined }, false);
		// Clearing must not arm a second debounced navigation.
		act(() => {
			vi.advanceTimersByTime(QUERY_DEBOUNCE_MS);
		});
		expect(onNavigate).toHaveBeenCalledTimes(1);
	});
});
