import { expect, test, type Page, type TestInfo } from '@playwright/test';
import { installLibraryFixture } from './library-fixture';
import { OWNER, installSharingMock } from './skill-sharing-mock';

/** The app scrolls inside its shell: grow the viewport to the content so a capture shows the whole screen. */
async function capture(page: Page, info: TestInfo, name: string) {
  const { width, height } = page.viewportSize()!;
  const content = await page.evaluate(() => Math.max(0, ...[...document.querySelectorAll('main, [data-app-scroll], body *')]
    .filter((node) => /(auto|scroll)/.test(getComputedStyle(node).overflowY) && node.scrollHeight > node.clientHeight)
    .map((node) => node.scrollHeight - node.clientHeight)));
  await page.setViewportSize({ width, height: Math.min(height + content, 3200) });
  await page.screenshot({ path: info.outputPath(`${name}-${info.project.name}.png`) });
  await page.setViewportSize({ width, height });
}

const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);

async function signInAs(page: Page, role: string) {
  await page.route('**/api/auth/me', (route) => route.fulfill({ json: { email: OWNER, name: 'Filip', role } }));
}

async function openReleaseNotes(page: Page) {
  await page.goto('/tools?tab=skills');
  await page.getByText('Release notes').first().click();
  return page.getByRole('region', { name: 'Sharing' });
}

test('the owner of a skill sees who it is shared with, shares it with a project and removes a share', async ({ page }, info) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await installLibraryFixture(page);
  const mock = await installSharingMock(page);

  const sharing = await openReleaseNotes(page);
  await expect(sharing.getByRole('listitem')).toHaveText([/Shared with Marketing/, /Shared with Alice Novak/]);
  await expect(sharing).not.toContainText(/proj_|audience|instance/);
  await capture(page, info, '01-skill-sharing');

  // The sheet offers people and projects; everyone is for admins.
  await sharing.getByRole('button', { name: 'Share', exact: true }).click();
  const sheet = page.getByRole('dialog', { name: 'Share Release notes' });
  await expect(sheet.getByRole('radio')).toHaveCount(2);
  await capture(page, info, '02-share-people');
  await sheet.getByText('Project', { exact: true }).click();
  // Only the projects they own or manage: not the one they are a member of.
  await expect(sheet.getByRole('combobox', { name: 'Project' }).getByRole('option')).toHaveText(['Choose a project', 'Marketing', 'Design']);
  await sheet.getByRole('combobox', { name: 'Project' }).selectOption({ label: 'Design' });
  await capture(page, info, '03-share-project');
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await sheet.getByRole('button', { name: 'Share', exact: true }).click();
  await expect(sheet).toBeHidden();
  await expect(sharing.getByRole('listitem')).toHaveText([/Shared with Marketing/, /Shared with Alice Novak/, /Shared with Design/]);
  expect(mock.requests.find((item) => item.method === 'POST')?.body).toEqual({ audience_type: 'project', audience_id: 'proj_design' });

  await sharing.getByRole('button', { name: 'Remove: Shared with Alice Novak' }).click();
  await expect(sharing.getByRole('listitem')).toHaveText([/Shared with Marketing/, /Shared with Design/]);
  expect(mock.requests.at(-1)).toMatchObject({ method: 'DELETE', path: '/api/v1/skills/skill_release/shares/shr_2' });
  expect(errors).toEqual([]);
});

test('an admin can also share a skill with everyone', async ({ page }) => {
  await installLibraryFixture(page);
  await signInAs(page, 'admin');
  const mock = await installSharingMock(page);

  const sharing = await openReleaseNotes(page);
  await sharing.getByRole('button', { name: 'Share', exact: true }).click();
  const sheet = page.getByRole('dialog', { name: 'Share Release notes' });
  await expect(sheet.getByRole('radio')).toHaveCount(3);
  await sheet.getByText('Everyone', { exact: true }).click();
  await expect(sheet.getByText('Everyone in this Cognis can find and use this skill.')).toBeVisible();
  await sheet.getByRole('button', { name: 'Share with everyone' }).click();
  await expect(sharing.getByRole('listitem').last()).toContainText('Everyone in this Cognis');
  expect(mock.requests.find((item) => item.method === 'POST')?.body).toEqual({ audience_type: 'instance' });
});

test('a refused share explains itself in the sheet', async ({ page }) => {
  await installLibraryFixture(page);
  await installSharingMock(page, { addFails: 403 });

  const sharing = await openReleaseNotes(page);
  await sharing.getByRole('button', { name: 'Share', exact: true }).click();
  const sheet = page.getByRole('dialog', { name: 'Share Release notes' });
  await sheet.getByLabel('Cognis user email').fill('bob@example.org');
  await sheet.getByRole('button', { name: 'Share', exact: true }).click();
  await expect(sheet.getByRole('alert')).toHaveText('Only the person who owns this skill can share it.');
  await expect(sheet).toBeVisible();
});

test('a skill someone else owns has no Sharing section', async ({ page }) => {
  await installLibraryFixture(page);
  await installSharingMock(page);
  await page.goto('/tools?tab=skills');
  await page.getByText('Style guide').first().click();
  await expect(page.getByRole('heading', { name: 'Instructions' })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Sharing' })).toHaveCount(0);
});

test('the project page lists its skills and a manager removes one', async ({ page }, info) => {
  await installLibraryFixture(page);
  const mock = await installSharingMock(page);

  await page.goto('/projects/proj_marketing?tab=skills');
  const rows = page.getByTestId('project-skill');
  await expect(rows).toHaveCount(2);
  await expect(rows.first()).toContainText('Release notes');
  await expect(rows.first()).toContainText('Owned by you · Shared by you');
  await expect(rows.last()).toContainText('Owned by alice@example.org');
  await expect(page.getByRole('tab', { name: /Skills/ })).toContainText('2');
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await capture(page, info, '04-project-skills');

  await page.getByRole('button', { name: 'Remove Style guide from this project' }).click();
  await expect(rows).toHaveCount(1);
  await expect(page.getByRole('tab', { name: /Skills/ })).toContainText('1');
  expect(mock.requests.at(-1)).toMatchObject({ method: 'DELETE', path: '/api/v1/skills/skill_style/shares/shr_9' });
});

test('a project member sees the skills but cannot remove them', async ({ page }) => {
  await installLibraryFixture(page);
  await installSharingMock(page, { projectRole: 'member' });

  await page.goto('/projects/proj_marketing?tab=skills');
  await expect(page.getByTestId('project-skill')).toHaveCount(2);
  await expect(page.getByRole('button', { name: /from this project/ })).toHaveCount(0);
});
