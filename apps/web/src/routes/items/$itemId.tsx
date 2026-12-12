import { createFileRoute } from '@tanstack/react-router';

/** Item detail placeholder route; the real inspector lands in later tickets. */
export const Route = createFileRoute('/items/$itemId')({
	component: ItemPage,
});

/** Skeleton detail page naming the routed Item id. */
function ItemPage() {
	const { itemId } = Route.useParams();
	return (
		<main className='mx-auto max-w-prose p-6'>
			<h1 className='text-xl font-semibold'>Item</h1>
			<p className='text-muted-foreground text-sm'>{itemId}</p>
		</main>
	);
}
