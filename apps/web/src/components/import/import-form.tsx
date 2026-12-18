import type { FolderResponse } from '@nagame/api-client';
import { useQueryClient } from '@tanstack/react-query';
import type * as React from 'react';
import { useCallback, useState } from 'react';
import { Button } from '@/components/ui/button';
import type { UploadProgress } from '@/lib/api';
import { ImportUploadError, uploadFileWithProgress } from '@/lib/api';
import { en } from '@/lib/en';
import { beginImport } from '@/lib/import-activity';
import type { ImportFailure } from '@/lib/import-upload';
import { importFailures, importSummaryLine } from '@/lib/import-upload';
import { formatBytes } from '@/lib/inspector';

/** Outcome of one finished batch, for callers that react to it (#60). */
export type ImportSettled = { failed: number; total: number };

type ImportFormProps = {
	folders: readonly FolderResponse[];
	/** Called once a batch has uploaded, failed and invalidated (never before). */
	onSettled?: (outcome: ImportSettled) => void;
};

type UploadRow = {
	id: number;
	name: string;
	size: number;
	loaded: number;
	status: 'queued' | 'uploading' | 'done' | 'failed';
	summary?: string;
	failures: ImportFailure[];
};

let nextId = 0;

/** Endpoint per file: archives ride the zip importer, everything else single-file. */
function endpointFor(file: File): '/imports/upload' | '/imports/zip' {
	return file.name.toLowerCase().endsWith('.zip')
		? '/imports/zip'
		: '/imports/upload';
}

/** One per-file failure reason, mapped from the API detail when known. */
function failureReason(error: unknown): string {
	if (error instanceof ImportUploadError && error.detail === 'invalid_folder') {
		return en.importPage.invalidFolder;
	}
	return en.importPage.failed;
}

const progressBarClass = 'rounded-chip bg-muted mt-2 h-2 overflow-hidden';

/** One chosen file before Start: name + size, removable pre-start. */
function ChosenFileRow({
	file,
	onRemove,
}: {
	file: File;
	onRemove: (file: File) => void;
}) {
	const onClick = useCallback(() => {
		onRemove(file);
	}, [file, onRemove]);
	return (
		<li className='border-border rounded-panel flex flex-wrap items-center gap-2 border p-3'>
			<span className='min-w-0 flex-1 truncate text-sm font-medium'>
				{file.name}
			</span>
			<span className='text-meta text-muted-foreground'>
				{formatBytes(file.size)}
			</span>
			<Button onClick={onClick} size='sm' type='button' variant='ghost'>
				{en.importPage.removeFile(file.name)}
			</Button>
		</li>
	);
}

/** One upload row: name, byte progress while active, result/failures after. */
function UploadRowView({ row }: { row: UploadRow }) {
	const percent =
		row.size > 0 ? Math.round(Math.min(1, row.loaded / row.size) * 100) : 0;
	const active = row.status === 'uploading' || row.status === 'queued';
	return (
		<li className='border-border rounded-panel border p-3'>
			<div className='flex flex-wrap items-center gap-2'>
				<span className='min-w-0 flex-1 truncate text-sm font-medium'>
					{row.name}
				</span>
				<span className='text-meta text-muted-foreground'>
					{formatBytes(row.size)}
				</span>
				<span className='text-meta'>{en.importPage[row.status]}</span>
			</div>
			{active ? (
				<>
					<div
						aria-valuemax={100}
						aria-valuemin={0}
						aria-valuenow={percent}
						className={progressBarClass}
						role='progressbar'
					>
						<div
							className='bg-primary h-full transition-[width]'
							style={{ width: `${percent}%` }}
						/>
					</div>
					<p className='text-meta text-muted-foreground mt-1 tabular-nums'>
						{en.importPage.bytesOf(
							formatBytes(row.loaded),
							formatBytes(row.size)
						)}
					</p>
				</>
			) : null}
			{row.summary ? <p className='text-meta mt-1'>{row.summary}</p> : null}
			{row.failures.length > 0 ? (
				<div className='mt-2'>
					<p className='text-meta text-destructive font-semibold'>
						{en.importPage.failuresTitle}
					</p>
					<ul className='mt-1 flex flex-col gap-0.5'>
						{row.failures.map((failure, index) => (
							<li
								className='text-destructive text-sm'
								key={`${failure.path}-${index}`}
							>
								{failure.path}
								{failure.reason ? ` — ${failure.reason}` : ''}
							</li>
						))}
					</ul>
				</div>
			) : null}
		</li>
	);
}

/**
 * Shared import form (#15, #60): the `/import` page and the gallery dialog
 * render this one form. Files upload sequentially through the real ingest
 * endpoints with per-file byte progress, a Save-to Folder path, per-file
 * failures and files-done-over-total batch progress. The whole batch
 * registers with the import-activity tracker, so a waiting PWA update can
 * never reload mid-import.
 */
export function ImportForm({ folders, onSettled }: ImportFormProps) {
	const queryClient = useQueryClient();
	const [files, setFiles] = useState<File[]>([]);
	const [rows, setRows] = useState<UploadRow[]>([]);
	const [running, setRunning] = useState(false);
	const [folder, setFolder] = useState('');
	const [inputEpoch, setInputEpoch] = useState(0);

	const onRemoveFile = useCallback((file: File) => {
		setFiles((current) => current.filter((candidate) => candidate !== file));
		// Remount the uncontrolled input so it no longer holds the removed file.
		setInputEpoch((epoch) => epoch + 1);
	}, []);

	const onFilesChange = useCallback(
		(event: React.ChangeEvent<HTMLInputElement>) => {
			setFiles(event.target.files ? [...event.target.files] : []);
			setRows([]);
		},
		[]
	);

	const onFolderChange = useCallback(
		(event: React.ChangeEvent<HTMLSelectElement>) => {
			setFolder(event.target.value);
		},
		[]
	);

	const patchRow = useCallback((id: number, patch: Partial<UploadRow>) => {
		setRows((current) =>
			current.map((row) => (row.id === id ? { ...row, ...patch } : row))
		);
	}, []);

	const onStart = useCallback(async () => {
		if (running || files.length === 0) {
			return;
		}
		setRunning(true);
		const endImport = beginImport();
		const target = folder || undefined;
		const initial: UploadRow[] = files.map((file) => {
			nextId += 1;
			return {
				id: nextId,
				name: file.name,
				size: file.size,
				loaded: 0,
				status: 'queued' as const,
				failures: [],
			};
		});
		setRows(initial);
		let failed = 0;
		try {
			for (const [index, file] of files.entries()) {
				const row = initial[index] as UploadRow;
				patchRow(row.id, { status: 'uploading' });
				const onProgress = (next: UploadProgress) => {
					patchRow(row.id, { loaded: next.loaded });
				};
				try {
					// biome-ignore lint/performance/noAwaitInLoops: uploads are sequential by design (one ingest at a time)
					const response = await uploadFileWithProgress(file, {
						endpoint: endpointFor(file),
						folder: target,
						onProgress,
					});
					patchRow(row.id, {
						status: 'done',
						loaded: row.size,
						summary: importSummaryLine(response),
						failures: importFailures(response),
					});
				} catch (error) {
					failed += 1;
					patchRow(row.id, {
						status: 'failed',
						failures: [{ path: file.name, reason: failureReason(error) }],
					});
				}
			}
			await queryClient.invalidateQueries();
		} finally {
			endImport();
			setRunning(false);
		}
		onSettled?.({ failed, total: files.length });
	}, [files, folder, onSettled, patchRow, queryClient, running]);

	const done = rows.filter(
		(row) => row.status === 'done' || row.status === 'failed'
	).length;

	return (
		<div className='flex flex-col'>
			<div className='flex flex-col gap-3 px-4 pt-3 pb-4'>
				<div className='flex flex-wrap items-center gap-3'>
					<label
						className='rounded-control border-border bg-background hover:bg-muted focus-within:border-ring inline-flex h-8 cursor-pointer items-center gap-1.5 border px-2.5 text-sm font-medium transition-colors'
						htmlFor='import-files'
					>
						{en.importPage.choose}
						<input
							accept='image/*,video/*,application/pdf,.zip,.svg,.gif'
							className='sr-only'
							id='import-files'
							key={inputEpoch}
							multiple
							onChange={onFilesChange}
							type='file'
						/>
					</label>
				</div>

				{rows.length > 0 ? (
					<p aria-live='polite' className='text-meta text-muted-foreground'>
						{en.importPage.batchProgress(done, rows.length)}
					</p>
				) : null}

				{rows.length === 0 && files.length === 0 ? (
					<p className='text-muted-foreground text-sm'>{en.importPage.empty}</p>
				) : rows.length === 0 ? (
					<div className='flex flex-col gap-2'>
						<p className='text-meta text-muted-foreground font-medium'>
							{en.importPage.chosen}
						</p>
						<ul className='flex flex-col gap-2'>
							{files.map((file) => (
								<ChosenFileRow
									file={file}
									key={`${file.name}-${file.size}-${file.lastModified}`}
									onRemove={onRemoveFile}
								/>
							))}
						</ul>
					</div>
				) : (
					<ul className='flex flex-col gap-2'>
						{rows.map((row) => (
							<UploadRowView key={row.id} row={row} />
						))}
					</ul>
				)}
			</div>

			<div className='bg-muted border-border flex flex-wrap items-center gap-3 border-t px-4 py-3'>
				<label
					className='text-meta text-muted-foreground font-medium'
					htmlFor='import-folder'
				>
					{en.importPage.saveTo}
				</label>
				<select
					className='rounded-control border-input focus-visible:border-ring h-8 w-[212px] max-w-full border bg-transparent px-2.5 text-sm outline-none'
					disabled={running}
					id='import-folder'
					onChange={onFolderChange}
					value={folder}
				>
					<option value=''>{en.importPage.folderRoot}</option>
					{folders.map((candidate) => (
						<option key={candidate.id} value={candidate.path}>
							{candidate.path}
						</option>
					))}
				</select>
				<Button
					className='ml-auto'
					disabled={running || files.length === 0}
					onClick={onStart}
					type='button'
				>
					{running ? en.importPage.importing : en.importPage.start}
				</Button>
			</div>
		</div>
	);
}
