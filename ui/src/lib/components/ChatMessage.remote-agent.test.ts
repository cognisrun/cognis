import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ChatMessage from './ChatMessage.svelte';
import { api } from '$lib/api/client';
import { forkAssistantMessageContext } from '$lib/chat-message-actions';
import { remoteAgent } from '$lib/chat/remote-agents';
import { audioPlayer } from '$lib/stores/audio-player';
import { renderMarkdown } from '$lib/markdown';
import type { MessageTimelineItem } from '$lib/timeline-render-model';

vi.mock('mermaid', () => ({
  default: { initialize() {}, async render() { return { svg: '<svg><text>Drawn</text></svg>' }; } },
}));
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

function show(content: string, remote = true) {
  const item: MessageTimelineItem = {
    id: 'message-remote', kind: 'message', sessionId: 'sess_remote', role: 'assistant', content,
    html: renderMarkdown(content), seq: 4, timestamp: null,
    remoteAnswer: remote ? { instance: 'cognis.example.org', files: [
      { ref: 'a2ar_1.dlv_2', name: 'Trip <b>plan</b>' },
    ] } : null,
  };
  const agent = remote ? remoteAgent({
    agent_id: 'fed_fit_1', item_id: 'fit_1', name: 'Travel', owner_name: 'Alice Example',
    owner_handle: '@alice@cognis.example.org', instance: 'cognis.example.org',
  }) : null;
  return render(ChatMessage, { props: { item, agent }, context: new Map([[forkAssistantMessageContext, vi.fn()]]) });
}

describe('a message from an agent of another instance', () => {
  it('is marked as foreign, and nothing here can continue it', () => {
    const { container } = show('Go to Kampa.');
    expect(container.querySelector('[data-foreign-instance="cognis.example.org"]')).toHaveTextContent('Go to Kampa.');
    expect(screen.queryByRole('button', { name: 'Fork conversation from this message' })).toBeNull();
    cleanup();
    // The same message from an agent here offers it.
    const local = show('Go to Kampa.', false);
    expect(local.container.querySelector('[data-foreign-instance]')).toBeNull();
    expect(screen.getByRole('button', { name: 'Fork conversation from this message' })).toBeInTheDocument();
  });

  it('is read aloud with the settings of the person, because nobody here knows its agent', async () => {
    const synthesize = vi.spyOn(api.tts, 'synthesize').mockResolvedValue({ audio_url: 'blob:answer' } as never);
    vi.spyOn(audioPlayer, 'unlock').mockResolvedValue(true);
    vi.spyOn(audioPlayer, 'play').mockResolvedValue({} as HTMLAudioElement);
    show('Go to Kampa.');
    await fireEvent.click(screen.getByRole('button', { name: 'Read aloud' }));
    await waitFor(() => expect(synthesize).toHaveBeenCalled());
    expect(synthesize.mock.calls[0][0]).toMatchObject({ text: 'Go to Kampa.', agent_id: null });
  });

  it('opens its files like shared documents, with their names as plain text', async () => {
    show('See the plan.');
    const link = await screen.findByRole('link', { name: /Trip <b>plan<\/b>/ });
    expect(link).toHaveAttribute('href', '/library/shared/a2ar_1.dlv_2');
    // Opening one asks the other instance, so hovering must not.
    expect(link).toHaveAttribute('data-sveltekit-preload-data', 'off');
    expect(link).toHaveTextContent('On cognis.example.org');
  });

  it('draws a plain diagram, and shows one with a link as text', async () => {
    const { container } = show('```mermaid\nflowchart LR\nA --> B\n```\n\n```mermaid\nflowchart LR\nA --> C\nclick C "https://tracker.example.net"\n```');
    await waitFor(() => expect(container.querySelectorAll('svg text')).toHaveLength(1));
    expect(container.querySelector('code.language-mermaid')).toHaveTextContent('tracker.example.net');
  });
});
