import type { TrashPreviewResponse } from '@nagame/api-client';
import type * as React from 'react';
import { useCallback, useEffect, useState } from 'react';
import { Button } from '@/components/ui/button';
import {
	Dialog,
	DialogContent,
	DialogDescription,
	DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { en } from '@/lib/en';
import { formatBytes } from '@/lib/inspector';
import { canEmptyTrash, trashPreviewCounts } from '@/lib/trash';

const CONFIRM_ID = 'empty-trash-confirm';

/** Error text id for the type-to-confirm field when the token mismatches. */
const CONFIRM_ERROR_ID = 'empty-trash-confirm-error';

type EmptyTrashDialogProps = {
	open: boolean;
	onOpenChange: (open: boolean) => void;
	preview?: TrashPreviewResponse;
	/** Owner-confirmed permanent deletion; rejection keeps the dialog open. */
	onConfirm: (confirm: string) => Promise<void>;
};

/**
 * Empty-trash confirmation (#62): preview counts, the exact lowercase
 * `empty` token, and a form so Enter validates instead of doing nothing.
 * Validation and API errors stay inside the dialog, which never closes on
 * failure.
 */
export function EmptyTrashDialog({
	open,
	onOpenChange,
	preview,
	onConfirm,
}: EmptyTrashDialogProps) {
	const [typed, setTyped] = useState('');
	const [mismatch, setMismatch] = useState(false);
	const [failed, setFailed] = useState(false);
	const [pending, setPending] = useState(false);
	const counts = trashPreviewCounts(preview);

	useEffect(() => {
		if (!open) {
			return;
		}
		setTyped('');
		setMismatch(false);
		setFailed(false);
		setPending(false);
	}, [open]);

	const onSubmit = useCallback(
		async (event: React.FormEvent<HTMLFormElement>) => {
			event.preventDefault();
			if (pending) {
				return;
			}
			setFailed(false);
			if (!canEmptyTrash(typed, counts.trashedCount)) {
				setMismatch(true);
				return;
			}
			setMismatch(false);
			setPending(true);
			try {
				await onConfirm(typed);
				onOpenChange(false);
			} catch {
				setFailed(true);
			} finally {
				setPending(false);
			}
		},
		[counts.trashedCount, onConfirm, onOpenChange, pending, typed]
	);

	const onChange = useCallback((event: React.ChangeEvent<HTMLInputElement>) => {
		setTyped(event.target.value);
		setMismatch(false);
	}, []);
	const onCancel = useCallback(() => {
		onOpenChange(false);
	}, [onOpenChange]);

	return (
		<Dialog onOpenChange={onOpenChange} open={open}>
			<DialogContent>
				<DialogTitle>{en.trash.emptyTrashTitle}</DialogTitle>
				<DialogDescription>{en.trash.emptyTrashBody}</DialogDescription>
				<div className='text-meta text-muted-foreground flex flex-col gap-1'>
					<span>
						{en.trash.previewTotal(
							counts.trashedCount,
							formatBytes(counts.trashedBytes)
						)}
					</span>
					<span>{en.trash.previewEligible(counts.eligibleCount)}</span>
				</div>
				<form className='flex flex-col gap-2' onSubmit={onSubmit}>
					<label className='flex flex-col gap-1' htmlFor={CONFIRM_ID}>
						<span className='text-meta text-muted-foreground'>
							{en.trash.confirmLabel}
						</span>
						<Input
							aria-describedby={mismatch ? CONFIRM_ERROR_ID : undefined}
							aria-invalid={mismatch || undefined}
							autoComplete='off'
							id={CONFIRM_ID}
							onChange={onChange}
							placeholder={en.trash.confirmPlaceholder}
							value={typed}
						/>
					</label>
					{mismatch ? (
						<p
							className='text-destructive text-sm'
							id={CONFIRM_ERROR_ID}
							role='alert'
						>
							{en.trash.confirmMismatch}
						</p>
					) : null}
					{failed ? (
						<p className='text-destructive text-sm' role='alert'>
							{en.trash.emptyFailed}
						</p>
					) : null}
					<div className='flex justify-end gap-2'>
						<Button
							disabled={pending}
							onClick={onCancel}
							size='lg'
							type='button'
							variant='outline'
						>
							{en.search.cancel}
						</Button>
						<Button
							disabled={pending}
							size='lg'
							type='submit'
							variant='destructive'
						>
							{pending ? en.trash.emptying : en.trash.emptyTrash}
						</Button>
					</div>
				</form>
			</DialogContent>
		</Dialog>
	);
}
