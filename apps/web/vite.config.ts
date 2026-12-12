import path from 'node:path';
import tailwindcss from '@tailwindcss/vite';
import { tanstackRouter } from '@tanstack/router-plugin/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
	plugins: [
		tanstackRouter({ target: 'react', autoCodeSplitting: true }),
		react(),
		tailwindcss(),
	],
	resolve: { alias: { '@': path.resolve(import.meta.dirname, './src') } },
	server: {
		host: true,
		port: 5173,
		// Same-origin API prefixes (#11 read path). `/items` is shared with
		// the SPA page route `/items/$itemId`: only JSON fetches proxy to
		// the API, document navigations fall through to the SPA shell.
		proxy: {
			'/api': 'http://localhost:8000',
			'/auth': 'http://localhost:8000',
			'/search': 'http://localhost:8000',
			'/smart-folders': 'http://localhost:8000',
			'/folders': 'http://localhost:8000',
			'/tags': 'http://localhost:8000',
			'/media': 'http://localhost:8000',
			'/items': {
				target: 'http://localhost:8000',
				bypass(request) {
					return request.headers.accept?.includes('text/html')
						? '/index.html'
						: undefined;
				},
			},
			'/healthz': 'http://localhost:8000',
			'/readyz': 'http://localhost:8000',
		},
	},
});
