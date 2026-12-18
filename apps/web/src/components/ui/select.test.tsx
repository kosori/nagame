// @vitest-environment jsdom
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Select } from './select';

(
	globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }
).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLElement | null = null;
let root: ReturnType<typeof createRoot> | null = null;

/** Mount a controlled Select with two options and return its container. */
function mount(
	props: Partial<Parameters<typeof Select>[0]> = {},
	onChange = vi.fn()
): HTMLElement {
	container = document.createElement('div');
	document.body.appendChild(container);
	root = createRoot(container);
	act(() => {
		root?.render(
			<Select
				aria-label='Save to'
				id='import-folder'
				onChange={onChange}
				value=''
				{...props}
			>
				<option value=''>Library (no folder)</option>
				<option value='Trips'>Trips</option>
			</Select>
		);
	});
	return container;
}

/** The native select rendered inside the wrapper. */
function selectOf(mounted: HTMLElement): HTMLSelectElement {
	const select = mounted.querySelector<HTMLSelectElement>('select');
	if (!select) {
		throw new Error('expected a native select');
	}
	return select;
}

afterEach(() => {
	act(() => {
		root?.unmount();
	});
	container?.remove();
	container = null;
	root = null;
});

describe('Select (#68)', () => {
	it('renders a native select that forwards id, aria-label and value', () => {
		const mounted = mount({ value: 'Trips' });
		const select = selectOf(mounted);
		expect(select.id).toBe('import-folder');
		expect(select.getAttribute('aria-label')).toBe('Save to');
		expect(select.value).toBe('Trips');
		expect(select.options).toHaveLength(2);
	});

	it('forwards option changes through onChange', () => {
		const onChange = vi.fn();
		const mounted = mount({}, onChange);
		const select = selectOf(mounted);
		act(() => {
			select.value = 'Trips';
			select.dispatchEvent(new Event('change', { bubbles: true }));
		});
		expect(onChange).toHaveBeenCalledTimes(1);
		const event = onChange.mock.calls[0]?.[0] as Event | undefined;
		expect(event?.target).toBe(select);
	});

	it('renders an aria-hidden chevron that cannot take pointer events', () => {
		const mounted = mount();
		const chevron = mounted.querySelector<SVGElement>(
			'svg[aria-hidden="true"]'
		);
		if (!chevron) {
			throw new Error('expected a chevron');
		}
		const className = chevron.getAttribute('class') ?? '';
		expect(className).toContain('pointer-events-none');
		expect(className).toContain('absolute');
		expect(className).toContain('top-1/2');
		expect(className).toContain('right-2');
		expect(className).toContain('size-3.5');
		expect(className).toContain('-translate-y-1/2');
	});

	it('is 32 px by default and 36 px at lg, with appearance-none and chevron padding', () => {
		const defaultSelect = selectOf(mount());
		const defaultClass = defaultSelect.getAttribute('class') ?? '';
		expect(defaultClass).toContain('h-8');
		expect(defaultClass).not.toContain('h-9');
		expect(defaultClass).toContain('appearance-none');
		// Left inset matches the input recipe; right reserves the chevron.
		expect(defaultClass).toContain('pl-2.5');
		expect(defaultClass).toContain('pr-8');

		act(() => {
			root?.unmount();
		});
		container?.remove();
		const lgSelect = selectOf(mount({ controlSize: 'lg' }));
		expect(lgSelect.getAttribute('class')).toContain('h-9');
		expect(lgSelect.getAttribute('class')).not.toContain('h-8');
	});

	it('forwards disabled and merges className onto the wrapper', () => {
		const mounted = mount({ className: 'ml-auto w-[212px]', disabled: true });
		expect(selectOf(mounted).disabled).toBe(true);
		const wrapper = mounted.firstElementChild;
		expect(wrapper?.getAttribute('class')).toContain('ml-auto');
		expect(wrapper?.getAttribute('class')).toContain('w-[212px]');
	});
});
