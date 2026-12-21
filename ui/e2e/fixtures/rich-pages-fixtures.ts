/** Rich payloads with top-level pages: a report shaped like Lumi's Testar proposal and a dashboard shaped like Lumen Coffee Lab. */

const wideFlow = (name: string) => `flowchart LR
  stations["Stations Testar"] -->|"mongodb://VIP directConnection=true"| vip["keepalived VIP shared with Samba etc."]
  vip -->|node failover| haproxy1["HAProxy tcp (${name} A)"]
  vip --> haproxy2["HAProxy tcp (${name} B)"]
  haproxy1 --> mirrorA["mirror sender A"]
  haproxy2 --> mirrorB["mirror sender B"]
  mirrorA -->|reads and writes| mongoA[("MongoDB edge-a")]
  mirrorB -->|reads and writes| mongoB[("MongoDB edge-b")]
  mongoA -.->|change stream copy| mongoB
  mongoA --> atlas["MongoDB Atlas (batched, when online)"]`;

const option = (id: string, title: string, summary: string) => ({
  id,
  title,
  blocks: [
    { type: 'markdown', content: `## ${title}\n\n${summary}` },
    { type: 'mermaid', title: 'Data path', source: wideFlow(id) },
    { type: 'markdown', content: 'Failover is automatic. Recovery after a failure is a manual runbook step.' },
  ],
});

export const testarReport = {
  type: 'report',
  title: 'Testar Edge Architecture: Offline Options',
  metadata: { subtitle: 'Three feasible options for stations without internet access.', badges: ['Draft for discussion', '2 edge servers', '~600 stations'] },
  pages: [
    {
      id: 'overview',
      title: 'Overview',
      blocks: [
        {
          type: 'hero',
          eyebrow: 'Testar edge',
          title: 'Testar data path without internet access from stations',
          dek: 'Three feasible options for replacing direct MongoDB Atlas access from about 600 stations, using the two edge servers.',
          badges: ['Draft for discussion', '2 edge servers', '~600 stations'],
        },
        { type: 'markdown', content: '## Current state\n\nEvery station needs internet access, MongoDB credentials and a schema-aware client. Goal: no internet and no external database access from stations, and no lost results when an edge server fails.' },
      ],
    },
    option('mongodb-on-edge', '1. MongoDB on edge', 'Testar keeps talking MongoDB. Each edge server runs MongoDB and an in-house mirror copies changes between the two servers.'),
    option('edge-api', '2. Edge API + Atlas', 'Stations call an edge API that stores results locally and forwards them to Atlas when the link is up.'),
    option('edge-queue', '3. Edge queue', 'Stations publish results to a replicated queue on the edge servers; a worker drains it into Atlas.'),
    {
      id: 'comparison',
      title: 'Comparison',
      blocks: [
        { type: 'markdown', content: '## Comparison\n\nThe options differ in how much of the station client changes.' },
        { type: 'table', columns: ['Option', 'Station change', 'Failover'], rows: [['1. MongoDB on edge', 'Connection string', 'Automatic'], ['2. Edge API + Atlas', 'New client', 'Automatic'], ['3. Edge queue', 'New client', 'Automatic']] },
        { type: 'callout', tone: 'info', title: 'Recommendation', content: 'Start with option 1: it changes the least on the stations.' },
      ],
    },
  ],
};

export const coffeeLab = {
  type: 'dashboard',
  title: 'Lumen Coffee Lab',
  metadata: { presentation: 'dashboard' },
  pages: [
    {
      id: 'overview',
      title: 'Overview',
      icon: 'activity',
      blocks: [
        {
          type: 'hero',
          eyebrow: 'ATLAS / FORGE / IRIS / VELA',
          title: 'Good coffee. A living ledger.',
          dek: 'From the first bag to the next brew. Eighteen months in the Lumen studio.',
          badges: ['Synthetic studio data', 'Live sources'],
        },
        { type: 'markdown', content: 'The studio has 625 g left — 31.3 days of good coffee. The next tasting is covered.' },
        { type: 'dashboard', blocks: [
          { type: 'metric', label: 'Estimated stock', unit: 'g', value: 625 },
          { type: 'metric', label: 'Days of supply', unit: 'days', value: 31 },
        ] },
      ],
    },
    { id: 'studio', title: 'Studio', blocks: [{ type: 'markdown', content: '## Studio notes\n\nCalibrate the grinder before each tasting.' }] },
    { id: 'bags', title: 'Bags', blocks: [{ type: 'table', columns: ['Bag', 'Origin', 'Grams'], rows: [['Alpha', 'Kenya', 250], ['Beta', 'Ethiopia', 375]] }] },
    { id: 'insights', title: 'Insights', blocks: [{ type: 'markdown', content: '## Insights\n\nNatural process scores highest.' }] },
  ],
};

const longSection = (page: string, index: number) => ({
  type: 'markdown',
  content: `## ${page} section ${index}

${'Readable report text that wraps across several lines on a phone. '.repeat(6)}

${'A second paragraph keeps the section tall enough to scroll through. '.repeat(4)}`,
});

/** A long paged report: the document toolbar, page bar and contents all have room to scroll. */
export const longReport = {
  type: 'report',
  title: 'Long paged report',
  metadata: { toc: true },
  pages: [
    { id: 'overview', title: 'Overview', blocks: [
      { type: 'hero', title: 'Long paged report', dek: 'A report long enough to scroll on every screen.' },
      ...Array.from({ length: 8 }, (_, index) => longSection('Overview', index + 1)),
    ] },
    { id: 'details', title: 'Details', blocks: Array.from({ length: 8 }, (_, index) => longSection('Details', index + 1)) },
    { id: 'appendix', title: 'Appendix', blocks: Array.from({ length: 4 }, (_, index) => longSection('Appendix', index + 1)) },
  ],
};

/** The same long paged report with its contents turned off: the toolbar has no toggle to hold. */
export const longReportNoToc = { ...longReport, metadata: { toc: false } };

/** A dashboard with pages, an icon and an accent, and a Czech table whose headers must not clip or spread. */
export const kavaDashboard = {
  type: 'dashboard',
  title: 'Káva',
  metadata: {
    presentation: 'dashboard', toc: true,
    viewer_identity: { label: 'Káva', icon: { name: 'activity', alt: 'Káva' }, accent: 'amber' },
  },
  pages: [
    { id: 'prehled', title: 'Přehled', icon: 'activity', blocks: [
      { type: 'section_header', title: 'Káva', subtitle: 'Zásoby, nákupy a pití' },
      { type: 'dashboard', blocks: [
        { type: 'metric', label: 'Zbývá', unit: 'g', value: 260 },
        { type: 'metric', label: 'Zásoba', unit: 'dní', value: 5 },
      ] },
      { type: 'table', columns: ['Káva', 'Zbývá g', 'Hod', 'Zbývá dní'], rows: [['Kenya', 250, 12, 5], ['Brazil', 1000, 48, 21]] },
      ...Array.from({ length: 6 }, (_, index) => longSection('Přehled', index + 1)),
    ] },
    { id: 'nakupy', title: 'Nákupy', blocks: Array.from({ length: 6 }, (_, index) => longSection('Nákupy', index + 1)) },
    // A page without an icon: its menu row has no placeholder and its label stays aligned with the others.
    { id: 'pizen', title: 'Pití', icon: 'clock', blocks: Array.from({ length: 4 }, (_, index) => longSection('Pití', index + 1)) },
  ],
};

/** The same dashboard, with no accent and an image icon whose colour the server derived at write time. */
export const kavaImageIcon = {
  ...kavaDashboard,
  metadata: {
    presentation: 'dashboard', toc: true,
    viewer_identity: { label: 'Káva', icon: { key: 'media_0123456789abcdef01234567', alt: 'Cup' } },
  },
  media_manifest: {
    media_0123456789abcdef01234567: { artifact_ref: 'art_x', mime_type: 'image/png', size_bytes: 1, width: 64, height: 64, dominant_hue: 'teal' },
  },
};

/** The same dashboard with the accent turned off. */
export const kavaNoAccent = {
  ...kavaDashboard,
  metadata: { ...kavaDashboard.metadata, viewer_identity: { label: 'Káva', icon: { name: 'activity', alt: 'Káva' }, accent: 'none' } },
};

const longTitle = 'Rodinné finance: kompletní přehled hotovosti, závazků a staveb na celý rok';

/** A title that wraps to several lines on a phone: it has to wrap beside the icon, not under it. */
export const kavaLongTitle = {
  ...kavaDashboard,
  title: longTitle,
  pages: [
    { ...kavaDashboard.pages[0], blocks: [{ type: 'section_header', title: longTitle, subtitle: 'Zásoby, nákupy a pití' }, ...kavaDashboard.pages[0].blocks.slice(1)] },
    ...kavaDashboard.pages.slice(1),
  ],
};

/** The dashboard without pages: icon, title and lede, no page bar. */
export const kavaUnpaged = {
  type: 'dashboard',
  title: 'Káva',
  metadata: kavaDashboard.metadata,
  blocks: kavaDashboard.pages[0].blocks,
};

/** A paged document whose title is a hero block. */
export const kavaHero = {
  ...kavaDashboard,
  pages: [
    { ...kavaDashboard.pages[0], blocks: [{ type: 'hero', title: 'Káva', dek: 'Zásoby, nákupy a pití' }, ...kavaDashboard.pages[0].blocks.slice(1)] },
    ...kavaDashboard.pages.slice(1),
  ],
};

/** The dashboard with authored tabs and a section link to a heading far down another page. */
export const kavaLinked = {
  ...kavaDashboard,
  pages: [
    { ...kavaDashboard.pages[0], blocks: [
      ...kavaDashboard.pages[0].blocks,
      { type: 'tabs', title: 'Origins', items: [
        { type: 'section', title: 'Kenya', blocks: [{ type: 'markdown', content: 'Bright and fruity.' }] },
        { type: 'section', title: 'Brazil', blocks: [{ type: 'markdown', content: 'Nutty and sweet.' }] },
      ] },
      { type: 'section', title: 'Purchases', link: { label: 'See orders', href: '#orders' }, blocks: [{ type: 'markdown', content: 'The last order arrived on Monday.' }] },
    ] },
    { ...kavaDashboard.pages[1], blocks: [
      ...kavaDashboard.pages[1].blocks,
      { type: 'section', title: 'Orders', blocks: [{ type: 'markdown', content: 'Two bags a month.' }] },
      longSection('Nákupy', 7),
    ] },
    ...kavaDashboard.pages.slice(2),
  ],
};

/** Links in the blocks that render inline Markdown outside a `markdown` block. */
export const linksReport = {
  type: 'report',
  title: 'Your workbench',
  blocks: [
    {
      type: 'table',
      title: 'Your [workbench](https://example.com/workbench)',
      columns: ['State', 'Item', 'Purpose', 'Idle'],
      rows: [
        ['In progress', '[#510 Mando](https://example.com/510)', 'SRE assistant in Teams', '1 d'],
        ['In progress', '[#1031](https://example.com/1031)', 'Slack notifications to Teams', '4 d'],
        ['Ready', '[tf #290](https://example.com/290) \u2192 [#7467](https://example.com/7467)', 'Transforms read stations', '11 d'],
      ],
    },
    { type: 'key_value', title: 'Facts', items: [{ label: 'Tracker', value: '[#1031](https://example.com/1031)' }] },
    { type: 'card', title: 'Card', summary: 'See [the summary link](https://example.com/summary).', content: 'Body with [a body link](https://example.com/body).' },
  ],
};

/** The app dashboard with another accent: each band palette has its own top colour. */
const accented = (accent: string) => ({
  ...kavaDashboard,
  metadata: { ...kavaDashboard.metadata, viewer_identity: { label: 'Káva', icon: { name: 'activity', alt: 'Káva' }, accent } },
});

/** A long unpaged report with an accent: no app band, only the header wash. */
const accentedReport = (accent: string, toc: boolean) => ({
  type: 'report',
  title: 'Quarterly notes',
  metadata: { toc, viewer_identity: { label: 'Quarterly notes', accent } },
  blocks: [
    { type: 'hero', title: 'Quarterly notes', dek: 'A report with an accent and no app band.' },
    ...Array.from({ length: 10 }, (_, index) => longSection('Notes', index + 1)),
  ],
});

export const pagesFixtures = {
  bandBlue: accented('#2563eb'), bandGreen: accented('#16a34a'), bandBrown: accented('#b45309'),
  reportAccent: accentedReport('#2563eb', false), reportAccentToc: accentedReport('#16a34a', true),
  reportPlain: { ...accentedReport('none', false), metadata: { toc: false } },
  lamp: {
    type: 'explainer', title: 'What makes a lamp brighter?',
    blocks: [{
      type: 'model', version: 1, title: 'Light the lamp',
      parameters: { name: 'circuit', voltage: 6, resistance: 6 },
      description: 'A six-volt battery powers a lamp.',
      change_description: 'Raise the resistance to reduce the current.',
    }],
  },
  harbour: {
    type: 'pulse', title: 'Harbour morning',
    metadata: { pulse_version: 3, pulse_variant: 'daily', thin_edition: true, edition_at: '2026-06-02T07:00:00Z' },
    sources: [{ id: 'pier', title: 'Harbour Gazette', url: 'https://example.org/pier' }],
    blocks: [{
      type: 'card', variant: 'news', lead: true, title: 'The ferry returns to North Pier',
      content: 'The first boat leaves at 07:30. Cyclists can board from the new ramp beside the market.',
      outlet: 'Harbour Gazette', source_id: 'pier', href: 'https://example.org/pier',
    }, { type: 'source_list' }],
  },
  links: linksReport, testar: testarReport, coffee: coffeeLab, long: longReport, longNoToc: longReportNoToc,
  kava: kavaDashboard, kavaImage: kavaImageIcon, kavaPlain: kavaNoAccent,
  kavaLong: kavaLongTitle, kavaUnpaged, kavaHero, kavaLinked,
} as const;
export type PagesFixtureName = keyof typeof pagesFixtures;
