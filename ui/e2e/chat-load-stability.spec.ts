/**
 * Chat loading and switching stay visually still while slow blocks arrive.
 *
 * Two synthetic conversations of 40 rows mix inline Rich deliverables (a report and a dashboard), document
 * attachments with open-comment badges, image and file attachments, document link chips and sent-comment
 * quotes. Every response those blocks wait for (deliverables, comment counts, link previews, sent comments,
 * signed URLs, images) is delayed by a seeded 300–1500 ms. For a cold open, a switch from another chat and a
 * return to a chat seen before, the spec records from the navigation for 3 s: cumulative layout shift
 * (Chromium), programmatic scroll writes after the first painted frame, and where the last message sits
 * relative to the bottom of the transcript in every frame.
 *
 * Set CHAT_LOAD_STABILITY_REPORT=<file> to append the raw numbers as JSON lines.
 */
import { appendFileSync } from 'node:fs';
import { expect, test, type Page } from '@playwright/test';

const NOW = '2026-08-01T00:00:00Z';
const OWNER = 'stability@example.com';
const A = 'stability-conversation-a';
const B = 'stability-conversation-b';
const SETTLE_MS = 3_000;
/** A move of the last message by more than this between two painted frames is a visible jump. */
const JUMP_PX = 2;

const hex = (seed: number, salt: string) => (salt + seed.toString(16)).padStart(32, '0').slice(-32);
const dlv = (conversation: string, index: number) => `dlv_${hex(index, conversation === A ? 'a' : 'b')}`;
const art = (conversation: string, index: number) => `art_${hex(index, conversation === A ? 'c' : 'd')}`;

const report = (title: string) => ({
  type: 'report', title,
  blocks: [
    { type: 'hero', eyebrow: 'Synthetic', title, dek: 'A short summary that wraps across a couple of lines on a phone.' },
    { type: 'markdown', content: `## Findings\n\n${'Readable report text that wraps across several lines. '.repeat(5)}` },
    { type: 'table', columns: ['Area', 'State', 'Owner'], rows: [['Edge', 'Ready', 'Alice'], ['Queue', 'Draft', 'Bob'], ['Atlas', 'Ready', 'Carol']] },
    { type: 'callout', tone: 'info', title: 'Next', content: 'Start with the smallest change.' },
  ],
});
const dashboard = (title: string) => ({
  type: 'dashboard', title, metadata: { presentation: 'dashboard' },
  blocks: [
    { type: 'dashboard', blocks: [
      { type: 'metric', label: 'Stock', unit: 'g', value: 625 },
      { type: 'metric', label: 'Days of supply', unit: 'days', value: 31 },
      { type: 'metric', label: 'Open orders', value: 4 },
    ] },
    { type: 'chart', chart_type: 'bar', title: 'Weekly use', data: [
      { label: 'Mon', value: 30 }, { label: 'Tue', value: 42 }, { label: 'Wed', value: 25 }, { label: 'Thu', value: 51 },
    ] },
    { type: 'markdown', content: 'The studio has enough for the next tasting.' },
  ],
});

const isDashboard = (index: number) => Math.floor(index / 8) % 2 === 1;
/**
 * The content-free `render_metadata` the server records for these payloads (`rich_render_metadata`):
 * the layout hint is what `rich_layout_hint` returns for `report()` and `dashboard()` above.
 */
const renderMetadata = (index: number) => isDashboard(index)
  ? { block_count: 3, presentation: 'dashboard', layout: [['dashboard', 3], ['chart'], ['markdown', 43, 0, 1]] }
  : { block_count: 4, presentation: null, layout: [['hero', 18 + String(index).length - 1, 63], ['markdown', 269, 1, 1], ['table', 3, 3], ['callout', 31]] };

function deliverable(conversation: string, index: number) {
  const id = dlv(conversation, index);
  const title = isDashboard(index) ? `Synthetic dashboard ${index}` : `Synthetic report ${index}`;
  return {
    deliverable_id: id, lineage_id: id, revision: 1, latest_revision: 1, format: 'rich', title, content: title,
    rich_payload: isDashboard(index) ? dashboard(title) : report(title), created_at: NOW, updated_at: NOW,
    conversation_id: conversation, owner_email: OWNER, agent_id: 'engineer',
  };
}

const base = (conversation: string, index: number, kind: string) => ({
  id: `${kind}:${conversation}:${index}`, kind, sort_key: `0001:${String(index).padStart(10, '0')}:0000:${kind}`,
  source_refs: [{ store: 'intaris', session_id: `${conversation}-session`, seq: index, event_type: kind }],
  created_at: NOW, status: 'complete', stable: true,
});
const message = (conversation: string, index: number, role: 'user' | 'assistant', content: string, extra: Record<string, unknown> = {}) => ({
  ...base(conversation, index, 'message'), message_id: `${conversation}-message-${index}`, role, content, partial: false,
  attachments: [], ...extra,
});

/** The 40 rows of one conversation, oldest first: every async block appears several times. */
function rows(conversation: string) {
  return Array.from({ length: 40 }, (_, index) => {
    switch (index % 8) {
      case 0: return message(conversation, index, 'user', `Question ${index}: how does the edge path behave when the link drops?`);
      case 1: return message(conversation, index, 'assistant', `## Answer ${index}\n\n${'The edge keeps results locally and forwards them later. '.repeat(6)}`);
      case 2: {
        // Snapshots embed what fits their budget; larger documents load per card. In B every card loads, so one
        // sits in the visible tail.
        const item = deliverable(conversation, index);
        return { ...base(conversation, index, 'assistant_deliverable'), id: `assistant-deliverable:${item.deliverable_id}`,
          deliverable_id: item.deliverable_id, lineage_id: item.lineage_id, revision: 1, format: 'rich', title: item.title,
          content: null, render_metadata: renderMetadata(index), export_metadata: null,
          deliverable: conversation === A && index % 16 === 2 ? item : null };
      }
      case 3: return message(conversation, index, 'user', 'Here is the photo and the export.', { attachments: [
        { artifact_id: art(conversation, index), kind: 'file', mime_type: 'image/png', filename: 'photo.png', size_bytes: 48_213 },
        { artifact_id: art(conversation, index + 100), kind: 'file', mime_type: 'application/pdf', filename: 'export.pdf', size_bytes: 120_000 },
      ] });
      case 4: return message(conversation, index, 'assistant',
        `The plan is in [the secrets plan](/d/${dlv(conversation, index)}) and the notes are in [release notes](/d/${dlv(conversation, index + 100)}).`);
      case 5: return message(conversation, index, 'user', 'Comments on your last answer.', {
        // Sizes as `comments_layout` records them for the two text comments the feedback mock returns.
        message_metadata: { feedback: { submission_id: `submission-${conversation}-${index}`, manifest_hash: 'hash',
          count: 2, layout: [[0, 27, 9, 0], [0, 97, 54, 1]] } } });
      case 6: return message(conversation, index, 'user', 'The plan document, for reference.', { attachments: [
        { artifact_id: dlv(conversation, index), kind: 'deliverable', mime_type: 'application/vnd.cognis.rich+json', filename: 'Plan: secret rotation and cleanup', size_bytes: 9_000 },
      ] });
      default: return message(conversation, index, 'assistant', `Done ${index} (${conversation}). ${'Checked one more service. '.repeat(10)}`);
    }
  });
}

const DOCUMENTS = new Map([A, B].flatMap(conversation => Array.from({ length: 40 }, (_, index) => index)
  .filter(index => index % 8 === 2).map(index => [dlv(conversation, index), deliverable(conversation, index)] as const)));

const scope = (conversation: string) => ({ key: `conversation:${conversation}`, kind: 'conversation', conversation_id: conversation });
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64');

/** A seeded 300–1500 ms delay per request, so every run and browser sees the same waits. */
function delays(seed = 7) {
  let state = seed;
  return () => {
    state = (state * 1_103_515_245 + 12_345) % 2_147_483_648;
    return 300 + Math.floor((state / 2_147_483_648) * 1_200);
  };
}

async function serve(page: Page): Promise<void> {
  const delay = delays();
  if (process.env.CLS_DEBUG) {
    const started = Date.now();
    page.on('requestfinished', r => console.log(Date.now() - started, r.method(), new URL(r.url()).pathname));
    page.on('pageerror', e => console.log('PAGEERROR', e.stack));
    page.on('console', m => { if (m.type() === 'error') console.log('CONSOLE', m.text().slice(0, 1500)); });
  }
  const agent = {
    agent_id: 'engineer', name: 'Engineer', display_name: 'Engineer', agent_type: 'primary', status: 'active',
    default_agent_profile_id: 'developer', llm_config: { model: 'model-a', provider_id: 'provider-a' },
    capabilities: { memory_backend: 'none', guardrails_backend: 'none' }, agent_profiles: { developer: { profile_id: 'developer' } },
  };
  const conversation = (id: string) => ({
    conversation_id: id, agent_id: 'engineer', title: id === A ? 'Edge architecture' : 'Secrets plan', status: 'active',
    agent_profile_id: 'developer', context: { type: 'web', platform_data: {} }, created_at: NOW, updated_at: NOW,
    active_session_id: `${id}-session`, is_readonly_for_caller: false,
  });
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const slow = async () => { await new Promise(resolve => setTimeout(resolve, delay())); };
    let body: unknown = {};
    const chat = /\/chat\/v2\/conversations\/([^/]+)\/(snapshot|sync|timeline)$/.exec(path);
    if (path.endsWith('/auth/me')) body = { email: OWNER, name: 'Reader', role: 'user', is_active: true, force_password_change: false, mfa_enabled: false };
    else if (path === '/api/health') body = { status: 'ok', services: {}, llm_available: true };
    else if (path === '/api/bootstrap-status') body = { has_users: true, needs_bootstrap: false };
    else if (path === '/api/v1/dashboard/navigation-summary') body = { chat_groups: [], dashboard: { total: 0, critical: 0, warning: 0, info: 0, truncated: false }, schedules: 0, tasks: 0 };
    else if (path === '/api/v1/inbox') body = { items: [], unread_count: 0, next_cursor: null };
    else if (path === '/api/v1/agents') body = [agent];
    else if (path === '/api/v1/projects') body = [];
    else if (path.endsWith('/agents/engineer')) body = agent;
    else if (path.endsWith('/sidebar')) body = { agents: [agent], agent_direct_chats: [], context_types: ['web'],
      conversations: { items: [conversation(A), conversation(B)], next_cursor: null, has_more: false }, background_work: { items: [], truncated: false } };
    else if (path === '/api/v1/conversations') body = { items: [conversation(A), conversation(B)], next_cursor: null, has_more: false };
    else if (path === `/api/v1/conversations/${A}` || path === `/api/v1/conversations/${B}`) body = conversation(path.split('/').pop()!);
    else if (path.endsWith('/snapshot/cache-only')) { await route.fulfill({ status: 404, json: { detail: 'Not cached' } }); return; }
    else if (chat?.[2] === 'snapshot') {
      const id = chat[1];
      await new Promise(resolve => setTimeout(resolve, 200));
      body = {
        schema_version: 2, projection_version: 'stability', scope: scope(id),
        conversation: { conversation_id: id, agent_id: 'engineer', status: 'active', active_session_id: `${id}-session`, agent_profile_id: 'developer' },
        timeline: { items: rows(id), has_more_before: false, before_cursor: null },
        state: { state_version: 1, snapshot_generated_at: NOW, capabilities: [], pending: {}, active_session: {}, task: null, active_turn: {} },
        queue: { messages: [], queued_count: 0 },
        runtime: { runtime_epoch: 'epoch-1', runtime_revision: 0, generated_at: NOW, has_active_turn: false, volatile_items: [], active_turn: null },
        cursor: `cursor:${id}:1`, server_time: NOW,
      };
    } else if (chat?.[2] === 'sync') body = {
      schema_version: 2, projection_version: 'stability', scope: scope(chat[1]), conversation_id: chat[1],
      cursor_before: `cursor:${chat[1]}:1`, cursor_after: `cursor:${chat[1]}:1`, ops: [], runtime: null,
      reset_required: false, reset_reason: null, has_more: false, server_time: NOW,
    };
    else if (chat?.[2] === 'timeline') body = { schema_version: 2, projection_version: 'stability', scope: scope(chat[1]), items: [], has_more_before: false, before_cursor: null, server_time: NOW };
    else if (/^\/api\/v1\/deliverables\/dlv_[0-9a-f]{32}$/.test(path)) {
      await slow();
      body = DOCUMENTS.get(path.split('/').pop()!);
    } else if (path === '/api/v1/library/comment-counts') {
      await slow();
      const refs = (request.postDataJSON() as { refs: string[] }).refs;
      body = { counts: Object.fromEntries(refs.map(ref => [ref, 5])) };
    } else if (path === '/api/v1/link-previews') {
      await slow();
      const links = (request.postDataJSON() as { links: string[] }).links;
      body = { items: links.map(link => {
        const id = /dlv_[0-9a-f]{32}/.exec(link)![0];
        return { link, available: true, kind: 'document', open_href: `/d/${id}`, app: null,
          document: { kind: 'deliverable', id, lineage_id: id, title: 'Plan: secret rotation and cleanup', format: 'rich', icon: null } };
      }) };
    } else if (/^\/api\/v1\/feedback\/submissions\/[^/]+$/.test(path)) {
      await slow();
      const id = path.split('/').pop()!;
      const entry = (n: number, exact: string, text: string) => ({
        role: 'instruction', entry: { entry_version_id: `${id}-${n}`, body: text },
        anchor: { locator: { kind: 'text', range: { exact } }, source: { kind: 'transcript', conversation_id: A, source_item_id: 'none' } },
      });
      body = { receipt: { submission_id: id }, manifest: { schema_version: 1, entries: [
        entry(1, 'SSH key of the service user', 'OK, fine.'),
        entry(2, 'Second consequence: the vault will hold a backup key, so whoever opens it can decrypt everything.', 'Then we will not keep it there.\nExplain the trade-off.'),
      ], sources: [] } };
    } else if (/^\/api\/v1\/artifacts\/[^/]+\/signed-url$/.test(path)) {
      await slow();
      body = { artifact_id: path.split('/').at(-2), url: `/api/v1/stability-media/${path.split('/').at(-2)}.png`, expires_at: null };
    } else if (path.startsWith('/api/v1/stability-media/')) {
      await slow();
      await route.fulfill({ body: PNG, contentType: 'image/png' });
      return;
    } else if (path.endsWith('/activity-overview')) body = {
      schema_version: 2, detail: 'lightweight', projection_version: 'stability', scope: scope(A), root_key: 'root',
      summary: { mutations: 0, commands: 0, changed_files: 0, artifacts: 0, deliverables: 0, additions: 0, deletions: 0, omitted_files: 0 },
      materialization: { state: 'live', completed_streams: 0, total_streams: 0, covered_events: 0, target_events: 0, failed_streams: 0, retry_after_ms: null },
      workstreams: [], recent: {}, recent_work: { commands: [], mutations: [], files: [], artifacts: [], deliverables: [] },
      graph_fingerprint: 'empty', overview_revision: 'empty', work_revision: 0, graph_revision: 0, graph_truncated: false, server_time: NOW,
    };
    else if (path.endsWith('/queue')) body = { messages: [], queued_count: 0 };
    else if (path.endsWith('/staging')) body = { conversation_id: A, version: 1, items: [], receipts: [] };
    else if (path.endsWith('/work-items')) body = { items: [], next_cursor: null, revision: 1 };
    else if (path.endsWith('/side-threads')) body = { threads: [] };
    else if (['/notifications', '/sessions', '/models', '/interactions', '/todos'].some(suffix => path.endsWith(suffix))) body = [];
    else if (path.includes('/llm/providers')) body = [{ provider_id: 'provider-a', enabled: true }];
    else if (path === '/api/v1/feedback/sources/resolve') {
      const asked = request.postDataJSON() as { source: { content_ref?: string }; context: unknown };
      body = {
        subject_id: `subject-${asked.source.content_ref ?? 'transcript'}`, source: asked.source, source_token: 'token', context: asked.context,
        content_digest: 'a'.repeat(64), format: 'rich', availability: 'available', permitted_locator_kinds: ['whole'], canonical_text: null,
        lineage_id: asked.source.content_ref ?? null, revision: 1, latest_content_ref: asked.source.content_ref ?? null, title: 'Document',
        capabilities: { read: true, comment: true, moderate: false, dispatch: true, disclose: false },
      };
    } else if (path.includes('/feedback/subjects/')) body = { items: [], next_cursor: null };
    else if (path.endsWith('/action-runs')) body = { can_act: false, can_inspect: false, items: [] };
    else if (path.endsWith('/revisions')) body = { lineage_id: path.split('/').at(-2), latest_deliverable_id: path.split('/').at(-2), latest_revision: 1, revisions: [] };
    else if (path.endsWith('/user-preferences') || path.includes('/ui-state') || path.endsWith('/artifacts/upload/limits')
      || path.endsWith('/opened') || path.endsWith('/read') || path.includes('/search/health') || path.endsWith('/waiting')
      || path.endsWith('/background-work') || path.endsWith('/intaris')) body = path.endsWith('/upload/limits')
      ? { max_upload_bytes: 10_000_000, max_attachments_per_message: 10 } : {};
    else {
      if (process.env.CLS_DEBUG) console.log('UNMOCKED', request.method(), path);
      await route.fulfill({ status: 404, json: { detail: 'Not found' } });
      return;
    }
    await route.fulfill({ json: body });
  });
  await page.routeWebSocket('**/api/ws', ws => {
    ws.send(JSON.stringify({ type: 'authenticated' }));
    ws.onMessage(raw => { if ((JSON.parse(String(raw)) as { type?: string }).type === 'ping') ws.send(JSON.stringify({ type: 'pong' })); });
  });
}

/**
 * Per painted frame: where the last row's bottom sits relative to the transcript's bottom edge, the scroll
 * writes, and (Chromium) layout shifts. `__stability.begin()` starts a new recording.
 */
function recorder() {
  type Frame = { t: number; gap: number; scrollTop: number; key: string };
  const state = { t0: 0, frames: [] as Frame[], scrolls: [] as number[], shifts: [] as number[], shiftTimes: [] as number[], transcriptShifts: [] as number[], sources: {} as Record<string, number>, heights: new Map<string, string>(), changes: [] as string[], scroller: null as HTMLElement | null };
  // Which row kind and element moved: the row's key prefix plus the shifted element's first class.
  const describe = (node: Node | null) => {
    const element = node instanceof Element ? node : node?.parentElement;
    const row = element?.closest('[data-timeline-row-key]')?.getAttribute('data-timeline-row-key')?.split(':').slice(0, 2).join(':') ?? 'outside';
    const owner = row === 'outside' ? ` in ${element?.closest('[data-testid]')?.getAttribute('data-testid') ?? '?'}` : '';
    return `${row} ${element?.tagName.toLowerCase() ?? '?'}.${String(element?.className ?? '').split(' ').slice(0, 3).join('.')}${owner}`;
  };
  const scrollerOf = (row: Element) => {
    let node = row.parentElement;
    while (node && !/(auto|scroll)/.test(getComputedStyle(node).overflowY)) node = node.parentElement;
    return node;
  };
  const onScroll = (event: Event) => { if (event.target === state.scroller) state.scrolls.push(performance.now() - state.t0); };
  // Sampled right after each frame is painted: reading layout inside requestAnimationFrame would force a layout
  // before the page's resize observers answer it and record positions that never reach the screen.
  const afterPaint = new MessageChannel();
  const sample = () => {
    const rows = document.querySelectorAll('[data-timeline-row-key]');
    const last = rows[rows.length - 1];
    if (last) {
      const scroller = scrollerOf(last);
      if (scroller !== state.scroller) {
        state.scroller?.removeEventListener('scroll', onScroll);
        state.scroller = scroller;
        scroller?.addEventListener('scroll', onScroll, { passive: true });
      }
      if (scroller) {
        const t = performance.now() - state.t0;
        state.frames.push({
          t,
          gap: scroller.getBoundingClientRect().bottom - last.getBoundingClientRect().bottom,
          scrollTop: scroller.scrollTop,
          key: last.getAttribute('data-timeline-row-key') ?? '',
        });
        // Which rows changed height since the previous frame, to name what grew.
        for (const row of rows) {
          const key = row.getAttribute('data-timeline-row-key') ?? '';
          const box = row.getBoundingClientRect();
          const height = `${Math.round(box.width)}x${Math.round(box.height)}`;
          const before = state.heights.get(key);
          if (before !== undefined && before !== height && state.changes.length < 60) {
            state.changes.push(`${Math.round(t)} ${key.split(':').slice(0, 2).join(':')}#${/(\d+)$/.exec(key)?.[1] ?? ''} ${before}->${height}`);
          }
          state.heights.set(key, height);
        }
      }
    }
  };
  afterPaint.port1.onmessage = sample;
  const frame = () => {
    afterPaint.port2.postMessage(null);
    requestAnimationFrame(frame);
  };
  try {
    new PerformanceObserver(list => {
      for (const entry of list.getEntries() as Array<PerformanceEntry & { value: number; hadRecentInput: boolean }>) {
        if (entry.hadRecentInput || entry.startTime < state.t0) continue;
        state.shifts.push(entry.value);
        state.shiftTimes.push(Math.round(entry.startTime - state.t0));
        // A shift that moves anything in the transcript (its rows or its scroller) is one the reader sees in the chat.
        const inTranscript = ((entry as unknown as { sources?: Array<{ node: Node | null }> }).sources ?? []).some(({ node }) => {
          const element = node instanceof Element ? node : node?.parentElement;
          return Boolean(element && state.scroller && (state.scroller === element || state.scroller.contains(element)));
        });
        if (inTranscript) state.transcriptShifts.push(entry.value);
        const sources = (entry as unknown as { sources?: Array<{ node: Node | null; previousRect: DOMRectReadOnly; currentRect: DOMRectReadOnly }> }).sources ?? [];
        for (const source of sources) {
          const moved = `${Math.round(source.currentRect.x - source.previousRect.x)},${Math.round(source.currentRect.y - source.previousRect.y)}`;
          const key = `${describe(source.node)} by ${moved}`;
          state.sources[key] = (state.sources[key] ?? 0) + entry.value / Math.max(1, sources.length);
        }
      }
    }).observe({ type: 'layout-shift', buffered: true });
  } catch { /* WebKit has no layout-shift entries. */ }
  (window as unknown as { __stability: unknown }).__stability = {
    begin() { state.t0 = performance.now(); state.frames = []; state.scrolls = []; state.shifts = []; state.shiftTimes = []; state.transcriptShifts = []; state.sources = {}; state.changes = []; },
    read() { return { frames: state.frames, scrolls: state.scrolls, shifts: state.shifts, shiftTimes: state.shiftTimes, transcriptShifts: state.transcriptShifts, sources: state.sources, changes: state.changes }; },
  };
  requestAnimationFrame(frame);
}

type Recording = {
  frames: Array<{ t: number; gap: number; scrollTop: number; key: string }>; scrolls: number[]; shifts: number[]; shiftTimes: number[]; transcriptShifts: number[];
  sources: Record<string, number>; changes: string[];
};

function summarize(recording: Recording, browser: string, conversation: string) {
  // First paint: the first frame that shows the opened chat's rows; frames of the chat left behind do not count.
  const frames = recording.frames.filter(frame => frame.key.includes(conversation));
  const first = frames[0];
  const after = frames.slice(1);
  let jumps = 0; let maxMove = 0;
  const jumpAt: string[] = [];
  for (let index = 1; index < frames.length; index += 1) {
    const move = Math.abs(frames[index].gap - frames[index - 1].gap);
    if (move > JUMP_PX) {
      jumps += 1; maxMove = Math.max(maxMove, move);
      const [before, now] = [frames[index - 1], frames[index]];
      jumpAt.push(`${Math.round(now.t)} gap ${Math.round(before.gap)}->${Math.round(now.gap)} top ${Math.round(before.scrollTop)}->${Math.round(now.scrollTop)}`);
    }
  }
  return {
    firstPaintMs: first ? Math.round(first.t) : null,
    // Layout shifts are Chromium-only. `cls` counts those that move the transcript; `pageCls` every one, including
    // the app shell (header, composer) settling on a page load.
    cls: browser === 'chromium' ? Number(recording.transcriptShifts.reduce((sum, value) => sum + value, 0).toFixed(4)) : null,
    pageCls: browser === 'chromium' ? Number(recording.shifts.reduce((sum, value) => sum + value, 0).toFixed(4)) : null,
    scrollCorrections: first ? recording.scrolls.filter(t => t > first.t).length : 0,
    lastMessageJumps: jumps,
    jumpAt: jumpAt.slice(0, 6),
    maxJumpPx: Math.round(maxMove),
    maxBottomGapPx: Math.round(Math.max(0, ...after.map(f => Math.abs(f.gap - (frames.at(-1)?.gap ?? 0))))),
    finalBottomGapPx: Math.round(frames.at(-1)?.gap ?? -1),
    shiftAt: recording.shiftTimes.map((t, i) => `${t}:${recording.shifts[i].toFixed(3)}`).slice(0, 12),
    rowChanges: recording.changes,
    shiftSources: Object.entries(recording.sources).sort((a, b) => b[1] - a[1]).slice(0, 6)
      .map(([name, value]) => `${name}=${value.toFixed(3)}`),
  };
}

async function record(page: Page, start: () => Promise<void>, conversation: string) {
  await page.evaluate(() => (window as unknown as { __stability: { begin(): void } }).__stability.begin());
  const started = Date.now();
  await start();
  await expect(page.locator('[data-timeline-row-key]').last()).toContainText(newest(conversation), { timeout: 15_000 });
  await page.waitForTimeout(Math.max(0, SETTLE_MS - (Date.now() - started)));
  return page.evaluate(() => (window as unknown as { __stability: { read(): Recording } }).__stability.read());
}

/** SPA navigation the way the conversation list does it. */
async function open(page: Page, conversation: string) {
  await page.evaluate(id => {
    const link = document.createElement('a');
    link.href = `/chat/${id}`;
    link.textContent = 'open';
    link.style.position = 'fixed';
    document.body.append(link);
    link.click();
    link.remove();
  }, conversation);
}

const newest = (conversation: string) => `Done 39 (${conversation})`;

function report_(name: string, info: { project: { name: string } }, browser: string, recording: Recording, conversation: string) {
  const summary = { scenario: name, project: info.project.name, ...summarize(recording, browser, conversation) };
  if (process.env.CHAT_LOAD_STABILITY_REPORT) appendFileSync(process.env.CHAT_LOAD_STABILITY_REPORT, `${JSON.stringify(summary)}\n`);
  console.log(JSON.stringify(summary));
  return summary;
}

/** The newest message never visibly moves after the chat first paints, and the chat ends at it. */
function expectAnchored(summary: ReturnType<typeof report_>) {
  expect(summary.lastMessageJumps, 'visible moves of the last message after first paint').toBe(0);
  // The gap left is the scroller's bottom padding (at most 16 px).
  expect(summary.finalBottomGapPx, 'the chat ends at its newest message').toBeGreaterThanOrEqual(0);
  expect(summary.finalBottomGapPx, 'the chat ends at its newest message').toBeLessThanOrEqual(20);
}

/** Nothing in the chat moves while its blocks arrive (CLS is Chromium-only). */
function expectStill(summary: ReturnType<typeof report_>) {
  if (summary.cls !== null) expect(summary.cls, 'cumulative layout shift').toBeLessThanOrEqual(0.01);
  expectAnchored(summary);
}

async function openCold(page: Page, conversation: string) {
  // The recorder starts with the document; begin() on about:blank would not survive the navigation.
  await page.goto(`/chat/${conversation}`);
  await expect(page.locator('[data-timeline-row-key]').last()).toContainText(newest(conversation), { timeout: 15_000 });
  await page.waitForTimeout(SETTLE_MS);
  return page.evaluate(() => (window as unknown as { __stability: { read(): Recording } }).__stability.read());
}

test.use({ serviceWorkers: 'block' });

for (const conversation of [A, B]) {
  test(`a chat opened for the first time on this device stays still while its blocks load (${conversation === A ? 'A' : 'B'})`, async ({ page, browserName }, info) => {
    // Cleared storage: no cached snapshot, row heights or link previews. Every block starts from the estimate its
    // message records (deliverable layout, comment sizes) or a chip of fixed size. A embeds some documents; in B
    // every card loads, one of them in the visible tail.
    await page.context().clearCookies();
    await page.addInitScript(() => { if (!sessionStorage.getItem('stability-cleared')) { localStorage.clear(); sessionStorage.setItem('stability-cleared', '1'); } });
    await page.addInitScript(recorder);
    await serve(page);
    const summary = report_('first-open', info, browserName, await openCold(page, conversation), conversation);
    if (summary.cls !== null) expect(summary.cls, 'cumulative layout shift').toBeLessThanOrEqual(0.02);
    expectAnchored(summary);
    // No row grows past its first size, also above the newest message and where CLS is not reported. (A row
    // can still shrink a little when a late web font swaps in and its text reflows tighter.)
    const grown = summary.rowChanges.filter(change => {
      const [before, after] = [...change.matchAll(/x(\d+)/g)].map(match => Number(match[1]));
      return after - before > 3;
    });
    expect(grown, 'rows that grew while their blocks loaded').toEqual([]);
  });
}

test('opening, switching to and returning to chats seen before stays still while blocks load', async ({ context, browserName }, info) => {
  // An earlier session on this device saw both chats; the next one starts with an empty page and the device's storage.
  const earlier = await context.newPage();
  await serve(earlier);
  for (const conversation of [A, B]) {
    await earlier.goto(`/chat/${conversation}`);
    await expect(earlier.locator('[data-timeline-row-key]').last()).toContainText(newest(conversation), { timeout: 15_000 });
    await earlier.waitForTimeout(SETTLE_MS);
  }
  await earlier.close();

  const page = await context.newPage();
  await page.addInitScript(recorder);
  await serve(page);
  const cold = report_('cold', info, browserName, await openCold(page, A), A);
  const switched = report_('switch', info, browserName, await record(page, () => open(page, B), B), B);
  const returned = report_('return', info, browserName, await record(page, () => open(page, A), A), A);
  expectStill(cold);
  expectStill(switched);
  expectStill(returned);
});
