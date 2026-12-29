import { getContext, setContext } from 'svelte';
import type { SideThreadHub } from './hub.svelte';

const key = Symbol('side-threads');

export function provideSideThreads(hub: SideThreadHub): void { setContext(key, hub); }
/** Undefined outside the main chat, where side threads are not offered. */
export function getSideThreads(): SideThreadHub | undefined { return getContext<SideThreadHub | undefined>(key); }
