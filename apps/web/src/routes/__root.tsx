import type { QueryClient } from '@tanstack/react-query';
import {
	createRootRouteWithContext,
	Link,
	Outlet,
} from '@tanstack/react-router';
import { JobsStatusWatcher } from '@/components/jobs-status-watcher';
import { OfflineBanner, PwaUpdatePrompt } from '@/components/pwa-update';
import { en } from '@/lib/en';

/** Root route: provides the QueryClient context to all routes. */
export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()(
	{
		component: RootComponent,
		notFoundComponent: NotFoundComponent,
	}
);

/** Root layout: offline banner + jobs watcher + PWA update prompt above every route. */
function RootComponent() {
	return (
		<>
			<OfflineBanner />
			<Outlet />
			<JobsStatusWatcher />
			<PwaUpdatePrompt />
		</>
	);
}

/** Shown for unmatched paths (404): themed on the page ground (#65). */
export function NotFoundComponent() {
	return (
		<main className='bg-background text-foreground flex min-h-dvh flex-col items-center justify-center gap-3 p-6 text-center'>
			<h1 className='text-xl font-semibold'>{en.notFound.title}</h1>
			<p className='text-muted-foreground max-w-prose text-sm'>
				{en.notFound.body}
			</p>
			<Link
				className='bg-accent text-accent-foreground rounded-control px-3 py-2 text-sm font-medium hover:underline'
				to='/'
			>
				{en.notFound.back}
			</Link>
		</main>
	);
}
