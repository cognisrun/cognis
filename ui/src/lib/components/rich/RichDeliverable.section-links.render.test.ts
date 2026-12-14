import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';
import RichDeliverable from './RichDeliverable.svelte';

const payload = {
  title: 'Garage',
  pages: [
    {
      id: 'overview',
      title: 'Overview',
      blocks: [
        { type: 'section', title: 'Summary', link: { label: 'See costs', href: '#costs' }, blocks: [{ type: 'markdown', content: 'Intro' }] },
        { type: 'section', title: 'Notes', link: { label: 'Back to summary', href: '#summary' }, blocks: [{ type: 'markdown', content: 'Remarks' }] },
      ],
    },
    { id: 'money', title: 'Money', blocks: [{ type: 'section', title: 'Costs', blocks: [{ type: 'markdown', content: 'Numbers' }] }] },
  ],
};

const scrollIntoView = vi.fn();

beforeAll(async () => {
  await import('./blocks/MarkdownBlock.svelte');
});
beforeEach(() => {
  history.replaceState({}, '', '/garage');
  scrollIntoView.mockClear();
  Element.prototype.scrollIntoView = scrollIntoView;
});
afterEach(cleanup);

const scrolledTo = () => scrollIntoView.mock.contexts.map(element => element as HTMLElement);

/** The heading the reader landed on: scrolled to, focused, and a programmatic focus target. */
async function landedHeading(name: string, anchor: RegExp) {
  await waitFor(() => expect(scrollIntoView).toHaveBeenCalled());
  const heading = scrolledTo().at(-1)!;
  expect(heading.tagName).toMatch(/^H[1-6]$/);
  expect(heading).toHaveTextContent(name);
  expect(heading.closest('[id]')?.id).toMatch(anchor);
  expect(document.activeElement).toBe(heading);
  expect(heading).toHaveAttribute('tabindex', '-1');
  return heading;
}

it('opens the page that holds the heading, scrolls to the heading and focuses it', async () => {
  render(RichDeliverable, { props: { payload, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });

  await fireEvent.click(await screen.findByRole('link', { name: 'See costs' }));

  await waitFor(() => expect(screen.getByRole('tab', { name: 'Money' })).toHaveAttribute('aria-selected', 'true'));
  await landedHeading('Costs', /-money-costs$/);
  // The outgoing page is gone, so focus did not stay on the link that was clicked.
  expect(screen.queryByRole('link', { name: 'See costs' })).toBeNull();
});

it('scrolls to and focuses a heading on the page that is shown without leaving it', async () => {
  render(RichDeliverable, { props: { payload, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });

  await fireEvent.click(await screen.findByRole('link', { name: 'Back to summary' }));

  await landedHeading('Summary', /-overview-summary$/);
  expect(await screen.findByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true');
});

it('keeps a shared header link working after the reader changes page', async () => {
  const shared = {
    title: 'Garage',
    metadata: { presentation: 'dashboard' },
    pages: [
      {
        id: 'overview',
        title: 'Overview',
        blocks: [
          { type: 'section_header', title: 'Garage', link: { label: 'Go to summary', href: '#summary' } },
          { type: 'section', title: 'Summary', blocks: [{ type: 'markdown', content: 'Intro' }] },
        ],
      },
      { id: 'money', title: 'Money', blocks: [{ type: 'section', title: 'Costs', blocks: [{ type: 'markdown', content: 'Numbers' }] }] },
    ],
  };
  render(RichDeliverable, { props: { payload: shared, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });

  await fireEvent.click(await screen.findByRole('tab', { name: 'Money' }));
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Money' })).toHaveAttribute('aria-selected', 'true'));
  await fireEvent.click(await screen.findByRole('link', { name: 'Go to summary' }));

  await waitFor(() => expect(screen.getByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true'));
  await landedHeading('Summary', /-overview-summary$/);
});

it('reads a fragment as a heading even when a page has the same id, as an export does', async () => {
  const clash = {
    title: 'Garage',
    pages: [
      {
        id: 'overview',
        title: 'Overview',
        blocks: [
          { type: 'section', title: 'Start', link: { label: 'Open money', href: '#money' }, blocks: [] },
          { type: 'section', title: 'Next', link: { label: 'Open plans', href: '#plans' }, blocks: [] },
        ],
      },
      { id: 'money', title: 'Money', blocks: [{ type: 'section', title: 'Budget', blocks: [] }] },
      { id: 'extra', title: 'Extra', blocks: [{ type: 'section', title: 'Money', blocks: [] }] },
      { id: 'plans', title: 'Plans', blocks: [{ type: 'section', title: 'Later', blocks: [] }] },
    ],
  };
  render(RichDeliverable, { props: { payload: clash, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });

  // A page id that names no heading is not a target.
  await fireEvent.click(await screen.findByRole('link', { name: 'Open plans' }));
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(await screen.findByRole('tab', { name: 'Overview' })).toHaveAttribute('aria-selected', 'true');
  expect(location.hash).toBe('');
  expect(scrollIntoView).not.toHaveBeenCalled();

  await fireEvent.click(screen.getByRole('link', { name: 'Open money' }));

  await waitFor(() => expect(screen.getByRole('tab', { name: 'Extra' })).toHaveAttribute('aria-selected', 'true'));
  expect(screen.getByRole('tab', { name: 'Money' })).toHaveAttribute('aria-selected', 'false');
  await landedHeading('Money', /-extra-money$/);
});

it('numbers repeated headings across pages as an export does', async () => {
  const repeated = {
    title: 'Garage',
    pages: [
      { id: 'spring', title: 'Spring', blocks: [{ type: 'section', title: 'Costs', blocks: [] }] },
      {
        id: 'autumn',
        title: 'Autumn',
        blocks: [
          { type: 'section', title: 'Costs', blocks: [] },
          { type: 'section', title: 'Plans', link: { label: 'First costs', href: '#costs' }, blocks: [] },
          { type: 'section', title: 'Notes', link: { label: 'These costs', href: '#costs-2' }, blocks: [] },
        ],
      },
    ],
  };
  history.replaceState({}, '', '/garage#autumn');
  render(RichDeliverable, { props: { payload: repeated, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Autumn' })).toHaveAttribute('aria-selected', 'true'));

  await fireEvent.click(await screen.findByRole('link', { name: 'These costs' }));
  await landedHeading('Costs', /-autumn-costs$/);

  await fireEvent.click(screen.getByRole('link', { name: 'First costs' }));
  await waitFor(() => expect(screen.getByRole('tab', { name: 'Spring' })).toHaveAttribute('aria-selected', 'true'));
  await landedHeading('Costs', /-spring-costs$/);
});

it('still lets an ordinary text link open a page by its id', async () => {
  const text = {
    title: 'Garage',
    pages: [
      { id: 'overview', title: 'Overview', blocks: [{ type: 'markdown', content: 'See [money](#money).' }] },
      { id: 'money', title: 'Money', blocks: [{ type: 'section', title: 'Budget', blocks: [] }] },
      { id: 'extra', title: 'Extra', blocks: [{ type: 'section', title: 'Money', blocks: [] }] },
    ],
  };
  render(RichDeliverable, { props: { payload: text, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });

  await fireEvent.click(await screen.findByRole('link', { name: 'money' }));

  await waitFor(() => expect(screen.getByRole('tab', { name: 'Money' })).toHaveAttribute('aria-selected', 'true'));
});

it('keeps a fragment the validator accepts, whatever Unicode it holds', async () => {
  const odd = { title: 'Garage', blocks: [{ type: 'section', title: 'Cars', link: { label: 'Odd', href: ' #\uFEFF ' }, blocks: [] }] };
  render(RichDeliverable, { props: { payload: odd, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });

  expect(await screen.findByRole('link', { name: 'Odd' })).toHaveAttribute('href', '#\uFEFF');
});

it('shows a tab item\'s section link in its panel, and only allowed links', async () => {
  const tabs = {
    title: 'Garage',
    blocks: [
      {
        type: 'tabs',
        title: 'Cars',
        items: [
          { type: 'section', title: 'Blue', link: { label: 'Service the blue car', href: '#blue' }, blocks: [{ type: 'markdown', content: 'Blue car' }] },
          { type: 'section', title: 'Red', link: { label: 'Unsafe', href: 'http://example.org/red' }, blocks: [{ type: 'markdown', content: 'Red car' }] },
        ],
      },
    ],
  };
  render(RichDeliverable, { props: { payload: tabs, instanceId: 'dlv_' + 'a'.repeat(32), surface: 'standalone' } });

  const link = await screen.findByRole('link', { name: 'Service the blue car' });
  expect(link).toHaveAttribute('href', '#blue');
  expect(link.closest('[role="tabpanel"]')).not.toBeNull();
  expect(screen.getByText('Red car', { selector: '[role="tabpanel"] *' })).toBeInTheDocument();
  expect(screen.queryByRole('link', { name: 'Unsafe', hidden: true })).toBeNull();
});
