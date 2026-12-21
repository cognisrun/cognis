/** The element the Markdown renderer wraps a bare Cognis ID in; `data-ref` holds the ID. */
export const COGNIS_REF_TAG = 'cognis-ref';

type CognisRefLoader = () => Promise<{ registerCognisRefElement: () => void }>;

let loader: CognisRefLoader | null = null;
let wanted = false;
let defining: Promise<void> | null = null;

function define(): void {
  if (defining || !loader || typeof window === 'undefined' || typeof customElements === 'undefined') return;
  defining = loader().then(({ registerCognisRefElement }) => registerCognisRefElement());
}

/**
 * The signed-in app provides the element, which asks the API what an ID names. Pages without
 * an account, such as the standalone export, provide nothing and show IDs as written.
 */
export function provideCognisRefElement(load: CognisRefLoader): void {
  loader = load;
  if (wanted) define();
}

/**
 * Defines `<cognis-ref>` once, on first use, so rendered Markdown anywhere (chat, Rich, comments,
 * notifications) shows its IDs as chips without each view wiring it up. The element and its chip
 * load lazily: Markdown without IDs never pays for them. Until then an ID shows as written.
 */
export function defineCognisRefElement(): void {
  wanted = true;
  define();
}
