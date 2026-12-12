import { IconPhoto } from '@tabler/icons-react';
import { useQuery } from '@tanstack/react-query';
import { createFileRoute } from '@tanstack/react-router';
import { Button } from '@/components/ui/button';
import {
	Card,
	CardContent,
	CardDescription,
	CardHeader,
	CardTitle,
} from '@/components/ui/card';

/** Gallery home route. */
export const Route = createFileRoute('/')({
	component: HomePage,
});

/** Skeleton home: library placeholder plus an API liveness smoke check. */
function HomePage() {
	const health = useQuery({
		queryKey: ['healthz'],
		queryFn: async (): Promise<{ status: string }> => {
			const response = await fetch('/healthz');
			if (!response.ok) {
				throw new Error(`healthz failed: ${response.status}`);
			}
			return (await response.json()) as { status: string };
		},
	});

	return (
		<main className='mx-auto flex max-w-prose flex-col gap-4 p-6'>
			<Card>
				<CardHeader>
					<CardTitle className='flex items-center gap-2'>
						<IconPhoto aria-hidden='true' className='size-5' />
						nagame
					</CardTitle>
					<CardDescription>
						Self-hosted visual reference library — skeleton build.
					</CardDescription>
				</CardHeader>
				<CardContent className='flex flex-col gap-3 text-sm'>
					<p>
						API health:{' '}
						{health.isPending
							? 'checking…'
							: health.isError
								? 'unreachable'
								: health.data.status}
					</p>
					<Button className='w-fit' type='button'>
						Library coming soon
					</Button>
				</CardContent>
			</Card>
		</main>
	);
}
