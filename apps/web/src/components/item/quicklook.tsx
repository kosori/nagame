import type { ItemResponse } from '@nagame/api-client';
import { IconX } from '@tabler/icons-react';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import {
	InspectorHost,
	InspectorPanel,
	useInspectorMode,
} from '@/components/item/inspector';
import { ItemPreview } from '@/components/item/item-preview';
import { Button } from '@/components/ui/button';
import { itemQueryOptions } from '@/lib/api';
import { en } from '@/lib/en';

type QuickLookProps = {
	item: ItemResponse;
	onClose: () => void;
	/** Detail page hook: forwarded to the docked inspector's trash action. */
	onItemTrashed?: (itemId: string) => void;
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
 * Space QuickLook overlay (#12): immersive preview on the stage token.
 * At ≥1280 (docked mode) the overlay also hosts the QuickLook Item's own
 * inspector — the same InspectorHost/Panel as the detail view, fed by the
 * live detail query so edits round-trip — beside the preview ("Properties
 * stay on, right"); below that width it stays preview-only. Esc to close,
 * Tab trapped inside, focus returned to the opener (the originating
 * gallery tile or detail trigger) on close.
 */
function QuickLookOverlay({ item, onClose, onItemTrashed }: QuickLookProps) {
	const dialogRef = useRef<HTMLElement>(null);
	const closeRef = useRef<HTMLButtonElement>(null);
	const onCloseRef = useRef(onClose);
	onCloseRef.current = onClose;
	const mode = useInspectorMode();
	const docked = mode === 'docked';
	const liveItem = useQuery({
		...itemQueryOptions(item.id),
		enabled: docked,
	});
	const inspectorItem = liveItem.data ?? item;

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
			className='bg-stage fixed inset-0 z-50 flex overflow-hidden'
			ref={dialogRef}
			role='dialog'
		>
			<div className='min-w-0 flex-1 overflow-y-auto'>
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
			</div>
			{docked ? (
				<InspectorHost mode='docked' onClose={onClose} open>
					<InspectorPanel
						items={[inspectorItem]}
						onItemTrashed={onItemTrashed}
					/>
				</InspectorHost>
			) : null}
		</section>
	);
}

export { QuickLookOverlay };
