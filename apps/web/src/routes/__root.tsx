import type { QueryClient } from '@tanstack/react-query';
import { createRootRouteWithContext, Outlet } from '@tanstack/react-router';

/** Root route: provides the QueryClient context to all routes. */
export const Route = createRootRouteWithContext<{ queryClient: QueryClient }>()(
	{
		component: RootComponent,
		notFoundComponent: NotFoundComponent,
	}
);

/** Root layout rendering the matched child route. */
function RootComponent() {
	return <Outlet />;
}

/** Shown for unmatched paths. */
function NotFoundComponent() {
	return (
		<main className='mx-auto max-w-prose p-6'>
			<h1 className='text-xl font-semibold'>Not found</h1>
			<p className='text-muted-foreground text-sm'>
				This page does not exist in the library view.
			</p>
		</main>
	);
}
