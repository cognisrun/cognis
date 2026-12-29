/**
 * Put focus back in a sheet after an action that disabled its controls: on the control that
 * started it, or else on the first enabled one. A sheet that has closed is left alone.
 */
export function restoreFocus(origin: Element | null, root: Element | null): void {
  if (!root?.isConnected) return;
  if (origin instanceof HTMLElement && origin.isConnected && root.contains(origin) && !origin.hasAttribute('disabled')) {
    origin.focus();
    return;
  }
  // Tabbable controls only: the sheet's backdrop button (tabindex -1) sits outside its focus trap.
  root
    .querySelector<HTMLElement>(
      ':is(button, input, select, textarea):not([disabled]):not([tabindex="-1"])'
    )
    ?.focus();
}
