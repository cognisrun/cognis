import { goto } from '$app/navigation';
import { documentRevisionRef } from '$lib/document-links';
import { ACTION_LINK } from '$lib/share-links';

export interface DashboardLaunchInput {
  kind: 'conversation' | 'task' | 'schedule' | 'artifact' | 'deliverable' | 'shared';
  id: string;
  title: string;
  project_id: string | null;
  agent_id?: string | null;
  status?: string | null;
  href: string;
}

export interface DashboardLauncher {
  projectId: string | null;
  /** `declined` means the person kept what was open (an unsaved document): nothing was launched, nothing follows. */
  open(input: DashboardLaunchInput): Promise<void | 'declined'>;
}

let current: DashboardLauncher | null = null;
/** Counts link launches: only the newest may still open or navigate once its lookup settles. */
let launches = 0;

/**
 * The mounted dashboard/project workspace registers; callers own redirect policy.
 *
 * While it is registered, the workspace also takes the in-app links that launch something: a link
 * inside one of its windows or modals, and a launcher link (`data-workspace-launch`, an app tile or
 * a resource row) anywhere on its page. They open in the workspace instead of leaving it.
 */
export function registerDashboardLauncher(launcher: DashboardLauncher): () => void {
  const registration: DashboardLauncher = {
    projectId: launcher.projectId,
    async open(input) {
      if (current !== registration) throw new Error('Dashboard launcher is no longer active.');
      return launcher.open(input);
    },
  };
  current = registration;
  const capture = (event: MouseEvent) => {
    if (current !== registration) return;
    const link = workspaceLaunchLink(event);
    if (!link) return;
    // Decide at the link itself, so a container that swallows the click on its way down (an app
    // tile's long press) still can, and before the router and delegated handlers see it bubble.
    const atLink = (seen: Event) => {
      if (seen !== event || event.defaultPrevented || current !== registration) return;
      event.preventDefault();
      event.stopPropagation();
      void launchLink(registration, link);
    };
    link.anchor.addEventListener('click', atLink, { once: true });
    // Dispatch is synchronous: a click swallowed before the link must not leave the listener behind.
    setTimeout(() => link.anchor.removeEventListener('click', atLink), 0);
  };
  if (typeof document !== 'undefined') document.addEventListener('click', capture, true);
  return () => {
    if (typeof document !== 'undefined') document.removeEventListener('click', capture, true);
    if (current === registration) current = null;
  };
}

export function getDashboardLauncher(): DashboardLauncher | null {
  return current;
}

/**
 * Opens an in-app address the way a click on a launcher link does: in the workspace when a window
 * (or the phone's modal) can show it, otherwise as a page navigation. For code that opens things
 * itself (a button, a notification), so it keeps the person on the dashboard like a link would.
 */
export async function openHrefInWorkspace(href: string): Promise<void> {
  const launcher = current;
  const url = new URL(href, window.location.href);
  const target = launcher && url.origin === window.location.origin ? workspaceLinkTarget(url) : null;
  if (!launcher || !target) {
    await goto(href);
    return;
  }
  await launchLink(launcher, { href: `${url.pathname}${url.search}${url.hash}`, hash: url.hash, target });
}

/**
 * Opens a notification's address. Notifications never authorize access; destination routes check
 * current grants. A link to a document's button is a page navigation (the page scrolls to the button
 * and opens its detail); what a window can show opens in the workspace.
 */
export async function openNotificationHref(href: string): Promise<void> {
  if (!href.startsWith('/') || href.startsWith('//') || href.includes('\\')) return;
  if (ACTION_LINK.test(href)) await goto(href);
  else await openHrefInWorkspace(href);
}

/** What an in-app address opens in a workspace window, or null when it is not a window's entity. */
export function workspaceLinkTarget(url: URL): { kind: DashboardLaunchInput['kind']; id: string; rev: string | null; exact: boolean } | null {
  const entity = /^\/(chat|tasks|schedules)\/([^/]+)$/.exec(url.pathname);
  if (entity) {
    const id = decodeURIComponent(entity[2]);
    if (['new', 'main'].includes(id)) return null;
    const kind = entity[1] === 'chat' ? 'conversation' : entity[1] === 'tasks' ? 'task' : 'schedule';
    return { kind, id, rev: null, exact: true };
  }
  const shared = /^\/d\/([^/]+)$/.exec(url.pathname);
  if (shared) {
    const id = decodeURIComponent(shared[1]);
    const kind = id.startsWith('dlv_') ? 'deliverable' : id.startsWith('art_') ? 'artifact' : null;
    return kind ? { kind, id, rev: url.searchParams.get('rev'), exact: false } : null;
  }
  const exact = /^\/library\/(artifact|deliverable)\/([^/]+)$/.exec(url.pathname);
  if (exact) return { kind: exact[1] as 'artifact' | 'deliverable', id: decodeURIComponent(exact[2]), rev: null, exact: true };
  const foreign = /^\/library\/shared\/([^/]+)$/.exec(url.pathname);
  if (foreign) return { kind: 'shared', id: decodeURIComponent(foreign[1]), rev: null, exact: true };
  return null;
}

// A window, the phone's entity modal, and a Rich document a window or modal expanded to the full screen.
const WORKSPACE_SURFACE = '[data-testid="dashboard-entity-modal"], [data-testid="library-resource-modal"], [data-workspace-window], [data-testid^="workspace-window-"], [data-testid="rich-deliverable-full-view"]';

function workspaceLaunchLink(event: MouseEvent): { anchor: HTMLAnchorElement; href: string; hash: string; target: NonNullable<ReturnType<typeof workspaceLinkTarget>> } | null {
  // Modified and new-tab clicks keep the browser's behaviour.
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return null;
  const anchor = (event.target as Element | null)?.closest?.<HTMLAnchorElement>('a[href]');
  // An explicit "Open full page" leaves the workspace on purpose.
  if (!anchor || anchor.target === '_blank' || anchor.hasAttribute('download') || anchor.hasAttribute('data-full-page')) return null;
  if (!anchor.hasAttribute('data-workspace-launch') && !anchor.closest(WORKSPACE_SURFACE)) return null;
  const url = new URL(anchor.href, window.location.href);
  if (url.origin !== window.location.origin) return null;
  const target = workspaceLinkTarget(url);
  // The fragment names a Rich page to show; the window and the full-page fallback both keep it.
  return target ? { anchor, href: `${url.pathname}${url.search}${url.hash}`, hash: url.hash, target } : null;
}

async function launchLink(launcher: DashboardLauncher, { href, hash, target }: Omit<NonNullable<ReturnType<typeof workspaceLaunchLink>>, 'anchor'>): Promise<void> {
  const launch = ++launches;
  const from = window.location.href;
  // A newer launch, a navigation since the click or a workspace that went away supersedes this one.
  const wanted = () => launch === launches && current === launcher && window.location.href === from;
  try {
    // A document link names the document; its window shows the newest revision the reader may open.
    const id = target.exact ? target.id : await documentRevisionRef(target.id, target.rev);
    if (!wanted()) return;
    const outcome = await launcher.open({
      kind: target.kind,
      id,
      title: target.kind === 'conversation' ? 'Conversation' : target.kind === 'task' ? 'Task'
        : target.kind === 'schedule' ? 'Schedule' : 'Document',
      project_id: launcher.projectId,
      href,
    });
    if (outcome === 'declined') return;
    // A window's Rich document shows the page named by the address's fragment, as its tabs set it.
    if (hash && window.location.hash !== hash) window.location.hash = hash;
  } catch {
    if (!wanted()) return;
    // The document is unavailable or the workspace cannot open it: the page explains it.
    await goto(href);
  }
}
