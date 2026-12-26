import type { ItemResponse } from '@nagame/api-client';
import { IconDownload, IconX } from '@tabler/icons-react';
import { useQuery } from '@tanstack/react-query';
import { useEffect, useRef } from 'react';
import {
	InspectorHost,
	InspectorPanel,
	useInspectorMode,
} from '@/components/item/inspector';
import { ItemPreview } from '@/components/item/item-preview';
import { Button, buttonVariants } from '@/components/ui/button';
import { downloadUrl, itemQueryOptions } from '@/lib/api';
import { en } from '@/lib/en';
import { wrapTabWithin } from '@/lib/focus-trap';
import { itemMetaLine } from '@/lib/inspector';
import { cn } from '@/lib/utils';

type QuickLookProps = {
	item: ItemResponse;
	onClose: () => void;
	/** Detail page hook: forwarded to the docked inspector's trash action. */
	onItemTrashed?: (itemId: string) => void;
};

/**
 * Space QuickLook overlay (#12/#64): immersive preview on the stage token
 * with title, meta and a Download original link. At ≥1280 (docked mode)
 * the overlay also hosts the QuickLook Item's own inspector — the same
 * InspectorHost/Panel as the detail view, fed by the live detail query so
 * edits round-trip — beside the preview ("Properties stay on, right");
 * below that width it stays preview-only. No zoom, fit/percentage,
 * position counter or prev/next chrome. Esc to close, Tab trapped inside,
 * focus returned to the opener (the originating gallery tile or detail
 * trigger) on close.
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
			wrapTabWithin(event, dialogRef.current);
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
					<div className='flex min-w-0 flex-col gap-0.5'>
						<h2 className='min-w-0 truncate text-sm font-medium'>
							{item.title || en.gallery.itemTitleFallback}
						</h2>
						<p className='text-meta text-muted-foreground truncate'>
							{itemMetaLine(item)}
						</p>
					</div>
					<div className='flex shrink-0 items-center gap-1'>
						<a
							className={cn(buttonVariants({ size: 'sm', variant: 'outline' }))}
							download
							href={downloadUrl(item.id)}
						>
							<IconDownload aria-hidden='true' className='size-4' />
							{en.detail.downloadOriginal}
						</a>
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
				</div>
				<div className='px-4 pb-6'>
					<div className='rounded-panel bg-stage border-border border p-4'>
						<ItemPreview item={item} />
					</div>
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
