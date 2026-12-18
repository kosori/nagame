import { useQuery } from '@tanstack/react-query';
import { createFileRoute, Link } from '@tanstack/react-router';
import { ImportForm } from '@/components/import/import-form';
import { foldersQueryOptions } from '@/lib/api';
import { requireAuth } from '@/lib/auth-gate';
import { en } from '@/lib/en';

/** Import route (#15): deep-linkable page sharing the dialog's form (#60). */
export const Route = createFileRoute('/import')({
	beforeLoad: async ({ context, location }) => {
		await requireAuth(context.queryClient, location.href);
	},
	component: ImportPage,
});

/** Import page: the shared form under its own heading and Back link. */
function ImportPage() {
	const folders = useQuery(foldersQueryOptions());

	return (
		<main className='mx-auto flex w-full max-w-3xl flex-col gap-4 p-4 sm:p-6'>
			<Link className='text-primary w-fit text-sm hover:underline' to='/'>
				{en.importPage.back}
			</Link>
			<h1 className='text-xl font-semibold'>{en.importPage.title}</h1>
			<p className='text-muted-foreground max-w-prose text-sm'>
				{en.importPage.body}
			</p>
			<div className='rounded-panel border-border bg-card overflow-hidden border'>
				<ImportForm folders={folders.data ?? []} />
			</div>
		</main>
	);
}
