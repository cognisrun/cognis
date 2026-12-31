/** Text for a person who may have a disabled account. */
export function userLabel(nameOrEmail: string, disabled: boolean | null | undefined): string {
  return disabled ? `${nameOrEmail} (disabled)` : nameOrEmail;
}

/** A username as people read and type it: "@alice". */
export function usernameHandle(username: string): string {
  return `@${username}`;
}

/** Whether what a person typed names this account: its email, or its username with or without the "@". */
export function isPerson(typed: string, email: string, username: string | null | undefined): boolean {
  const wanted = typed.trim().toLowerCase();
  return wanted === email || (!!username && wanted.replace(/^@/, '') === username);
}
