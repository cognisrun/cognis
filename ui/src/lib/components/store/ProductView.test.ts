import { fireEvent, render, screen, within } from '@testing-library/svelte';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fixture, packagesSource } from '$lib/packages.fixtures';
import { storeFixtures } from '$lib/store.fixtures';
import ProductView from './ProductView.svelte';
// The page loads the lightbox on first use; load it up front so a test does not wait for its compilation.
await import('$lib/components/ImageLightbox.svelte');

const { showcaseProduct, household, journal, officialProduct, productOf, storeCatalog, followupSummary, notesApp, notesWithGrownUpdate, federatedProduct } = storeFixtures(packagesSource());

vi.mock('$lib/projects/icon-catalog', () => ({ projectIconCatalog: [] }));
const { product, catalog, detail, projectDetail, projectList, session, install, withdraw } = vi.hoisted(() => ({
  product: vi.fn(), catalog: vi.fn(), detail: vi.fn(), projectDetail: vi.fn(), projectList: vi.fn().mockResolvedValue([]), session: { role: 'user' },
  install: vi.fn(), withdraw: vi.fn(),
}));
vi.mock('$lib/stores/auth', () => ({ auth: { subscribe: (run: (value: unknown) => void) => { run({ user: { email: 'owner@example.com', role: session.role } }); return () => {}; } } }));
vi.mock('$lib/api/client', () => {
  class ApiError extends Error {
    code: string; status: number; details: Record<string, unknown> | null;
    constructor(message: string, options: { code?: string; status: number; details?: Record<string, unknown> | null }) {
      super(message); this.code = options.code ?? 'request_error'; this.status = options.status; this.details = options.details ?? null;
    }
  }
  return { ApiError, api: { store: { product, catalog, install, withdraw }, packages: { detail }, projects: { detail: projectDetail, list: projectList }, agents: { listAll: vi.fn().mockResolvedValue([]) } } };
});
const { ApiError } = await import('$lib/api/client');

describe('product page', () => {
  beforeEach(() => {
    // The version history is a Sheet, which animates.
    Element.prototype.animate = vi.fn(() => ({ cancel() {}, finish() {}, onfinish: null, finished: Promise.resolve() })) as unknown as typeof Element.prototype.animate;
    session.role = 'user';
    product.mockReset(); catalog.mockReset(); detail.mockReset(); projectDetail.mockReset(); install.mockReset(); withdraw.mockReset(); projectList.mockReset(); projectList.mockResolvedValue([]);
    catalog.mockResolvedValue(storeCatalog());
    detail.mockResolvedValue(fixture((all) => all.package));
  });

  it('shows header, facts, screenshots, About, What’s New and information with the capabilities in that order', async () => {
    product.mockResolvedValue(productOf(journal, []));
    render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByRole('heading', { level: 1, name: 'Journal' })).toBeInTheDocument();
    expect(within(screen.getByTestId('product-header')).getByLabelText('Verified publisher')).toBeInTheDocument();
    const facts = within(screen.getByTestId('product-facts'));
    expect(facts.getAllByRole('term').map((term) => term.textContent)).toEqual(['Category', 'Version', 'Needs Cognis', 'License']);
    expect(facts.getAllByRole('definition').map((value) => value.textContent)).toEqual(['Productivity', '1.5.0', 'Any', 'Apache-2.0']);
    // The bundled Journal manifest lists four screenshots (three pages and the Garden).
    expect(screen.getByTestId('screenshots').querySelectorAll('li')).toHaveLength(4);
    const order = ['Screenshots', 'About', 'What’s New', 'Information'].map((name) => screen.getByRole('region', { name }));
    for (let index = 1; index < order.length; index += 1) {
      expect(order[index - 1].compareDocumentPosition(order[index]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    expect(screen.getByTestId('whats-new')).toHaveTextContent('The Journal brings a hook, "Capture open loops"');
    // The capabilities sit in the information box, where the decision to get the app is made.
    expect(within(screen.getByRole('region', { name: 'Information' })).getByRole('region', { name: 'What it can do' })).toBeInTheDocument();
    const abilities = screen.getByRole('list', { name: 'What it can do' });
    expect(abilities).toHaveTextContent('Add check');
    expect(abilities).toHaveTextContent('Documents and files');
    expect(abilities).not.toHaveTextContent('journal_add_check');
    expect(abilities).not.toHaveTextContent('builtin:');
    const information = within(screen.getByTestId('product-information'));
    expect(information.getByText('License').nextElementSibling).toHaveTextContent('Apache-2.0');
    expect(information.getByText('Source').nextElementSibling).toHaveTextContent('Included with Cognis');
    expect(information.getByText('Category').nextElementSibling).toHaveTextContent('Productivity');
    expect(information.getByText('Version').nextElementSibling).toHaveTextContent('1.5.0');
    expect(information.getByText('Size').nextElementSibling).toHaveTextContent('—');
    expect(screen.queryByText(/ratings/i)).not.toBeInTheDocument();
    // The README repeats the name as its own heading; the page shows it once.
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1);
  });

  it('puts the phone panels first with their captions as alt text, the desktop capture last, and opens What you get', async () => {
    product.mockResolvedValue(showcaseProduct('acme.car-service-book'));
    render(ProductView, { packageId: 'acme.car-service-book' });
    const strip = await screen.findByTestId('screenshots');
    // The publisher lists the desktop capture first; the page learns each image's shape when it loads.
    for (const image of Array.from(strip.querySelectorAll('img'))) {
      const wide = image.getAttribute('src')!.endsWith('screenshot-desktop.webp');
      Object.defineProperty(image, 'naturalWidth', { value: wide ? 1440 : 1290 });
      Object.defineProperty(image, 'naturalHeight', { value: wide ? 900 : 2796 });
      await fireEvent.load(image);
    }
    const alts = Array.from(strip.querySelectorAll('img')).map((image) => image.getAttribute('alt'));
    expect(alts).toEqual([
      'Every car at a glance', 'Your cars, not a spreadsheet', 'Log a service in seconds', 'See what each car really costs',
      'Your agent keeps the book', 'The garage on a wide screen',
    ]);
    expect(Array.from(strip.querySelectorAll('li')).map((item) => item.getAttribute('data-shape'))).toEqual(['phone', 'phone', 'phone', 'phone', 'phone', 'wide']);
    // Each card takes its image's own ratio, so no card is taller than its image.
    expect(strip.querySelectorAll('img')[1]).toHaveStyle({ aspectRatio: '1290 / 2796' });
    // For a narrow screen the desktop capture also comes as a figure below the strip, named for what it shows.
    const computer = screen.getByTestId('screenshots-computer');
    expect(within(computer).getByRole('figure')).toHaveTextContent('On a computer · The garage on a wide screen');
    expect(within(computer).getByRole('img')).toHaveStyle({ aspectRatio: '1440 / 900' });
    // The figure opens the same lightbox, on the capture, in the strip's order.
    await fireEvent.click(within(computer).getByRole('button', { name: 'Open screenshot 6: The garage on a wide screen' }));
    expect((await screen.findByRole('dialog', {}, { timeout: 10_000 })).querySelector('img')).toHaveAttribute('alt', 'The garage on a wide screen');
    const offer = screen.getByTestId('product-what-you-get');
    expect(within(offer).getAllByRole('listitem')).toHaveLength(4);
    expect(offer).toHaveTextContent('A garage dashboard.');
    expect(screen.getByTestId('product-description')).not.toHaveTextContent('A garage dashboard');
    expect(within(screen.getByTestId('product-facts')).getAllByRole('definition').map((value) => value.textContent))
      .toEqual(['Home', '1.0.0', '0.24.0', 'MIT']);
  });

  it('offers Set up for a new package and Open with Set up another once configured', async () => {
    product.mockResolvedValueOnce(productOf(journal, []));
    const first = render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByRole('button', { name: 'Set up' })).toBeInTheDocument();
    expect(screen.queryByTestId('product-open')).not.toBeInTheDocument();
    first.unmount();
    product.mockResolvedValueOnce(productOf(journal, [followupSummary]));
    render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByTestId('product-open')).toHaveAttribute('href', `/apps/${followupSummary.id}`);
    expect(screen.getByRole('button', { name: 'Set up another' })).toBeInTheDocument();
    expect(screen.getByRole('list', { name: 'Your apps' })).toHaveTextContent('Follow-up Journal');
  });

  it('offers Set up for an integration that comes with Cognis', async () => {
    product.mockResolvedValueOnce({ ...productOf(journal, []), kind: 'integration' });
    render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByRole('button', { name: 'Set up' })).toBeInTheDocument();
  });

  it('opens the version history, and lists other apps of the publisher', async () => {
    product.mockResolvedValue(productOf(journal, []));
    render(ProductView, { packageId: journal.package_id });
    await screen.findByRole('heading', { level: 1, name: 'Journal' });
    expect(await screen.findByRole('heading', { name: 'More from Cognis' })).toBeInTheDocument();
    await fireEvent.click(screen.getByRole('button', { name: 'Version history' }));
    expect(within(screen.getByRole('dialog', { name: 'Version history' })).getByRole('list', { name: 'Versions' })).toHaveTextContent('1.0.0');
  });

  it('shows the publisher’s avatar, bio and GitHub profile, or their initial without an avatar', async () => {
    const withIdentity = officialProduct('acme.notes');
    product.mockResolvedValueOnce(withIdentity);
    const first = render(ProductView, { packageId: withIdentity.package_id });
    const publisher = await screen.findByTestId('product-publisher');
    expect(within(publisher).getByTestId('publisher-avatar').querySelector('img')).toHaveAttribute('src', '/api/v1/store/media/publisher/acme');
    expect(publisher).toHaveTextContent('Acme');
    expect(screen.getByTestId('publisher-bio')).toHaveTextContent('Makes small, careful apps.');
    expect(screen.getByTestId('publisher-github')).toHaveAttribute('href', 'https://github.com/acme-dev');
    first.unmount();

    product.mockResolvedValueOnce(productOf(journal, []));
    render(ProductView, { packageId: journal.package_id });
    const plain = await screen.findByTestId('product-publisher');
    expect(within(plain).getByTestId('publisher-avatar')).toHaveTextContent('C');
    expect(within(plain).queryByRole('img')).toBeNull();
    expect(screen.queryByTestId('publisher-github')).not.toBeInTheDocument();
  });

  it('has no “More from” row when the publisher has nothing else', async () => {
    catalog.mockResolvedValue({ ...storeCatalog(), listings: [journal, household] });
    product.mockResolvedValue(productOf(journal, []));
    render(ProductView, { packageId: journal.package_id });
    await screen.findByRole('heading', { level: 1, name: 'Journal' });
    expect(screen.queryByRole('heading', { name: /More from/ })).not.toBeInTheDocument();
  });

  it('lets a viewer open an existing app but not set one up', async () => {
    session.role = 'viewer';
    product.mockResolvedValue(productOf(journal, [followupSummary]));
    render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByTestId('product-open')).toHaveAttribute('href', `/apps/${followupSummary.id}`);
    expect(screen.queryByRole('button', { name: /^Set up/ })).not.toBeInTheDocument();
  });

  it('offers no Set up for an app that is not installed', async () => {
    product.mockResolvedValue(productOf({ ...household, kind: 'app' }, []));
    render(ProductView, { packageId: household.package_id });
    await screen.findByRole('heading', { level: 1, name: 'Household Budget' });
    expect(screen.queryByRole('button', { name: /^Set up/ })).not.toBeInTheDocument();
  });

  it('shows the release date as written, and only web links from the package\u2019s own metadata', async () => {
    const listing = productOf(journal, []);
    product.mockResolvedValue({ ...listing, information: { ...listing.information, homepage: 'https://example.org/journal', support: 'javascript:alert(1)', source_code: 'https://example.org/apps/journal' } });
    render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByTestId('whats-new')).toBeInTheDocument();
    // The recorded latest release is dated 2026-12-28.
    expect(screen.getByText(/Dec 31, 2026/)).toBeInTheDocument();
    const information = within(screen.getByTestId('product-information'));
    // The accessible name ends with the external-link mark's "(opens external site)".
    expect(information.getByRole('link', { name: /^https:\/\/example\.org\/journal/ })).toHaveAttribute('rel', 'noopener noreferrer');
    expect(information.queryByText('Support')).not.toBeInTheDocument();
    expect(information.getByText('Source code')).toBeInTheDocument();
    expect(information.getByRole('link', { name: /^https:\/\/example\.org\/apps\/journal/ })).toHaveAttribute('href', 'https://example.org/apps/journal');
  });

  it('shows no Source code link for an address that is not a web link', async () => {
    const listing = productOf(journal, []);
    product.mockResolvedValue({ ...listing, information: { ...listing.information, source_code: 'javascript:alert(1)' } });
    render(ProductView, { packageId: journal.package_id });
    const information = within(await screen.findByTestId('product-information'));
    expect(information.queryByText('Source code')).not.toBeInTheDocument();
  });

  it('names the languages an app comes in, each in its own language, and nothing when it does not say', async () => {
    const listing = productOf(journal, []);
    product.mockResolvedValue({ ...listing, information: { ...listing.information, languages: ['en', 'cs'] } });
    const { unmount } = render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByTestId('product-languages')).toHaveTextContent('English, čeština');
    unmount();
    product.mockResolvedValue({ ...listing, information: { ...listing.information, languages: [] } });
    render(ProductView, { packageId: journal.package_id });
    expect(await screen.findByTestId('product-information')).toBeInTheDocument();
    expect(screen.queryByTestId('product-languages')).not.toBeInTheDocument();
  });

  it('keeps the raw identifiers in a collapsed Technical details disclosure', async () => {
    product.mockResolvedValue(productOf(journal, []));
    render(ProductView, { packageId: journal.package_id });
    const toggle = await screen.findByRole('button', { name: 'Technical details' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    // The controlled element exists while collapsed, with nothing inside.
    expect(document.getElementById(toggle.getAttribute('aria-controls')!)).toBeEmptyDOMElement();
    expect(screen.queryByText(/builtin:manage_schedules/)).not.toBeInTheDocument();
    await fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    const details = within(screen.getByTestId('technical-details'));
    expect(details.getByText(/builtin:manage_schedules/)).toBeInTheDocument();
    expect(details.getByText(/journal_add_check/)).toBeInTheDocument();
  });

  describe('Cognis Store', () => {
    const { officialProduct } = storeFixtures(packagesSource());

    it('shows where it comes from and who published it, and gets the version shown with its digest', async () => {
      const offered = officialProduct('acme.notes');
      product.mockResolvedValue(offered);
      install.mockResolvedValue({ ...offered, installed_version: '1.0.0', got: { version: '1.0.0', pending_version: null } });
      render(ProductView, { packageId: 'acme.notes' });
      const header = await screen.findByTestId('product-header');
      expect(header).toHaveTextContent('Cognis Store');
      expect(within(header).getByLabelText('Verified publisher')).toBeInTheDocument();
      await fireEvent.click(within(header).getByRole('button', { name: 'Get' }));
      await fireEvent.click(within(screen.getByRole('dialog', { name: /Get Notes/ })).getByRole('button', { name: 'Get' }));
      expect(install).toHaveBeenCalledExactlyOnceWith('acme.notes', {
        version: '1.0.0', audience: { type: 'user' }, release_digest: offered.versions[0].release_digest,
      });
      expect(await screen.findByTestId('store-notice')).toHaveTextContent('You have Notes. Your agents can use it now.');
    });

    it('disables Get and says which Cognis a version needs', async () => {
      product.mockResolvedValue(officialProduct('acme.ledger'));
      render(ProductView, { packageId: 'acme.ledger' });
      const button = await screen.findByRole('button', { name: 'Requires Cognis 99.0.0' });
      expect(button).toBeDisabled();
      expect(screen.queryByRole('button', { name: 'Get' })).not.toBeInTheDocument();
      expect(screen.getByTestId('product-information')).toHaveTextContent('Cognis 99.0.0');
    });

    it('offers a viewer no Get, not even a disabled one', async () => {
      session.role = 'viewer';
      product.mockResolvedValue(officialProduct('acme.ledger'));
      render(ProductView, { packageId: 'acme.ledger' });
      await screen.findByRole('heading', { level: 1, name: 'Ledger' });
      expect(screen.queryByRole('button', { name: /Requires Cognis|Get/ })).not.toBeInTheDocument();
    });

    it('says what a later Cognis brings of an included app', async () => {
      product.mockResolvedValue({ ...productOf(journal, []), comes_with: { version: '9.0.0', requires_cognis: '99.0.0' } });
      render(ProductView, { packageId: journal.package_id });
      expect(await screen.findByTestId('comes-with')).toHaveTextContent('Comes with Cognis 99.0.0');
    });

    it('shows a package that left the store without Get or Update', async () => {
      const left = { ...officialProduct('acme.notes'), can_install: [], install_blocked: null, got: { version: '1.0.0', pending_version: null }, installed_version: '1.0.0', update_available: false };
      product.mockResolvedValue(left);
      render(ProductView, { packageId: 'acme.notes' });
      await screen.findByRole('heading', { level: 1, name: 'Notes' });
      expect(screen.queryByRole('button', { name: /^Get|^Update|^Requires/ })).not.toBeInTheDocument();
      expect(screen.queryByTestId('update-available')).not.toBeInTheDocument();
      expect(screen.getByTestId('product-header')).toHaveTextContent('Cognis Store');
    });
  });

  describe('an app shared in this Cognis', () => {
    const got = (patch = {}) => notesApp({ installed_version: '1.0.0', got: { version: '1.0.0', pending_version: null }, can_install: [], ...patch });

    it('offers Get, not Set up, before the person has the app, and does not read a setup form for it', async () => {
      product.mockResolvedValue(notesApp());
      render(ProductView, { packageId: 'local.alice.notes' });
      expect(await screen.findByRole('button', { name: 'Get' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^Set up/ })).not.toBeInTheDocument();
      expect(detail).not.toHaveBeenCalled();
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });

    it('offers no Get to a person who cannot get it', async () => {
      product.mockResolvedValue(notesApp({ can_install: [] }));
      render(ProductView, { packageId: 'local.alice.notes' });
      await screen.findByRole('heading', { level: 1, name: 'Notes' });
      expect(screen.queryByRole('button', { name: 'Get' })).not.toBeInTheDocument();
    });

    it('shows the trust line in the Get sheet and goes straight on to Set up for an app', async () => {
      product.mockResolvedValue(notesApp());
      install.mockResolvedValue(got());
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Get' }));
      const sheet = screen.getByRole('dialog', { name: /Get Notes/ });
      expect(within(sheet).getByTestId('get-trust')).toHaveTextContent('Get it only if you trust Alice.');
      await fireEvent.click(within(sheet).getByRole('button', { name: 'Get' }));
      expect(install).toHaveBeenCalledWith('local.alice.notes', { version: '1.0.0', audience: { type: 'user' }, release_digest: notesApp().versions[0].release_digest });
      expect(await screen.findByText('Set up Notes')).toBeInTheDocument();
      expect(detail).toHaveBeenCalledWith('local.alice.notes', null);
    });

    it('reads the setup form for the project the setup is for', async () => {
      projectDetail.mockResolvedValue({ project_id: 'proj_a', name: 'Marketing', caller_role: 'member', status: 'active', agents: [] });
      product.mockResolvedValue(got());
      render(ProductView, { packageId: 'local.alice.notes', projectId: 'proj_a' });
      await screen.findByRole('button', { name: 'Set up in Marketing' });
      expect(detail).toHaveBeenCalledWith('local.alice.notes', 'proj_a');
    });

    it('says the app is there after Get for a skill, without a setup', async () => {
      product.mockResolvedValue(notesApp({ kind: 'skill' }));
      install.mockResolvedValue(got({ kind: 'skill' }));
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Get' }));
      await fireEvent.click(within(screen.getByRole('dialog', { name: /Get Notes/ })).getByRole('button', { name: 'Get' }));
      expect(await screen.findByTestId('store-notice')).toHaveTextContent('You have Notes. Your agents can use it now.');
      expect(screen.queryByText('Set up Notes')).not.toBeInTheDocument();
    });

    it('lets a manager make the app available to a project, in words and not by ID', async () => {
      projectList.mockResolvedValue([{ project_id: 'proj_a', name: 'Marketing', status: 'active', caller_role: 'manager' }]);
      product.mockResolvedValue(got({ can_install: [{ type: 'project', id: 'proj_a' }] }));
      install.mockResolvedValue(got({ can_install: [] }));
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Make available to…' }));
      const sheet = screen.getByRole('dialog', { name: /Make Notes available/ });
      const choice = await within(sheet).findByRole('option', { name: 'Marketing' });
      expect(sheet).not.toHaveTextContent('proj_a');
      await fireEvent.change(within(sheet).getByRole('combobox'), { target: { value: choice.getAttribute('value') } });
      await fireEvent.click(within(sheet).getByRole('button', { name: 'Make available' }));
      expect(install).toHaveBeenCalledWith('local.alice.notes', { version: '1.0.0', audience: { type: 'project', id: 'proj_a' } });
      expect(await screen.findByTestId('store-notice')).toHaveTextContent('Made available to Marketing.');
    });

    it('reads the setup form again when the project changes, and closes one already open for the old project', async () => {
      projectDetail.mockImplementation((id: string) => Promise.resolve({ project_id: id, name: id === 'proj_a' ? 'Marketing' : 'Design', caller_role: 'member', status: 'active', agents: [] }));
      product.mockResolvedValue(got());
      const { rerender } = render(ProductView, { packageId: 'local.alice.notes', projectId: 'proj_a' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Set up in Marketing' }));
      expect(await screen.findByText('Set up Notes')).toBeInTheDocument();
      await rerender({ packageId: 'local.alice.notes', projectId: 'proj_b' });
      expect(await screen.findByRole('button', { name: 'Set up in Design' })).toBeInTheDocument();
      expect(screen.queryByText('Set up Notes')).not.toBeInTheDocument();
      expect(detail).toHaveBeenLastCalledWith('local.alice.notes', 'proj_b');
    });

    it('does not open the form the person had before when reading the current one fails', async () => {
      product.mockResolvedValue(got());
      detail.mockResolvedValueOnce(fixture((all) => all.package)).mockRejectedValueOnce(new Error('offline'));
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Set up' }));
      expect(await screen.findByText(/The setup could not be loaded/)).toBeInTheDocument();
      expect(screen.queryByText('Set up Notes')).not.toBeInTheDocument();
    });

    it('offers only projects it can name, and says so when the projects cannot be loaded', async () => {
      projectList.mockRejectedValue(new Error('offline'));
      product.mockResolvedValue(got({ can_install: [{ type: 'project', id: 'proj_a' }] }));
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Make available to…' }));
      const sheet = screen.getByRole('dialog', { name: /Make Notes available/ });
      expect(await within(sheet).findByRole('alert')).toHaveTextContent('Your projects could not be loaded.');
      expect(within(sheet).queryByRole('option', { name: /project/i })).not.toBeInTheDocument();
    });

    it('says the project is gone when it cannot be made available there any more', async () => {
      projectList.mockResolvedValue([{ project_id: 'proj_a', name: 'Marketing', status: 'active', caller_role: 'manager' }]);
      product.mockResolvedValue(got({ can_install: [{ type: 'project', id: 'proj_a' }] }));
      install.mockRejectedValue(new ApiError('This project could not be found.', { code: 'project_not_found', status: 404 }));
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Make available to…' }));
      const sheet = screen.getByRole('dialog', { name: /Make Notes available/ });
      const choice = await within(sheet).findByRole('option', { name: 'Marketing' });
      await fireEvent.change(within(sheet).getByRole('combobox'), { target: { value: choice.getAttribute('value') } });
      await fireEvent.click(within(sheet).getByRole('button', { name: 'Make available' }));
      expect(await within(sheet).findByRole('alert')).toHaveTextContent('That project is no longer available to you.');
    });

    it('shows the publisher who can see the app, and nobody else', async () => {
      product.mockResolvedValue(got({ publisher_can_manage: false, publisher_visibility: null }));
      const first = render(ProductView, { packageId: 'local.alice.notes' });
      await screen.findByRole('heading', { level: 1, name: 'Notes' });
      expect(screen.queryByTestId('publisher-controls')).not.toBeInTheDocument();
      first.unmount();
      product.mockResolvedValue(got());
      render(ProductView, { packageId: 'local.alice.notes' });
      expect(await screen.findByTestId('publisher-controls')).toBeInTheDocument();
    });

    it('marks withdrawn versions in the history and lets the publisher withdraw the others after a confirmation', async () => {
      const base = notesWithGrownUpdate({ pending: false });
      const versions = [{ ...base.versions[0], capabilities_grew: false, withdrawn: true }, base.versions[1]];
      product.mockResolvedValue({ ...base, latest_version: '1.0.0', update_available: false, audiences: [], got: null, versions });
      withdraw.mockResolvedValue(undefined);
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Version history' }));
      const history = within(screen.getByRole('dialog', { name: 'Version history' }));
      const items = history.getAllByRole('listitem');
      expect(items[0]).toHaveTextContent('1.1.0');
      expect(items[0]).toHaveTextContent('Withdrawn');
      expect(within(items[0]).queryByRole('button', { name: /Withdraw/ })).not.toBeInTheDocument();
      expect(items[1]).not.toHaveTextContent('Withdrawn');
      await fireEvent.click(within(items[1]).getByRole('button', { name: 'Withdraw version 1.0.0' }));
      const confirm = screen.getByRole('dialog', { name: 'Withdraw a version' });
      expect(withdraw).not.toHaveBeenCalled();
      await fireEvent.click(within(confirm).getByRole('button', { name: 'Withdraw' }));
      expect(withdraw).toHaveBeenCalledExactlyOnceWith('local.alice.notes', '1.0.0');
      expect(await screen.findByTestId('store-notice')).toHaveTextContent('Version 1.0.0 is withdrawn.');
    });

    it('explains what still uses a version that cannot be withdrawn, and keeps it', async () => {
      product.mockResolvedValue(got());
      withdraw.mockRejectedValue(new ApiError('People or setups still use this version.', { code: 'version_in_use', status: 409, details: { audiences: 1, configurations: 2, plans: 0 } }));
      render(ProductView, { packageId: 'local.alice.notes' });
      await fireEvent.click(await screen.findByRole('button', { name: 'Version history' }));
      await fireEvent.click(screen.getByRole('button', { name: 'Withdraw version 1.0.0' }));
      const confirm = screen.getByRole('dialog', { name: 'Withdraw a version' });
      await fireEvent.click(within(confirm).getByRole('button', { name: 'Withdraw' }));
      expect(await within(confirm).findByRole('alert')).toHaveTextContent('This version cannot be withdrawn yet: 1 place has it, 2 setups use it. Update or remove them first.');
      expect(screen.queryByTestId('store-notice')).not.toBeInTheDocument();
    });

    it('loads no image from a description or release notes written by the publisher', async () => {
      const remote = '![tracker](https://tracker.example.org/pixel.png)';
      const base = got();
      product.mockResolvedValue({ ...base, description_md: `# Notes\n\nHello ${remote}\n\n<img src="https://tracker.example.org/raw.png">`,
        versions: [{ ...base.versions[0], notes_md: `Fixed things ${remote}` }] });
      render(ProductView, { packageId: 'local.alice.notes' });
      await screen.findByTestId('whats-new');
      expect(screen.getByTestId('product-description')).toHaveTextContent('Hello tracker');
      expect(screen.getByTestId('whats-new')).toHaveTextContent('Fixed things tracker');
      await fireEvent.click(screen.getByRole('button', { name: 'Version history' }));
      const loaded = Array.from(document.querySelectorAll('img')).filter((image) => /^https?:/.test(image.getAttribute('src') ?? ''));
      expect(loaded).toEqual([]);
    });
  });

  describe('started from a project', () => {
    const project = (role: string) => ({ project_id: 'proj_a', name: 'Marketing', caller_role: role, status: 'active', agents: [] });

    it.each(['member', 'manager', 'owner'])('offers to set the app up in the project, with the project carried into the form, for a %s', async (role) => {
      projectDetail.mockResolvedValue(project(role));
      product.mockResolvedValue(productOf(journal, [followupSummary]));
      render(ProductView, { packageId: journal.package_id, projectId: 'proj_a' });
      const setup = await screen.findByRole('button', { name: 'Set up in Marketing' });
      // The person's own apps and the personal Set up are not in the way.
      expect(screen.queryByTestId('product-open')).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Set up another' })).not.toBeInTheDocument();
      await fireEvent.click(setup);
      const field = await screen.findByTestId('project-choice');
      expect(field).toHaveTextContent('Marketing');
      expect(screen.queryByRole('combobox', { name: 'Project' })).not.toBeInTheDocument();
    });

    it('keeps the project in the links back to the Store and to the publisher’s other apps', async () => {
      projectDetail.mockResolvedValue(project('member'));
      product.mockResolvedValue(productOf(journal, []));
      render(ProductView, { packageId: journal.package_id, projectId: 'proj_a' });
      await screen.findByRole('button', { name: 'Set up in Marketing' });
      expect(screen.getByRole('link', { name: 'Store' })).toHaveAttribute('href', '/store?project=proj_a');
      const other = await screen.findAllByTestId('listing-card');
      for (const card of other) expect(card.getAttribute('href')).toMatch(/\?project=proj_a$/);
    });

    it('does not offer to set an app up in a project the person can only read', async () => {
      projectDetail.mockResolvedValue(project('viewer'));
      product.mockResolvedValue(productOf(journal, []));
      render(ProductView, { packageId: journal.package_id, projectId: 'proj_a' });
      expect(await screen.findByText('You need to be a member of this project to set up an app in it.')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^Set up/ })).not.toBeInTheDocument();
    });

    it('says so when the project is gone, instead of setting the app up for the person alone', async () => {
      projectDetail.mockRejectedValue(new Error('gone'));
      product.mockResolvedValue(productOf(journal, []));
      render(ProductView, { packageId: journal.package_id, projectId: 'proj_a' });
      expect(await screen.findByText('This project is no longer available to you.')).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /^Set up/ })).not.toBeInTheDocument();
    });
  });

  describe('an app from another Cognis instance', () => {
    const show = (name: Parameters<typeof federatedProduct>[0]) => {
      const value = federatedProduct(name);
      product.mockResolvedValue(value);
      render(ProductView, { packageId: value.package_id });
      return value;
    };

    it('says who made it, where, and that Cognis Store has not reviewed it, also before getting it', async () => {
      const value = show('get');
      expect(await screen.findByTestId('product-publisher')).toHaveTextContent('Alice @alice@a.example.org');
      expect(screen.getByTestId('product-remote')).toHaveTextContent('From another Cognis. Cognis Store has not reviewed it.');
      expect(screen.queryByTestId('product-remote-note')).not.toBeInTheDocument();
      expect(screen.getByRole('list', { name: 'What it can do' })).toHaveTextContent('Connects to the internet');
      // Nothing technical on the page: its ID here is a digest.
      expect(document.body.textContent).not.toContain(value.package_id);
      await fireEvent.click(screen.getByRole('button', { name: 'Get' }));
      const sheet = within(screen.getByRole('dialog', { name: 'Get Notes' }));
      expect(sheet.getByTestId('get-remote')).toHaveTextContent('Made by Alice @alice@a.example.org. Cognis Store has not reviewed it.');
      expect(sheet.getByTestId('get-trust')).toHaveTextContent('This app runs its own programs');
      install.mockResolvedValue(federatedProduct('got'));
      await fireEvent.click(sheet.getByRole('button', { name: 'Get' }));
      expect(install).toHaveBeenCalledExactlyOnceWith(value.package_id, {
        version: '1.0.0', audience: { type: 'user' }, release_digest: value.versions[0].release_digest,
      });
    });

    it('cannot be got while its instance does not answer', async () => {
      show('get_silent');
      expect(await screen.findByTestId('product-remote-note')).toHaveTextContent('a.example.org isn’t answering right now.');
      expect(screen.getByRole('button', { name: 'Not reachable' })).toBeDisabled();
      expect(screen.queryByRole('button', { name: 'Get' })).not.toBeInTheDocument();
    });

    it('keeps working without its instance for whoever has it', async () => {
      const value = { ...federatedProduct('got_silent'), kind: 'app' as const };
      product.mockResolvedValue(value);
      render(ProductView, { packageId: value.package_id });
      expect(await screen.findByTestId('product-remote-note')).toHaveTextContent('The app keeps working, without updates.');
      expect(screen.getByRole('button', { name: 'Set up' })).toBeEnabled();
      expect(screen.queryByRole('button', { name: 'Not reachable' })).not.toBeInTheDocument();
    });

    it('makes only what the page showed available to a project', async () => {
      projectList.mockResolvedValue([{ project_id: 'proj_a', name: 'Marketing', status: 'active', caller_role: 'manager' }]);
      const value = { ...federatedProduct('get'), can_install: [{ type: 'project' as const, id: 'proj_a' }] };
      product.mockResolvedValue(value);
      install.mockRejectedValue(new ApiError('internal text', { status: 409, code: 'pending_changed' }));
      render(ProductView, { packageId: value.package_id });
      await fireEvent.click(await screen.findByRole('button', { name: 'Make available to…' }));
      const sheet = within(screen.getByRole('dialog', { name: /Make Notes available/ }));
      const choice = await sheet.findByRole('option', { name: 'Marketing' });
      await fireEvent.change(sheet.getByRole('combobox'), { target: { value: choice.getAttribute('value') } });
      await fireEvent.click(sheet.getByRole('button', { name: 'Make available' }));
      expect(install).toHaveBeenCalledExactlyOnceWith(value.package_id, {
        version: '1.0.0', audience: { type: 'project', id: 'proj_a' }, release_digest: value.versions[0].release_digest,
      });
      expect(await sheet.findByRole('alert')).toHaveTextContent('This app changed while you were looking, so nothing was made available.');
    });

    it('offers the publisher the switch, and nobody else', async () => {
      show('own');
      expect(await screen.findByRole('switch', { name: 'Offer on trusted instances' })).not.toBeChecked();
    });

    it('has no switch where Cognis does not federate', async () => {
      const value = { ...federatedProduct('own'), offered_to_instances: null };
      product.mockResolvedValue(value);
      render(ProductView, { packageId: value.package_id });
      expect(await screen.findByTestId('publisher-controls')).toBeInTheDocument();
      expect(screen.queryByTestId('instance-offer')).not.toBeInTheDocument();
    });
  });
});
