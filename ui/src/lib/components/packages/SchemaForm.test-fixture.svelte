<script lang="ts">
  import SchemaForm from './SchemaForm.svelte';
  import { initialConfig } from '$lib/packages';
  import type { PackageConfigSchema } from '$lib/types/api';

  let { schema, errors = {}, locked = false, current, onvalue }: {
    schema: PackageConfigSchema; errors?: Record<string, string>; locked?: boolean;
    current?: Record<string, unknown>; onvalue: (value: Record<string, unknown>) => void;
  } = $props();
  let value = $state<Record<string, unknown>>(initialConfig(schema, current));
  $effect(() => { onvalue($state.snapshot(value)); });
</script>

<SchemaForm {schema} {value} {errors} {locked} onchange={(next) => { value = next; }} />
