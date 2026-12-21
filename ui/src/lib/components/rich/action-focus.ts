/**
 * A link to a document can name one of its actions (`?action=<name>`), for example from a failed
 * action's notification. The page scrolls to that button once per address, the first control that
 * claims it; later controls with the same name (row buttons) leave it alone.
 */
let claimedHref = '';

export function claimActionFocus(name: string, location: Pick<Location, 'href' | 'search'>): boolean {
  if (new URLSearchParams(location.search).get('action') !== name || claimedHref === location.href) return false;
  claimedHref = location.href;
  return true;
}
