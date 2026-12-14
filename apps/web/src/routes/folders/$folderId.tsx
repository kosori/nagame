import { createFileRoute, redirect } from '@tanstack/react-router';
import { requireAuth } from '@/lib/auth-gate';
import { toSearchParams } from '@/lib/search-params';

/**
 * Folder view: a path alias for the gallery scoped to one Folder via
 * the `folder` search param (subtree scope in the Query AST).
 */
export const Route = createFileRoute('/folders/$folderId')({
	beforeLoad: async ({ context, params, location }) => {
		await requireAuth(context.queryClient, location.href);
		throw redirect({
			to: '/',
			search: toSearchParams({
				q: '',
				tags: [],
				folder: params.folderId,
				folderScope: 'subtree',
				sort: 'created_desc',
				view: 'gallery',
			}),
		});
	},
});
