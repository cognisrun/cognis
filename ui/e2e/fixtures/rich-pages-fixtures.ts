/** Rich payloads with top-level pages: a report about an orchard harvest and a dashboard shaped like Lumen Coffee Lab. */

const wideFlow = (name: string) => `flowchart LR
  rows["Apple and pear rows"] -->|"picked crates, tagged by row"| shed["Sorting shed beside the beekeepers"]
  shed -->|sound fruit| crates["Crates for the ${name} plan"]
  shed -->|bruised fruit| press["Juice press"]
  shed -->|windfalls| compost["Compost bay"]
  press -->|filled and labelled| cellar[("Cool cellar")]
  crates -->|by cargo bike| kitchen["Community kitchen"]
  cellar -->|weekly collection| kitchen
  kitchen -->|jars and cake| neighbours["Neighbourhood table"]
  compost -.->|spring mulch| rows`;

const option = (id: string, title: string, summary: string) => ({
  id,
  title,
  blocks: [
    { type: 'markdown', content: `## ${title}\n\n${summary}` },
    { type: 'mermaid', title: 'Fruit path', source: wideFlow(id) },
    { type: 'markdown', content: 'Picking days are fixed. A rainy day moves the whole plan to the following weekend.' },
  ],
});

export const orchardReport = {
  type: 'report',
  title: 'Community Orchard Harvest: Autumn Options',
  metadata: { subtitle: 'Three ways to use the apples and pears before they spoil.', badges: ['Draft for discussion', '2 picking days', '~140 trees'] },
  pages: [
    {
      id: 'overview',
      title: 'Overview',
      blocks: [
        {
          type: 'hero',
          eyebrow: 'Autumn harvest',
          title: 'Getting the autumn fruit from the orchard to the table',
          dek: 'Three ways to share the crop of about 140 trees between the press, the community kitchen and the market.',
          badges: ['Draft for discussion', '2 picking days', '~140 trees'],
        },
        { type: 'markdown', content: '## Where we are\n\nVolunteers pick whenever they can and much of the fruit bruises in open crates. Goal: every sound apple reaches a kitchen or a cellar within two days, and nothing is left lying under the trees.' },
      ],
    },
    option('shared-press', '1. Shared press day', 'Volunteers bring the fruit to one pressing day. The juice goes to the cellar and the kitchen collects it every week.'),
    option('kitchen-pickup', '2. Kitchen pickup', 'The community kitchen collects sorted crates after each picking day and preserves the fruit.'),
    option('market-stall', '3. Market stall', 'Sound fruit is sold on Saturdays and the income pays for bottles, jars and new trees.'),
    {
      id: 'comparison',
      title: 'Comparison',
      blocks: [
        { type: 'markdown', content: '## Comparison\n\nThe options differ in how much work falls on the volunteers.' },
        { type: 'table', columns: ['Option', 'Volunteer work', 'Keeps for'], rows: [['1. Shared press day', 'One weekend', 'A year'], ['2. Kitchen pickup', 'Picking only', 'Six months'], ['3. Market stall', 'Every Saturday', 'Two weeks']] },
        { type: 'callout', tone: 'info', title: 'Recommendation', content: 'Start with option 1: it asks for the fewest extra hours.' },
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
  title: 'Your reading list',
  blocks: [
    {
      type: 'table',
      title: 'Your [reading list](https://example.com/reading-list)',
      columns: ['State', 'Item', 'Purpose', 'Idle'],
      rows: [
        ['In progress', '[#12 Atlas](https://example.com/12)', 'Recipe assistant in chat', '1 d'],
        ['In progress', '[#34](https://example.com/34)', 'Calendar reminders by email', '4 d'],
        ['Ready', '[web #56](https://example.com/56) \u2192 [#78](https://example.com/78)', 'Photo uploads resize images', '11 d'],
      ],
    },
    { type: 'key_value', title: 'Facts', items: [{ label: 'Tracker', value: '[#34](https://example.com/34)' }] },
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
  links: linksReport, orchard: orchardReport, coffee: coffeeLab, long: longReport, longNoToc: longReportNoToc,
  kava: kavaDashboard, kavaImage: kavaImageIcon, kavaPlain: kavaNoAccent,
  kavaLong: kavaLongTitle, kavaUnpaged, kavaHero, kavaLinked,
} as const;
export type PagesFixtureName = keyof typeof pagesFixtures;
