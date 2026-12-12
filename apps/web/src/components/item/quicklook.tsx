import type { ItemResponse } from '@nagame/api-client';
import { IconX } from '@tabler/icons-react';
import { useEffect, useRef } from 'react';
import { ItemPreview } from '@/components/item/item-preview';
import { Button } from '@/components/ui/button';
import { en } from '@/lib/en';

type QuickLookProps = {
	item: ItemResponse;
	onClose: () => void;
};

/** Focusable descendants of the dialog, for the Tab trap. */
function focusableWithin(root: HTMLElement): HTMLElement[] {
	return [
		...root.querySelectorAll<HTMLElement>(
			'button:not([disabled]), [href], input:not([disabled]), select, textarea, [tabindex]:not([tabindex="-1"])'
		),
	];
}

/**
 * Space QuickLook overlay (#12): immersive preview on the stage token with
 * any docked inspector left visible (the ≥1280 layout reserves its width),
 * Esc to close, Tab trapped inside, focus returned to the opener (the
 * originating gallery tile or detail trigger) on close.
 */
function QuickLookOverlay({ item, onClose }: QuickLookProps) {
	const dialogRef = useRef<HTMLElement>(null);
	const closeRef = useRef<HTMLButtonElement>(null);
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;

	useEffect(() => {
		const origin =
			document.activeElement instanceof HTMLElement
				? document.activeElement
				: null;
		closeRef.current?.focus();

		const onKeyDown = (event: KeyboardEvent) => {
			if (event.key === 'Escape') {
				event.preventDefault();
				onCloseRef.current();
				return;
			}
			if (event.key !== 'Tab') {
				return;
			}
			const root = dialogRef.current;
			if (!root) {
				return;
			}
			const focusable = focusableWithin(root);
			const [first] = focusable;
			const last = focusable.at(-1);
			if (!(first && last)) {
				return;
			}
			if (event.shiftKey && document.activeElement === first) {
				event.preventDefault();
				last.focus();
			} else if (!event.shiftKey && document.activeElement === last) {
				event.preventDefault();
				first.focus();
			}
		};
		window.addEventListener('keydown', onKeyDown);
		return () => {
			window.removeEventListener('keydown', onKeyDown);
			origin?.focus();
		};
	}, []);

	return (
		<section
			aria-label={`${en.quickLook.label}: ${item.title || en.gallery.itemTitleFallback}`}
			className='bg-stage fixed inset-0 z-50 overflow-y-auto min-[1280px]:right-80'
			ref={dialogRef}
			role='dialog'
		>
			<div className='flex items-start justify-between gap-2 p-3'>
				<h2 className='min-w-0 truncate text-sm font-medium'>
					{item.title || en.gallery.itemTitleFallback}
				</h2>
				<Button
					aria-label={en.quickLook.close}
					onClick={onClose}
					ref={closeRef}
					size='icon-sm'
					type='button'
					variant='ghost'
				>
					<IconX aria-hidden='true' className='size-4' />
				</Button>
			</div>
			<div className='px-4 pb-6'>
				<ItemPreview item={item} />
			</div>
		</section>
	);
}

export { QuickLookOverlay };
