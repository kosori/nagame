import { IconChevronDown } from '@tabler/icons-react';
import { cn } from 'cn';
import type * as React from 'react';
import { importFooterHeight, inspectorFieldHeight } from '@/lib/control';

type SelectProps = React.SelectHTMLAttributes<HTMLSelectElement> & {
	controlSize?: 'default' | 'lg';
};

/**
 * Native `<select>` wrapper with a decorative chevron and a shared height
 * scale (32 px default, 36 px `lg`). Native is deliberate: e2e selects the
 * real control (`#import-folder`) and inherits the native combobox role.
 * Layout/size classes (`width`, `margin`) land on the wrapper, since the
 * chevron is positioned against it; field classes land on the `<select>`.
 */
function Select({
	className,
	children,
	controlSize = 'default',
	...props
}: SelectProps) {
	return (
		<div className={cn('relative', className)}>
			<select
				className={cn(
					'border-input focus-visible:border-ring focus-visible:ring-ring/50 disabled:bg-input/50 aria-invalid:border-destructive aria-invalid:ring-destructive/20 rounded-control w-full min-w-0 appearance-none border bg-transparent py-1 pr-8 pl-2.5 text-base transition-colors outline-none focus-visible:ring-2 disabled:pointer-events-none disabled:cursor-not-allowed disabled:opacity-50 aria-invalid:ring-2 md:text-sm',
					controlSize === 'lg' ? importFooterHeight : inspectorFieldHeight
				)}
				data-slot='select'
				{...props}
			>
				{children}
			</select>
			<IconChevronDown
				aria-hidden='true'
				className='text-muted-foreground pointer-events-none absolute top-1/2 right-2 size-3.5 -translate-y-1/2'
			/>
		</div>
	);
}

export { Select };
