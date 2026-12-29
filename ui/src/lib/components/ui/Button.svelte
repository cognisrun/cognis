<script lang="ts">
  import type { HTMLButtonAttributes } from 'svelte/elements';
  import type { Snippet } from 'svelte';

  import { cva, type VariantProps } from 'class-variance-authority';

  import { cn } from '$lib/utils';
  import '$lib/theme/button-styles.css';

  /**
   * Button primitive and the only owner of button paint (ui/DESIGN.md, "Buttons").
   * Apple HIG styles: primary is filled, secondary is gray, danger is gray with a red
   * label, danger-solid (only the confirming button of a delete) is filled red, ghost is
   * plain text and link is inline text (button-styles.css). Touch screens get a 44pt
   * minimum; `icon-mobile` is 44x44 everywhere. `glyph` is the plain toolbar icon: no fill at rest, a quiet tint
   * on hover, a 44x44 hit area around a 17px glyph (button-styles.css).
   */
  const buttonVariants = cva(
    'primitive-button inline-flex items-center justify-center rounded-xl text-sm font-medium transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent disabled:pointer-events-none disabled:opacity-60 select-none',
    {
      variants: {
        variant: {
          primary: 'button-style button-filled',
          secondary: 'button-style',
          ghost: 'primitive-ghost text-secondary',
          danger: 'button-style button-destructive',
          // Only the button that confirms a deletion is filled red.
          'danger-solid': 'button-style button-filled button-destructive-solid',
          // Inline navigation inside tables, legends and lists (a row name opens its detail).
          link: 'justify-start rounded-md text-left text-accent hover:underline'
        },
        size: {
          // default: 40px min-height mobile; 36px at md+ (preserves desktop density)
          default: 'min-h-[40px] px-4 py-2 md:min-h-[36px] md:py-1.5',
          // sm: 36px min-height mobile; 30px at md+
          sm: 'min-h-[36px] px-3 py-1.5 text-xs md:min-h-[30px] md:py-1',
          // lg: 44px everywhere
          lg: 'min-h-[44px] px-5 py-2.5 text-base',
          // icon: 40x40 mobile, 36x36 at md+
          icon: 'button-icon h-10 w-10 md:h-9 md:w-9',
          // icon-mobile: 44x44 on every device (use for critical icon-only taps)
          'icon-mobile': 'button-icon h-11 w-11',
          // glyph: a plain icon in a 44x44 hit area with a 30px hover/press tint (window headers, toolbars)
          glyph: 'button-glyph h-11 w-11 shrink-0 p-0',
          // Text-sized; only with the link variant inside dense rows.
          inline: 'min-h-0 p-0 font-normal'
        }
      },
      defaultVariants: {
        variant: 'primary',
        size: 'default'
      }
    }
  );

  type Props = VariantProps<typeof buttonVariants> & {
    type?: 'button' | 'submit' | 'reset';
    class?: string;
    disabled?: boolean;
    onclick?: ((event: MouseEvent) => void) | null;
    children?: Snippet;
    /** The rendered element, for a menu that returns focus to its trigger. */
    ref?: HTMLButtonElement | null;
  } & HTMLButtonAttributes;

  let {
    variant,
    size,
    type = 'button',
    class: className = '',
    disabled = false,
    onclick = null,
    children,
    ref = $bindable(null),
    ...rest
  }: Props = $props();
</script>

<button bind:this={ref} class={cn(buttonVariants({ variant, size }), className)} {type} {disabled} onclick={onclick ?? undefined} {...rest}>
  {@render children?.()}
</button>
