import { describe, expect, it, vi } from 'vitest';

vi.mock('$lib/cognis-ref', async (original) => ({
  ...(await original<typeof import('$lib/cognis-ref')>()),
  // Detection only: the element itself is covered by the chat message tests.
  defineCognisRefElement: vi.fn(),
}));

const { renderInlineMarkdown, renderMarkdown } = await import('$lib/markdown');

const ART = `art_${'93a0de5f'.repeat(4)}`;
const MCONV = 'mconv_c9431447f7e6412792fa7e53';
const TASK = `task_sched_${'1'.repeat(32)}`;
const WF = 'wf_0123456789ab';

function refs(html: string): string[] {
  const root = document.createElement('div');
  root.innerHTML = html;
  return Array.from(root.querySelectorAll('cognis-ref'), (ref) => ref.getAttribute('data-ref') ?? '');
}

describe('bare Cognis IDs in Markdown', () => {
  it('marks IDs in prose and in inline code that is exactly one ID', () => {
    const html = renderMarkdown(
      `…after the other worker's round-3 branch (\`${MCONV}\`) merges…\n\nMockup sources: \`${ART}\` (HTML/CSS, synthetic data…)`,
    );
    expect(refs(html)).toEqual([MCONV, ART]);
    // The code span stays inside its reference: unresolved, it looks exactly as written.
    const root = document.createElement('div');
    root.innerHTML = html;
    expect(root.querySelector('cognis-ref > code')?.textContent).toBe(MCONV);
    expect(root.textContent).toContain(`branch (${MCONV}) merges`);
  });

  it('leaves code blocks, longer code spans and links as written', () => {
    const html = renderMarkdown([
      '```',
      `cat ${ART}`,
      '```',
      '',
      `    indented ${MCONV}`,
      '',
      `Run \`artifact_read ${ART}\` or open [the task](/tasks/${TASK}) or https://example.org/${ART}.`,
    ].join('\n'));
    expect(refs(html)).toEqual([]);
  });

  it('takes several IDs on one line, with punctuation around them', () => {
    const html = renderInlineMarkdown(`IDs: ${ART}, (${MCONV}); "${TASK}". Then ${WF}! **${ART}**`);
    expect(refs(html)).toEqual([ART, MCONV, TASK, WF, ART]);
  });

  it('judges token edges across formatting, and a line break separates', () => {
    expect(refs(renderMarkdown(`**${ART}**.json and \`${MCONV}\`.md`))).toEqual([]);
    expect(refs(renderMarkdown(`word  \n${ART} and \`${MCONV}\`  \nnext`))).toEqual([ART, MCONV]);
    expect(refs(renderMarkdown(`Done: **${ART}**. Next`))).toEqual([ART]);
    // An earlier ID in the same text does not lose its neighbour's word for the next one.
    expect(refs(renderMarkdown(`${ART} x<small>${MCONV}</small>`))).toEqual([ART]);
    expect(refs(renderMarkdown(`**${ART}**.<small>json</small>`))).toEqual([]);
    expect(refs(renderMarkdown(`${ART}.<small>json</small>`))).toEqual([]);
    expect(refs(renderMarkdown(`<small>x.</small>${ART}`))).toEqual([]);
    expect(refs(renderMarkdown(`**${ART}**.<small>𠮷</small>`))).toEqual([]);
  });

  it('skips tokens that only look like IDs', () => {
    const html = renderMarkdown([
      'conv_xyz',
      `art_${'a'.repeat(31)}`,
      `art_${'a'.repeat(33)}`,
      `ART_${'a'.repeat(32)}`,
      `my_art_${'a'.repeat(32)}`,
      `files/${ART}.png`,
      `${ART}.json`,
      `${ART}-copy`,
      `\`${ART} ${MCONV}\``,
      `é${ART}`,
      `${ART}ž`,
      `**${ART}**s and x\`${MCONV}\``,
    ].join('\n\n'));
    expect(refs(html)).toEqual([]);
  });
});
