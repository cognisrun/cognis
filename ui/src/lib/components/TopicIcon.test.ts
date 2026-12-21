import { cleanup, render, screen, waitFor } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, describe, expect, it } from 'vitest';
import { loadConversationIconNodes } from '$lib/conversation-icons';
import TopicIcon from './TopicIcon.svelte';

afterEach(cleanup);

describe('TopicIcon', () => {
  it('shows the title initials until the icon chunk arrives, then the icon', async () => {
    const { container } = render(TopicIcon, { icon: 'lucide:rocket', title: 'Launch plan' });
    const tile = screen.getByTestId('topic-icon');
    expect(tile).toHaveTextContent('LP');
    await waitFor(() => expect(container.querySelector('svg.lucide-rocket')).toBeInTheDocument());
    expect(tile).toHaveAttribute('data-icon', 'rocket');
    expect(tile).not.toHaveTextContent('LP');
  });

  it('keeps initials when there is no icon or the icon is not on the allowlist', async () => {
    render(TopicIcon, { icon: null, title: 'quarterly taxes 2027' });
    render(TopicIcon, { icon: 'lucide:arrow-right', title: 'Řízení projektu' });
    render(TopicIcon, { icon: 'mdi:rocket', title: 'Rocket' });
    // The chunk has loaded, so an unknown name cannot still be pending.
    await loadConversationIconNodes();
    await tick();
    const tiles = screen.getAllByTestId('topic-icon');
    expect(tiles.map((tile) => tile.textContent?.trim())).toEqual(['QT', 'ŘP', 'R']);
    expect(document.querySelector('svg')).toBeNull();
  });

  it('renders nothing for an untitled conversation without an icon', () => {
    render(TopicIcon, { icon: null, title: null });
    expect(screen.queryByTestId('topic-icon')).toBeNull();
  });
});
