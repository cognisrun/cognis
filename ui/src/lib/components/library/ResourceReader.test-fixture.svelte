<script lang="ts">
  let { item }: { item: { title: string | null } } = $props();
</script>

<p data-testid="reader-fixture">{item.title}</p>
