import { fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { documentCoordination } from '$lib/document-coordination';
import { testDocumentLease } from '$lib/testing/document-lease';
import type { DocumentPeople } from '$lib/document-people';
import DocumentPeopleAccess from './DocumentPeopleAccess.svelte';
import { workspaceHealth } from '$lib/system';
import { tick } from 'svelte';
const calls = vi.hoisted(() => ({ people: vi.fn(), setPerson: vi.fn(), health: vi.fn(), searchPeople: vi.fn() }));
vi.mock('$lib/api/client', async importOriginal => ({
  ...await importOriginal<typeof import('$lib/api/client')>(),
  api: { artifactDocuments: calls, system: calls, federation: calls },
}));
const contentRef = `art_${crypto.randomUUID().replaceAll('-', '')}`;
const email = 'reviewer@cognis.test';
function page(version = 3, revoked = true): DocumentPeople {
  return { kind: 'artifact', lineage_id: contentRef,
    items: [{ principal_email: email, allow_comments: false, allow_actions: false, revoked, version }], remote: [] };
}
async function federation(active: boolean) {
  calls.health.mockResolvedValue({ status: 'healthy', providers: {}, federation: { active, reason: null } });
  await workspaceHealth.refresh();
}
beforeEach(async () => {
  vi.clearAllMocks();
  await federation(false);
  vi.spyOn(documentCoordination(), 'capture').mockReturnValue(testDocumentLease().lease);
  calls.people.mockResolvedValue(page());
  calls.setPerson.mockResolvedValue(page(4, false));
});
afterEach(() => vi.restoreAllMocks());
const input = () => screen.getByRole('combobox', { name: 'Person' });
async function fillAndSubmit(typed = email) {
  await waitFor(() => expect(input()).toBeEnabled());
  await fireEvent.input(input(), { target: { value: typed } });
  await screen.findByRole('listbox', { name: 'People' });
  await fireEvent.keyDown(input(), { key: 'Enter' });
  await fireEvent.click(screen.getByRole('button', { name: 'Share with person' }));
}
it('uses a view-only default and preserves the version of a previously revoked grant', async () => {
  render(DocumentPeopleAccess, { contentRef });
  await fillAndSubmit();
  await waitFor(() => expect(calls.setPerson).toHaveBeenCalledWith('artifact', contentRef, {
    principal_email: email, expected_version: 3, reviewed_email: email, allow_comments: false, allow_actions: false, revoked: false,
  }));
  expect(await screen.findByText('Document access saved.')).toBeVisible();
  expect(calls.people).toHaveBeenCalledTimes(1);
  // The form is empty again, so the same person is not shared with twice.
  expect(input()).toHaveValue('');
  expect(screen.getByRole('button', { name: 'Share with person' })).toBeDisabled();
});
it('finds an earlier grant by username, so sharing again keeps its version', async () => {
  const known = page();
  known.items[0].principal_username = 'reviewer';
  calls.people.mockResolvedValue(known);
  calls.setPerson.mockResolvedValue({ ...known, items: [{ ...known.items[0], revoked: false, version: 4 }] });
  render(DocumentPeopleAccess, { contentRef });
  await fillAndSubmit('@Reviewer');
  await waitFor(() => expect(calls.setPerson).toHaveBeenCalledWith('artifact', contentRef, expect.objectContaining({
    principal_email: email, expected_version: 3, reviewed_email: email,
  })));
  expect(await screen.findByText('@reviewer')).toBeVisible();
});
it('preserves input after an uncertain save and never retries it automatically', async () => {
  calls.setPerson.mockRejectedValueOnce(new TypeError('Connection interrupted'));
  render(DocumentPeopleAccess, { contentRef });
  await fillAndSubmit();
  expect(await screen.findByRole('alert')).toHaveTextContent('Access was not confirmed');
  expect(screen.getByRole('group', { name: 'Person' })).toHaveTextContent('reviewer');
  expect(screen.getByRole('button', { name: 'Share with person' })).toBeDisabled();
  calls.people.mockResolvedValue(page(4, false));
  await fireEvent.click(screen.getByRole('button', { name: 'Reload access' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Share with person' })).toBeEnabled());
  expect(calls.setPerson).toHaveBeenCalledTimes(1);
  await fireEvent.change(screen.getByRole('combobox', { name: `Permission for ${email}` }), { target: { value: 'commenter' } });
  await waitFor(() => expect(calls.setPerson).toHaveBeenLastCalledWith('artifact', contentRef, {
    principal_email: email, expected_version: 4, reviewed_email: email, allow_comments: true, allow_actions: false, revoked: false,
  }));
});
it('discards late access responses after changing documents', async () => {
  let complete!: (value: DocumentPeople) => void;
  calls.people.mockImplementationOnce(() => new Promise<DocumentPeople>(resolve => { complete = resolve; }));
  const view = render(DocumentPeopleAccess, { contentRef });
  await waitFor(() => expect(calls.people).toHaveBeenCalledTimes(1));
  const nextRef = `art_${crypto.randomUUID().replaceAll('-', '')}`;
  calls.people.mockResolvedValue({ kind: 'artifact', lineage_id: nextRef, items: [], remote: [] });
  await view.rerender({ contentRef: nextRef });
  await waitFor(() => expect(calls.people).toHaveBeenCalledWith('artifact', nextRef));
  complete(page(4, false));
  await waitFor(() => expect(input()).toBeEnabled());
  expect(screen.queryByText(email)).toBeNull();
});
it('does not write a different document while actor validation is pending', async () => {
  const view = render(DocumentPeopleAccess, { contentRef });
  await waitFor(() => expect(input()).toBeEnabled());
  let complete!: () => void;
  const validate = vi.fn(() => new Promise<void>(resolve => { complete = resolve; }));
  vi.spyOn(documentCoordination(), 'capture').mockReturnValueOnce({ ...testDocumentLease().lease, validate });
  await fillAndSubmit();
  expect(validate).toHaveBeenCalledOnce();
  const nextRef = `art_${crypto.randomUUID().replaceAll('-', '')}`;
  calls.people.mockResolvedValue({ kind: 'artifact', lineage_id: nextRef, items: [], remote: [] });
  await view.rerender({ contentRef: nextRef });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Share with person' })).toBeEnabled());
  complete();
  await tick();
  expect(calls.setPerson).not.toHaveBeenCalled();
});

const bob = { target_ref: 'fpr_1', handle: '@bob@b.example.org', display_name: 'Bob', instance: 'b.example.org', short_handle: null, bio: null, avatar_url: null };
const active = { grant_id: 'fgr_1', person: bob, capabilities: ['comment' as const], version: 2, status: 'active' as const };

it('changes and ends the access of a person on another instance by their reference', async () => {
  calls.people.mockResolvedValue({ ...page(), remote: [active] });
  calls.setPerson.mockResolvedValue({ ...page(), remote: [{ ...active, capabilities: ['act', 'comment'], version: 3 }] });
  render(DocumentPeopleAccess, { contentRef });
  await fireEvent.click(await screen.findByRole('checkbox', { name: 'Allow actions for @bob@b.example.org' }));
  await waitFor(() => expect(calls.setPerson).toHaveBeenLastCalledWith('artifact', contentRef, {
    principal_email: 'fpr_1', expected_version: 2, allow_comments: true, allow_actions: true, revoked: false,
  }));
  calls.setPerson.mockResolvedValue({ ...page(), remote: [{ ...active, status: 'declined', version: 4 }] });
  await fireEvent.click(await screen.findByRole('button', { name: 'Remove access for @bob@b.example.org' }));
  await waitFor(() => expect(calls.setPerson).toHaveBeenLastCalledWith('artifact', contentRef,
    expect.objectContaining({ principal_email: 'fpr_1', expected_version: 3, revoked: true })));
  expect(await screen.findByText('Declined')).toBeVisible();
  expect(screen.queryByRole('checkbox', { name: 'Allow actions for @bob@b.example.org' })).toBeNull();
});

it('shares with a person found on another instance, and keeps the form usable when it does not answer', async () => {
  const { ApiError } = await import('$lib/api/client');
  await federation(true);
  calls.searchPeople.mockResolvedValue({ people: [bob], lookup: 'found', local_username: null });
  calls.setPerson.mockRejectedValueOnce(new ApiError('This person\'s Cognis could not be reached.', { status: 503, code: 'federation_unreachable' }));
  render(DocumentPeopleAccess, { contentRef });
  await waitFor(() => expect(input()).toBeEnabled());
  await fireEvent.input(input(), { target: { value: '@bob@b.example.org' } });
  await fireEvent.keyDown(input(), { key: 'Enter' });
  await fireEvent.click(await screen.findByRole('option', { name: /Bob/ }));
  await fireEvent.click(screen.getByRole('button', { name: 'Share with person' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be reached');
  expect(screen.getByRole('button', { name: 'Share with person' })).toBeEnabled();
  expect(calls.setPerson).toHaveBeenCalledWith('artifact', contentRef, expect.objectContaining({ principal_email: 'fpr_1', expected_version: 0 }));
});

it('mentions no other instance while federation is not active', async () => {
  render(DocumentPeopleAccess, { contentRef });
  await waitFor(() => expect(input()).toBeEnabled());
  expect(screen.getByText(/with another person on this Cognis\.$/)).toBeVisible();
  await fireEvent.input(input(), { target: { value: '@bob@b.example.org' } });
  expect(screen.queryByRole('listbox', { name: 'People' })).toBeNull();
  expect(calls.searchPeople).not.toHaveBeenCalled();
});
