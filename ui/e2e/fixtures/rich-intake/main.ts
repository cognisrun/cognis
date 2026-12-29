import { mount } from 'svelte';
import RichDeliverable from '../../../src/lib/components/rich/RichDeliverable.svelte';
import '../../../src/app.css';

// A team inbox: one intake action that takes a request as text, links, files, recordings or voice.
// The spec answers the action and upload routes; nothing here talks to a controller.
const id = 'dlv_' + 'f'.repeat(32);
const payload = {
  title: 'Team inbox', language: 'en',
  actions: {
    add: {
      label: 'Add to the board',
      inputs: {
        request: { type: 'intake', label: 'Request', placeholder: 'What needs doing? Paste a link, attach files or record', max_files: 3 },
      },
      workflow: 'wf_inbox',
    },
  },
  blocks: [
    { type: 'markdown', content: 'New work lands here first. Write it down, paste the link, attach what you have.' },
    { type: 'action', title: 'New request', run: 'add' },
  ],
};

mount(RichDeliverable, {
  target: document.getElementById('app')!,
  props: { payload, instanceId: id, surface: 'standalone', standaloneUrl: `/api/v1/deliverables/${id}/view`, title: 'Team inbox', audioEnabled: false },
});
