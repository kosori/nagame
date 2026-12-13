import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRouter, RouterProvider } from '@tanstack/react-router';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import type { RawLibrarySearch } from '@/lib/search-params';
import { routeTree } from '@/routeTree.gen';
import '@/styles/globals.css';

const queryClient = new QueryClient();

const router = createRouter({
	routeTree,
	context: { queryClient },
	defaultPreload: 'intent',
});

declare module '@tanstack/react-router' {
	interface Register {
		router: typeof router;
	}
	/** Focus-return target carried from the detail page back to the gallery. */
	interface HistoryState {
		focusItemId?: string;
		/** Raw gallery search carried tile -> detail for its Filter tab (#37). */
		gallerySearch?: RawLibrarySearch;
	}
}

/** Mount the SPA: QueryClientProvider outside RouterProvider. */
function mount(): void {
	const element = document.querySelector('#root');
	if (!element) {
		throw new Error('Missing #root element');
	}
	createRoot(element).render(
		<StrictMode>
			<QueryClientProvider client={queryClient}>
				<RouterProvider router={router} />
			</QueryClientProvider>
		</StrictMode>
	);
}

mount();
