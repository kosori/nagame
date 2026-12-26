import { Checkbox as CheckboxPrimitive } from '@base-ui/react/checkbox';
import { IconCheck } from '@tabler/icons-react';
import { cn } from 'cn';
import type * as React from 'react';

/**
 * Thin Base UI Checkbox wrapper: a 16px control that fills with the
 * primary token when checked, so it never relies on colour alone.
 */
function Checkbox({
	className,
	...props
}: React.ComponentProps<typeof CheckboxPrimitive.Root>) {
	return (
		<CheckboxPrimitive.Root
			className={cn(
				'border-input focus-visible:ring-ring data-checked:border-primary data-checked:bg-primary data-checked:text-primary-foreground flex size-4 shrink-0 items-center justify-center rounded-[min(var(--radius-inner),4px)] border outline-none focus-visible:ring-2',
				className
			)}
			{...props}
		>
			<CheckboxPrimitive.Indicator className='flex items-center justify-center'>
				<IconCheck aria-hidden='true' className='size-3' />
			</CheckboxPrimitive.Indicator>
		</CheckboxPrimitive.Root>
	);
}

export { Checkbox };
