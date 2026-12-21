import { render } from '@testing-library/svelte';
import { describe, expect, it } from 'vitest';
import { ChatV2Store } from '$lib/chat-v2/store.svelte';
import { conversationTimelineScope } from '$lib/chat-v2/types';
import { TimelineViewportStateStore } from '$lib/timeline-viewport-state';
import SurfaceTimeline from './SurfaceTimeline.svelte';

const scope = conversationTimelineScope('surface-timeline-opening');

function mount(viewportStates?: TimelineViewportStateStore) {
  return render(SurfaceTimeline, {
    store: new ChatV2Store(), timeline: () => null, items: [], scope, generation: () => 7,
    ...(viewportStates ? { viewportStates } : {}),
  });
}

describe('SurfaceTimeline opening', () => {
  it('settles an opening its host began before the view mounted', async () => {
    // The chat page opens a conversation while an app-contact chat is shown, then mounts the timeline view.
    const viewportStates = new TimelineViewportStateStore();
    viewportStates.begin(scope.key, 7);
    const { component } = mount(viewportStates);

    await expect(component.settleTransition(scope.key, 7, () => true)).resolves.toBe(true);
    expect(viewportStates.current()).toBeNull();
    expect(component.captureState().state.mode).toBe('following');
  });

  it('does not settle an opening nobody began', async () => {
    const { component } = mount();
    await expect(component.settleTransition(scope.key, 7, () => true)).resolves.toBe(false);
  });
});
