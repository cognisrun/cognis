import { mount } from 'svelte';
import { auth } from '../../../src/lib/stores/auth';
import { wsClient } from '../../../src/lib/ws/client';
import Fixture from './Fixture.svelte';
await auth.bootstrap();
// Specs deliver realtime frames (e.g. `work_invalidated`) through the real client's listeners.
(window as unknown as { __wsClient: unknown }).__wsClient = wsClient;
mount(Fixture, { target: document.getElementById('fixture')! });
