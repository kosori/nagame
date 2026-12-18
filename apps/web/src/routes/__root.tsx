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

/** Shown for unmatched paths (404): left-aligned themed block on the page ground. */
export function NotFoundComponent() {
	return (
		<main className='bg-background text-foreground min-h-dvh w-full'>
			<div className='mx-auto flex w-full max-w-5xl flex-col items-start gap-2 px-6 pt-24 pb-12'>
				<h1 className='text-xl font-semibold'>{en.notFound.title}</h1>
				<p className='text-muted-foreground text-sm'>{en.notFound.body}</p>
				<Link
					className='text-primary text-sm font-medium hover:underline'
					to='/'
				>
					{en.notFound.back}
				</Link>
			</div>
		</main>
	);
}
