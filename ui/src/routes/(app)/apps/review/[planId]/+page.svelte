<script lang="ts">
  import { page } from '$app/stores';
  import PackagePlanCard from '$lib/components/packages/PackagePlanCard.svelte';
</script>

<!-- The review link agents give for a plan they prepared (package_plan, package_make_app). -->
<section class="mx-auto w-full max-w-3xl px-4 py-6 sm:px-7 sm:py-8" data-testid="plan-review-page">
  {#key $page.params.planId}
    <PackagePlanCard planId={$page.params.planId ?? ''} />
  {/key}
</section>
