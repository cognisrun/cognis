<script lang="ts">
  import { usernameHandle, userLabel } from '$lib/user-identity';
  import { cn } from '$lib/utils';

  interface Props {
    label: string;
    username?: string | null;
    disabled?: boolean | null;
    class?: string;
  }

  let { label, username = null, disabled = false, class: className = '' }: Props = $props();
</script>

<!-- Disabled is a neutral state (DESIGN.md): gray text, named in words. -->
<span class={cn(className, disabled && '!text-quiet')} data-user-disabled={disabled ? 'true' : undefined}>{userLabel(label, disabled)}{#if username}{' '}<span class="text-quiet">{usernameHandle(username)}</span>{/if}</span>
