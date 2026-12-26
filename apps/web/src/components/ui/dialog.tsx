import { Dialog as DialogPrimitive } from '@base-ui/react/dialog';
import { cn } from 'cn';
import type * as React from 'react';

/** Thin Base UI Dialog wrapper: root state only, no styling opinions. */
function Dialog(props: React.ComponentProps<typeof DialogPrimitive.Root>) {
	return <DialogPrimitive.Root {...props} />;
}

/** The button that owns the dialog open state. */
function DialogTrigger(
	props: React.ComponentProps<typeof DialogPrimitive.Trigger>
) {
	return <DialogPrimitive.Trigger {...props} />;
}

type DialogContentProps = React.ComponentProps<typeof DialogPrimitive.Popup>;

/**
 * Portal + backdrop + centered popup panel. Base UI traps focus, closes on
 * Esc/backdrop press and returns focus to the trigger on close.
 */
function DialogContent({ className, children, ...props }: DialogContentProps) {
	return (
		<DialogPrimitive.Portal>
			<DialogPrimitive.Backdrop className='bg-scrim fixed inset-0 z-50' />
			<DialogPrimitive.Popup
				className={cn(
					'border-border bg-popover text-popover-foreground rounded-panel fixed top-1/2 left-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[min(32rem,calc(100vw-2rem))] -translate-x-1/2 -translate-y-1/2 flex-col gap-3 overflow-y-auto border p-4 shadow-lg outline-none',
					className
				)}
				{...props}
			>
				{children}
			</DialogPrimitive.Popup>
		</DialogPrimitive.Portal>
	);
}

/** The dialog heading; it labels the popup for assistive tech. */
function DialogTitle({
	className,
	...props
}: React.ComponentProps<typeof DialogPrimitive.Title>) {
	return (
		<DialogPrimitive.Title
			className={cn('text-base font-semibold', className)}
			{...props}
		/>
	);
}

/** Supporting text under the heading; wired as the popup description. */
function DialogDescription({
	className,
	...props
}: React.ComponentProps<typeof DialogPrimitive.Description>) {
	return (
		<DialogPrimitive.Description
			className={cn('text-muted-foreground text-sm', className)}
			{...props}
		/>
	);
}

/** A button that closes the dialog. */
function DialogClose(
	props: React.ComponentProps<typeof DialogPrimitive.Close>
) {
	return <DialogPrimitive.Close {...props} />;
}

export {
	Dialog,
	DialogClose,
	DialogContent,
	DialogDescription,
	DialogTitle,
	DialogTrigger,
};
