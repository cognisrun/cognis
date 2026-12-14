import type { Page } from '@playwright/test';

export const OWNER = 'owner@cognis.test';

/** Synthetic skills: one the person owns (shareable), one a colleague shared with them. */
const skills = [
  {
    skill_id: 'skill_release', name: 'Release notes', description: 'Turns merged changes into release notes people can read.',
    instructions: 'Write release notes from the merged changes.', tools: null, linked_tool_ids: null, prompt_templates: null, steps: null,
    tags: ['writing'], attach_to_all_agents: false, is_system: false, source: 'db', current_version_id: null, current_version: null,
    owner_email: OWNER, created_at: '2026-12-01T09:00:00Z', updated_at: '2026-12-01T09:00:00Z',
  },
  {
    skill_id: 'skill_style', name: 'Style guide', description: 'The house style for customer emails.',
    instructions: 'Follow the house style.', tools: null, linked_tool_ids: null, prompt_templates: null, steps: null,
    tags: [], attach_to_all_agents: false, is_system: false, source: 'db', current_version_id: null, current_version: null,
    owner_email: 'alice@example.org', created_at: '2026-12-02T09:00:00Z', updated_at: '2026-12-02T09:00:00Z',
  },
];

const stamp = (hours: number) => new Date(Date.parse('2026-12-11T12:00:00Z') - hours * 3_600_000).toISOString();
const projectOf = (id: string, name: string, role: string, extra: Record<string, unknown> = {}) => ({
  project_id: id, owner_email: role === 'owner' ? OWNER : 'alice@example.org', name, description: null, instructions: null, default_workflow_id: null,
  avatar_image_id: null, avatar_url: null, metadata: {}, status: 'active', sources: [], workflow_ids: [], active_schedule_count: 0, grants: [], agents: [],
  skills: [], is_shared_with_me: role !== 'owner', shared_by_email: role === 'owner' ? null : 'alice@example.org', granted_permission: null, caller_role: role, is_readonly_for_caller: role === 'viewer',
  created_at: stamp(500), updated_at: stamp(5), ...extra,
});

export interface SharingMockOptions {
  /** The caller's role in the project page tests. */
  projectRole?: 'owner' | 'manager' | 'member' | 'viewer';
  /** The status the next share request fails with, if any. */
  addFails?: number;
}

/** Mocks the skill, share and project routes of the sharing screens; returns what the page sent. */
export async function installSharingMock(page: Page, options: SharingMockOptions = {}) {
  const { projectRole = 'manager' } = options;
  const requests: { method: string; path: string; body: any }[] = [];
  let nextShare = 3;
  const shares = [
    { share_id: 'shr_1', skill_id: 'skill_release', audience_type: 'project', audience_id: 'proj_marketing', audience_label: 'Marketing', granted_by: OWNER, granted_at: stamp(30) },
    { share_id: 'shr_2', skill_id: 'skill_release', audience_type: 'user', audience_id: 'alice@example.org', audience_label: 'Alice Novak', granted_by: OWNER, granted_at: stamp(3) },
  ];
  const projectSkills = [
    { skill_id: 'skill_release', name: 'Release notes', description: 'Turns merged changes into release notes people can read.', owner_email: OWNER, share_id: 'shr_1', granted_by: OWNER, granted_at: stamp(30) },
    { skill_id: 'skill_style', name: 'Style guide', description: 'The house style for customer emails.', owner_email: 'alice@example.org', share_id: 'shr_9', granted_by: 'alice@example.org', granted_at: stamp(72) },
  ];
  const projects = [projectOf('proj_marketing', 'Marketing', projectRole), projectOf('proj_design', 'Design', 'owner'), projectOf('proj_sales', 'Sales', 'member')];
  const page_ = { items: [], cursor: null, next_cursor: null, has_more: false };

  await page.route((url) => /^\/api\/v1\/(skills|projects)(\/|$)/.test(url.pathname), async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const method = request.method();
    const body = request.postData() ? JSON.parse(request.postData()!) : null;
    if (method !== 'GET') requests.push({ method, path, body });
    const json = (value: unknown, status = 200) => route.fulfill({ status, json: value });
    const failure = (status: number, code: string, message: string) => json({ error: { code, message } }, status);

    if (path === '/api/v1/skills') return json(skills);
    if (path === '/api/v1/skills/skill_release/versions') return json([]);
    if (path === '/api/v1/skills/skill_release/shares' && method === 'GET') return json(shares);
    if (path === '/api/v1/skills/skill_release/shares' && method === 'POST') {
      if (options.addFails) return failure(options.addFails, 'forbidden', 'Sharing with a project needs the manager or owner role');
      const label = body.audience_type === 'instance' ? 'Everyone' : body.audience_type === 'project'
        ? projects.find((item) => item.project_id === body.audience_id)!.name : body.audience_id;
      const share = { share_id: `shr_${nextShare++}`, skill_id: 'skill_release', audience_type: body.audience_type, audience_id: body.audience_id ?? null, audience_label: label, granted_by: OWNER, granted_at: stamp(0) };
      shares.push(share);
      return json(share);
    }
    const removal = /^\/api\/v1\/skills\/([^/]+)\/shares\/([^/]+)$/.exec(path);
    if (removal && method === 'DELETE') {
      for (const list of [shares, projectSkills]) {
        const at = list.findIndex((item) => item.share_id === removal[2]);
        if (at >= 0) list.splice(at, 1);
      }
      return route.fulfill({ status: 204 });
    }

    if (path === '/api/v1/projects') return json(projects);
    if (path === '/api/v1/projects/proj_marketing/skills') return json(projectSkills);
    if (path === '/api/v1/projects/proj_marketing') return json({ ...projects[0], skills: projectSkills });
    if (/^\/api\/v1\/projects\/proj_marketing\/(conversations\/page|tasks\/page)$/.test(path)) return json(page_);
    if (path === '/api/v1/projects/proj_marketing/activity') return json({ deliverables: [], artifacts: [] });
    if (/^\/api\/v1\/projects\/proj_marketing\/[a-z/]+$/.test(path)) return json([]);
    return failure(404, 'not_found', 'Not mocked');
  });
  return { requests };
}
