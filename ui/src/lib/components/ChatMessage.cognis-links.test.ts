import { cleanup, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ChatMessage from './ChatMessage.svelte';
import { renderMarkdown } from '$lib/markdown';
import { provideCognisRefElement } from '$lib/cognis-ref';
import type { LinkPreviewItem } from '$lib/types/api';
import type { MessageTimelineItem } from '$lib/timeline-render-model';

const EDITION = `dlv_${'e'.repeat(32)}`;
const NOTES = `dlv_${'c'.repeat(32)}`;
const GONE = `dlv_${'0'.repeat(32)}`;
const WORKER = 'mconv_c9431447f7e6412792fa7e53';
const WORKER_CHAT = `conv_${'b'.repeat(32)}`;
const MAIN_CHAT = `conv_${'a'.repeat(32)}`;
const MOCKUP = 'art_93a0de5f728e43f99311a6e98c8faae3';
const PRIVATE = `task_${'7'.repeat(32)}`;
const IN_CODE = `sched_${'5'.repeat(32)}`;

const answers: Record<string, LinkPreviewItem> = {
  [`/d/${EDITION}?from=apps`]: {
    link: `/d/${EDITION}?from=apps`, available: true, kind: 'app', open_href: `/d/${EDITION}`,
    app: {
      configuration_id: 'pcfg_myday', package_id: 'cognis.my-day', title: 'Můj den', icon_url: '/media/my-day/icon.svg',
      app: { icon: { name: 'sun' }, accent: 'amber', category: 'life', entry: 'today' }, entry: { kind: 'deliverable', id: EDITION, title: null },
    },
    document: { kind: 'deliverable', id: EDITION, lineage_id: EDITION, title: 'Ranní vydání · 16. 12.', format: 'rich', icon: null },
  },
  [`/d/${NOTES}`]: {
    link: `/d/${NOTES}`, available: true, kind: 'document', open_href: `/d/${NOTES}`, app: null,
    document: { kind: 'deliverable', id: NOTES, lineage_id: NOTES, title: 'Release notes', format: 'markdown', icon: null },
  },
  [`/d/${GONE}`]: { link: `/d/${GONE}`, available: false, kind: null, open_href: null, app: null, document: null, object: null },
  [WORKER]: {
    link: WORKER, available: true, kind: 'managed_conversation', open_href: `/chat/${WORKER_CHAT}`, app: null, document: null,
    object: {
      kind: 'managed_conversation', id: WORKER, title: 'Round 3 branch', status: 'running', parent_title: null,
      agent: { agent_id: 'agent_laforge', name: 'LaForge', avatar_url: '/avatars/laforge.png' }, next_run_at: null, timezone: null,
      icon: 'lucide:monitor', agent_main_chat: false,
    },
  },
  [MAIN_CHAT]: {
    link: MAIN_CHAT, available: true, kind: 'conversation', open_href: `/chat/${MAIN_CHAT}`, app: null, document: null,
    object: {
      kind: 'conversation', id: MAIN_CHAT, title: 'LaForge', status: null, parent_title: null,
      agent: { agent_id: 'agent_laforge', name: 'LaForge', avatar_url: null }, next_run_at: null, timezone: null,
      icon: null, agent_main_chat: true,
    },
  },
  [MOCKUP]: {
    link: MOCKUP, available: true, kind: 'document', open_href: `/d/${MOCKUP}`, app: null, object: null,
    document: { kind: 'artifact', id: MOCKUP, lineage_id: MOCKUP, title: 'Mockup sources', format: 'html', icon: null },
  },
  [PRIVATE]: { link: PRIVATE, available: false, kind: null, open_href: null, app: null, document: null, object: null },
};

const request = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/client', async (original) => ({
  ...(await original<typeof import('$lib/api/client')>()),
  request,
}));
// As the app layout does.
provideCognisRefElement(() => import('$lib/cognis-ref-element'));
request.mockImplementation(async (_path: string, init: { body: string }) => ({
  items: (JSON.parse(init.body).links as string[]).map((link) => answers[link]),
}));

const content = [
  `Dnešní [Ranní vydání](/d/${EDITION}?from=apps) je hotové.`,
  `Poznámky: [/d/${NOTES}](/d/${NOTES}), staré: [archiv](/d/${GONE}).`,
  'Zdroj: [ČT24](https://ct24.ceskatelevize.cz/), kód: `/d/' + NOTES + '`',
].join('\n\n');

function message(text = content): MessageTimelineItem {
  return { id: 'msg-links', kind: 'message', sessionId: 'sess_links', role: 'assistant', content: text, html: renderMarkdown(text), seq: 1, timestamp: null };
}

afterEach(() => {
  cleanup();
  request.mockClear();
});

describe('chat message IDs of Cognis objects', () => {
  it('shows readable IDs as chips, unreadable ones as quiet text, and leaves code blocks alone', async () => {
    const text = [
      `…after the other worker's round-3 branch (\`${WORKER}\`) merges…`,
      `Mockup sources: ${MOCKUP} (HTML/CSS). Earlier: ${PRIVATE}. Asked in ${MAIN_CHAT}.`,
      '```',
      `cognis schedules show ${IN_CODE}`,
      '```',
    ].join('\n\n');
    const view = render(ChatMessage, { props: { item: message(text) } });

    const worker = await screen.findByRole('link', { name: 'Round 3 branch, Running · LaForge' });
    expect(worker).toHaveAttribute('href', `/chat/${WORKER_CHAT}`);
    // On the dashboard the workspace opens it in a window.
    expect(worker).toHaveAttribute('data-workspace-launch');
    // A chat shows its topic with the agent's avatar as a badge; an agent's main chat only the avatar.
    expect(worker.querySelector('[data-testid=topic-icon]')).not.toBeNull();
    expect(worker.querySelector('img')).toHaveAttribute('src', '/avatars/laforge.png');
    const main = await screen.findByRole('link', { name: 'LaForge, Conversation' });
    expect(main.querySelector('[data-testid=topic-icon]')).toBeNull();
    // Without a picture the agent shows as its initials, not as a generic chat icon.
    expect(main.querySelector('img')).toBeNull();
    expect(main.querySelector('svg')).toBeNull();
    expect(main.querySelector('.cognis-ref-avatar')).toHaveTextContent('L');
    expect(await screen.findByRole('link', { name: 'Mockup sources, HTML' })).toHaveAttribute('href', `/d/${MOCKUP}`);
    const hidden = view.container.querySelector(`cognis-ref[data-ref="${PRIVATE}"]`);
    await vi.waitFor(() => expect(hidden).toHaveAttribute('data-state', 'unavailable'));
    expect(hidden).toHaveAttribute('title', 'Not available');
    expect(hidden).toHaveTextContent(PRIVATE);
    expect(view.container.querySelector('pre')).toHaveTextContent(IN_CODE);
    // The message text still reads as written, for copying, search and comments.
    const copy = view.container.cloneNode(true) as Element;
    copy.querySelectorAll('[data-copy-exclude]').forEach((node) => node.remove());
    expect(copy.textContent).toContain(`branch (${WORKER}) merges`);
    expect(copy.textContent).toContain(`Mockup sources: ${MOCKUP} (HTML/CSS)`);

    expect(request).toHaveBeenCalledTimes(1);
    expect(JSON.parse(request.mock.calls[0][1].body).links).toEqual([WORKER, MOCKUP, PRIVATE, MAIN_CHAT]);

    // Searching for an ID marks its chip, and only that one.
    await view.rerender({ item: message(text), searchQuery: WORKER.slice(0, 12), searchActive: true });
    const hits = Array.from(view.container.querySelectorAll('cognis-ref[data-chat-search-hit]'), (ref) => ref.getAttribute('data-ref'));
    expect(hits).toEqual([WORKER]);
    await view.rerender({ item: message(text), searchQuery: '', searchActive: false });
    expect(view.container.querySelector('cognis-ref[data-chat-search-hit]')).toBeNull();
  });
});

describe('chat message links to Cognis apps and documents', () => {
  it('shows apps and documents as chips in one request and leaves other links as they are', async () => {
    const view = render(ChatMessage, { props: { item: message() } });

    const app = await screen.findByRole('link', { name: 'Můj den, Ranní vydání' });
    expect(app).toHaveAttribute('href', `/d/${EDITION}`);
    // The package icon, as the Apps grid shows it (decorative: the link carries the name).
    expect(app.querySelector('img')).toHaveAttribute('src', '/media/my-day/icon.svg');
    const document = await screen.findByRole('link', { name: 'Release notes' });
    expect(document).toHaveAttribute('href', `/d/${NOTES}`);
    expect(document).toHaveAttribute('data-kind', 'document');
    const unavailable = view.container.querySelector('[data-kind="unavailable"]');
    expect(unavailable).toHaveTextContent('Unavailable');
    expect(unavailable).toHaveTextContent('archiv');
    expect(unavailable?.closest('a')).toBeNull();

    expect(screen.getByRole('link', { name: /^ČT24/ })).toHaveAttribute('href', 'https://ct24.ceskatelevize.cz/');
    expect(view.container.querySelector('code')).toHaveTextContent(`/d/${NOTES}`);
    expect(request).toHaveBeenCalledTimes(1);
    expect(JSON.parse(request.mock.calls[0][1].body).links).toEqual([`/d/${EDITION}?from=apps`, `/d/${NOTES}`, `/d/${GONE}`]);
  });
});
