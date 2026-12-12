import type { QueryClient } from '@tanstack/react-query';
import {
	createRootRouteWithContext,
	Link,
	Outlet,
} from '@tanstack/react-router';
import { en } from '@/lib/en';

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

/** Shown for unmatched paths (404). */
function NotFoundComponent() {
	return (
		<main className='mx-auto flex max-w-prose flex-col items-start gap-3 p-6'>
			<h1 className='text-xl font-semibold'>{en.notFound.title}</h1>
			<p className='text-muted-foreground text-sm'>{en.notFound.body}</p>
			<Link className='text-primary text-sm hover:underline' to='/'>
				{en.notFound.back}
			</Link>
		</main>
	);
}
