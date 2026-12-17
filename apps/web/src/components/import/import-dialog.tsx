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
			<DialogContent>
				<div className='flex items-start justify-between gap-2'>
					<DialogTitle>{en.importPage.title}</DialogTitle>
					<DialogClose
						aria-label={en.importPage.close}
						className={buttonVariants({ size: 'icon-sm', variant: 'ghost' })}
						title={en.importPage.close}
						type='button'
					>
						<IconX aria-hidden='true' className='size-4' />
					</DialogClose>
				</div>
				<DialogDescription>{en.importPage.body}</DialogDescription>
				<ImportForm folders={folders} onSettled={onSettled} />
			</DialogContent>
		</Dialog>
	);
}
