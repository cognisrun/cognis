type Opener = (query?: string) => Promise<void>;

let opener: Opener | null = null;

/** The mounted command palette host registers itself here so any screen can open it. */
export function registerPaletteOpener(open: Opener): () => void {
  opener = open;
  return () => { if (opener === open) opener = null; };
}

/** Opens the command palette (⌘K), optionally with a first search text. Does nothing before it is mounted. */
export async function openPalette(query = ''): Promise<void> {
  await opener?.(query);
}
