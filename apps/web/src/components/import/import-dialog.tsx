import type { FolderResponse } from '@nagame/api-client';
import { IconX } from '@tabler/icons-react';
import { useCallback } from 'react';
import { buttonVariants } from '@/components/ui/button';
import {
	Dialog,
	DialogClose,
	DialogContent,
	DialogDescription,
	DialogTitle,
} from '@/components/ui/dialog';
import { en } from '@/lib/en';
import { cn } from '@/lib/utils';
import type { ImportSettled } from './import-form';
import { ImportForm } from './import-form';

export type ImportDialogProps = {
	open: boolean;
	onOpenChange: (open: boolean) => void;
	folders: readonly FolderResponse[];
};

/**
 * Import dialog (#60): the `/import` form over the gallery. A batch with no
 * failures closes the dialog (the form has already invalidated library and
 * trash queries); a batch with failures stays open so they can be read.
 */
export function ImportDialog({
	open,
	onOpenChange,
	folders,
}: ImportDialogProps) {
	const onSettled = useCallback(
		(outcome: ImportSettled) => {
			if (outcome.failed === 0) {
				onOpenChange(false);
			}
		},
		[onOpenChange]
	);

	return (
		<Dialog onOpenChange={onOpenChange} open={open}>
			<DialogContent className='w-[min(520px,calc(100vw-2rem))] gap-0 overflow-hidden p-0'>
				<div className='border-border flex items-center justify-between gap-2 border-b px-4 py-3'>
					<DialogTitle>{en.importPage.dialogTitle}</DialogTitle>
					<DialogClose
						aria-label={en.importPage.close}
						className={cn(
							buttonVariants({ size: 'icon-sm', variant: 'ghost' })
						)}
						title={en.importPage.close}
						type='button'
					>
						<IconX aria-hidden='true' className='size-4' />
					</DialogClose>
				</div>
				<div className='flex flex-col gap-1 px-4 pt-4'>
					<h2 className='text-[15px] font-semibold'>{en.importPage.title}</h2>
					<DialogDescription>{en.importPage.body}</DialogDescription>
				</div>
				<ImportForm folders={folders} onSettled={onSettled} />
			</DialogContent>
		</Dialog>
	);
}
