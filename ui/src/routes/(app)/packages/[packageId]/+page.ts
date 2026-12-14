import { redirect } from '@sveltejs/kit';

export function load({ params }: { params: { packageId: string } }) {
  redirect(307, `/store/${encodeURIComponent(params.packageId)}`);
}
