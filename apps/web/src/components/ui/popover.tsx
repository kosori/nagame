import { Popover as PopoverPrimitive } from '@base-ui/react/popover';
import { cn } from 'cn';
import type * as React from 'react';

/** Thin Base UI Popover wrapper: root state only, no styling opinions. */
function Popover(props: React.ComponentProps<typeof PopoverPrimitive.Root>) {
	return <PopoverPrimitive.Root {...props} />;
}

/** The button that owns the popover open state. */
function PopoverTrigger(
	props: React.ComponentProps<typeof PopoverPrimitive.Trigger>
) {
	return <PopoverPrimitive.Trigger {...props} />;
}

type PopoverContentProps = React.ComponentProps<
	typeof PopoverPrimitive.Popup
> & {
	align?: React.ComponentProps<typeof PopoverPrimitive.Positioner>['align'];
	side?: React.ComponentProps<typeof PopoverPrimitive.Positioner>['side'];
};

/**
 * Portal + positioner + themed popup panel. Base UI returns focus to the
 * trigger on Esc/outside press and drives keyboard navigation inside.
 */
function PopoverContent({
	align = 'start',
	className,
	children,
	side = 'bottom',
	...props
}: PopoverContentProps) {
	return (
		<PopoverPrimitive.Portal>
			<PopoverPrimitive.Positioner
				align={align}
				className='z-50'
				side={side}
				sideOffset={6}
			>
				<PopoverPrimitive.Popup
					className={cn(
						'border-border bg-popover text-popover-foreground rounded-panel border p-2 shadow-lg outline-none',
						className
					)}
					{...props}
				>
					{children}
				</PopoverPrimitive.Popup>
			</PopoverPrimitive.Positioner>
		</PopoverPrimitive.Portal>
	);
}

export { Popover, PopoverContent, PopoverTrigger };
