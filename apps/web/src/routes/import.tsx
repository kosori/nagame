import { useQueryClient } from '@tanstack/react-query';
import { createFileRoute, Link } from '@tanstack/react-router';
import type * as React from 'react';
import { useCallback, useState } from 'react';
import { Button } from '@/components/ui/button';
import { uploadFileWithProgress } from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';
import { beginImport } from '@/lib/import-activity';
import type { ImportFailure } from '@/lib/import-upload';
import { importFailures, importSummaryLine } from '@/lib/import-upload';
import { formatBytes } from '@/lib/inspector';

/** Import route (#15): web upload secondary path with progress + failures. */
export const Route = createFileRoute('/import')({
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: ImportPage,
});

type UploadRow = {
	id: number;
	name: string;
	size: number;
	progress: number;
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

/** One upload row: name, progress bar while active, result/failures after. */
function UploadRowView({ row }: { row: UploadRow }) {
	const percent = Math.round(row.progress * 100);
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
			{row.status === 'uploading' || row.status === 'queued' ? (
				<div
					aria-valuemax={100}
					aria-valuemin={0}
					aria-valuenow={percent}
					className='rounded-chip bg-muted mt-2 h-2 overflow-hidden'
					role='progressbar'
				>
					<div
						className='bg-primary h-full transition-[width]'
						style={{ width: `${percent}%` }}
					/>
				</div>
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
 * Web import (#15): sequential per-file uploads through the real
 * ingest endpoints (progress per row, per-file failure list reachable
 * in-page). The whole batch registers with the import-activity
 * tracker, so a waiting PWA update can never reload mid-import.
 */
function ImportPage() {
	const queryClient = useQueryClient();
	const [files, setFiles] = useState<File[]>([]);
	const [rows, setRows] = useState<UploadRow[]>([]);
	const [running, setRunning] = useState(false);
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
		const initial: UploadRow[] = files.map((file) => {
			nextId += 1;
			return {
				id: nextId,
				name: file.name,
				size: file.size,
				progress: 0,
				status: 'queued' as const,
				failures: [],
			};
		});
		setRows(initial);
		try {
			for (const [index, file] of files.entries()) {
				const row = initial[index] as UploadRow;
				patchRow(row.id, { status: 'uploading' });
				try {
					// biome-ignore lint/performance/noAwaitInLoops: uploads are sequential by design (one ingest at a time)
					const response = await uploadFileWithProgress(
						file,
						endpointFor(file),
						(progress) => {
							patchRow(row.id, { progress });
						}
					);
					patchRow(row.id, {
						status: 'done',
						progress: 1,
						summary: importSummaryLine(response),
						failures: importFailures(response),
					});
				} catch {
					patchRow(row.id, {
						status: 'failed',
						failures: [{ path: file.name, reason: en.importPage.failed }],
					});
				}
			}
			await queryClient.invalidateQueries();
		} finally {
			endImport();
			setRunning(false);
		}
	}, [files, patchRow, queryClient, running]);

	return (
		<main className='mx-auto flex w-full max-w-3xl flex-col gap-4 p-4 sm:p-6'>
			<Link className='text-primary w-fit text-sm hover:underline' to='/'>
				{en.importPage.back}
			</Link>
			<h1 className='text-xl font-semibold'>{en.importPage.title}</h1>
			<p className='text-muted-foreground max-w-prose text-sm'>
				{en.importPage.body}
			</p>
			<div className='flex flex-wrap items-center gap-3'>
				<label
					className='rounded-control border-input focus-within:border-ring flex items-center gap-2 border px-3 py-1.5 text-sm'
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
				<Button
					disabled={running || files.length === 0}
					onClick={onStart}
					type='button'
				>
					{running ? en.importPage.importing : en.importPage.start}
				</Button>
			</div>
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
		</main>
	);
}
