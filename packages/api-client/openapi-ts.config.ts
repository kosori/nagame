import { defineConfig } from '@hey-api/openapi-ts';

export default defineConfig({
	input: '../../apps/api/openapi.json',
	output: { path: './src', clean: true },
	plugins: [
		{ name: '@hey-api/client-fetch', baseUrl: false },
		{ name: '@tanstack/react-query', queryKeys: true },
	],
});
