import type { RadioRootProps } from '@base-ui/react/radio';
import { Radio as RadioPrimitive } from '@base-ui/react/radio';
import type { RadioGroupProps } from '@base-ui/react/radio-group';
import { RadioGroup as RadioGroupPrimitive } from '@base-ui/react/radio-group';
import { cn } from 'cn';
import type * as React from 'react';

/** Thin Base UI RadioGroup wrapper: the group owns the selected value. */
function RadioGroup<Value>({ className, ...props }: RadioGroupProps<Value>) {
	return (
		<RadioGroupPrimitive
			className={cn('flex flex-col gap-0.5', className)}
			{...props}
		/>
	);
}

/** One radio row: checked rows take the accent fill, never a muted fill. */
function RadioGroupItem<Value>({
	className,
	children,
	...props
}: RadioRootProps<Value> & { children?: React.ReactNode }) {
	return (
		<RadioPrimitive.Root
			className={cn(
				'rounded-control text-muted-foreground hover:bg-muted-strong hover:text-foreground data-checked:bg-accent data-checked:text-accent-foreground flex h-8 w-full cursor-default items-center gap-2 px-2 text-sm outline-none',
				className
			)}
			{...props}
		>
			<RadioPrimitive.Indicator className='bg-primary size-2 rounded-full' />
			{children}
		</RadioPrimitive.Root>
	);
}

export { RadioGroup, RadioGroupItem };
