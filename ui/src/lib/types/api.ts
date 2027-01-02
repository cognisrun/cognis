export type UserRole = 'admin' | 'user' | 'viewer' | 'service';
// Raw usage contracts have one owner; UI view models are defined separately.
export type UsageSummaryRequest = import('$lib/usage/wire').SummaryRequest;
export type UsageSummaryResponse = import('$lib/usage/wire').SummaryResponse;
export type UsageSummarySelector = import('$lib/usage/wire').Selector;
export type UsageSummaryInclusion = import('$lib/usage/wire').SummaryInclusion;
export type UsageCostBreakdowns = import('$lib/usage/wire').CostBreakdowns;
export type CompletionModeFamily = 'auto' | 'default' | 'direct';

export interface NavigationChatGroup {
  active_session_status: string | null;
  active_session_completion_reason: string | null;
  session_observed: boolean;
  has_unread: boolean;
  /** Missing on older backends; unsupported groups do not contribute a badge. */
  is_active?: boolean;
  pending_notification_types: string[];
  count: number;
}

export interface NavigationSummary {
  chat_groups: NavigationChatGroup[];
  dashboard: DashboardIssuesResponse['summary'];
  schedules: number;
  tasks: number;
}
export type ChatMode = 'default' | 'plan' | 'build';
export type ChatModeSource = 'one_shot' | 'conversation_override' | 'agent_default' | 'system_default';

export type AuthStatus = 'loading' | 'authenticated' | 'anonymous';

export interface UserSummary {
  email: string;
  name: string | null;
  role: UserRole;
  avatar_url?: string | null;
}

/** The signed-in person's own profile. */
export interface UserProfile extends UserSummary {
  username: string | null;
  /** Set once the username can no longer change. */
  username_locked_at: string | null;
  bio: string | null;
  federation_discoverable: boolean;
  /** Whether trusted instances may list the person in their people search. */
  federation_listed: boolean;
  /** `@name@domain` as claimed; `api.auth.checkShortHandle` tells whether it works. */
  short_handle: string | null;
  /** `@user@host` that the person may sign in with instead of the password. */
  home_identity: string | null;
  /** False for an account that signs in only through single sign-on. */
  has_password: boolean;
  profile_version: number;
}

/** `null` clears the avatar, bio or short handle; omit a field to keep it. */
export interface UserProfileUpdate {
  name?: string | null;
  avatar_image_id?: string | null;
  username?: string;
  bio?: string | null;
  federation_discoverable?: boolean;
  federation_listed?: boolean;
  short_handle?: string | null;
  /** `null` unlinks it and signs the account out everywhere. */
  home_identity?: null;
}

/** Another instance asks who the signed-in person is (docs/specs/08-federation.md, section 16.2). */
export interface LoginConsent {
  request_id: string;
  /** Host of the instance that asks. */
  instance: string;
  /** Email of the account that agrees. The answer names it and the handle again. */
  account: string;
  /** What it gets to know. Null for an account that gets its username with the first answer. */
  handle: string | null;
}

/** Whether a short handle works, and what its domain has to serve for it. */
export interface ShortHandleCheck {
  short_handle: string;
  state: 'works' | 'hidden' | 'not_found' | 'elsewhere' | 'unreachable' | 'not_allowed';
  /** Whom the domain names instead. */
  points_to: string | null;
  /** Where on the domain others ask, and what it has to answer there. */
  url: string;
  answer: Record<string, unknown>;
  /** Where the domain can forward that request instead, if this instance would answer it. */
  forward_to: string | null;
}

export interface UserDetail extends UserSummary {
  username: string | null;
  username_locked_at: string | null;
  /** `@user@host` that the person may sign in with instead of the password. */
  home_identity: string | null;
  is_active: boolean;
  created_at: string | null;
  updated_at: string | null;
  last_login_at: string | null;
  disabled_at: string | null;
  disabled_by: string | null;
  avatar_image_id: string | null;
  /** False for an account that signs in only through single sign-on. */
  has_password: boolean;
  sso_identities: SsoIdentity[];
}

/** Without a password the account signs in through single sign-on only. */
export interface UserCreatePayload {
  email: string;
  name?: string | null;
  password?: string;
  role?: UserRole;
  avatar_image_id?: string | null;
}

export type SsoProviderType = 'oidc' | 'gitlab' | 'google' | 'microsoft' | 'github';

/** An identity provider people can sign in with. */
export interface SsoProvider {
  id: string;
  name: string;
  type: SsoProviderType;
}

/** How people sign in to this server, besides email and password (`GET /api/auth/methods`). */
export interface AuthMethodsResponse {
  sso: SsoProvider[];
}

/** An account at an identity provider that a user signs in with. */
export interface SsoIdentity {
  provider: string;
  provider_name: string;
  /** False after the provider was removed from the configuration. */
  available: boolean;
  /** The address the provider last reported. */
  provider_email: string | null;
  linked_at: string;
  last_login_at: string | null;
}

/** `avatar_image_id: null` removes the avatar; omit it to keep the current one. */
export interface UserUpdatePayload {
  name?: string | null;
  role?: UserRole;
  password?: string;
  avatar_image_id?: string | null;
  username?: string;
  /** `null` unlinks it and signs the account out everywhere. */
  home_identity?: null;
}

export type UserThemePreference = 'system' | 'dark' | 'light';

export interface UserDisplayPreferences {
  theme: UserThemePreference;
  theme_family: import('$lib/theme/catalog').ThemeFamily;
  language: string;
  dashboard_workspace_windows: boolean;
  pinned_agents_collapsed: boolean;
  pinned_agents_order_by_activity: boolean;
  conversation_sidebar_sections: boolean;
  conversation_project_badge?: 'name' | 'icon' | 'monochrome' | 'hidden';
  conversation_sidebar_dense: boolean;
  /** The keys apps (Rich documents) answer to: the standard map or Vim's. */
  keymap: 'standard' | 'vim';
  /** Agents and apps kept in the dashboard dock, in order: `agent:<id>` or `app:<id>`. */
  dock_pins: string[];
  /** Dashboard notices the person dismissed or snoozed, by notice key (`<kind>:<issue id>`). */
  dismissed_notices: Record<string, DismissedNotice>;
}

/** A notice stays hidden while its severity is at or below `level`, and for a snooze until `until`. */
export interface DismissedNotice {
  level: 'critical' | 'warning' | 'info';
  until: string | null;
  /** When the server stored it; absent on a choice the page has not yet had confirmed. */
  at?: string | null;
}

export interface UserChatPreferences {
  enter_to_send: boolean;
  adapt_tts?: boolean;
  show_thinking_blocks: boolean;
  group_tool_calls: boolean;
  keep_assistant_messages_separate: boolean;
  show_internal_tool_calls: boolean;
  auto_recap: boolean;
}

export interface UserNotificationPreferences {
  include_content: boolean;
}

export type DockOpenItemKind = 'conversation' | 'agent' | 'task' | 'schedule' | 'artifact' | 'deliverable' | 'shared';

/** One item open in a dock scope on all the person's devices. */
export interface DockOpenItem {
  /** `<kind>:<id>`, the item's workspace window key. */
  item: string;
  kind: DockOpenItemKind;
  id: string;
  opened_at: string;
  last_active_at: string;
  title: string | null;
  agent_id: string | null;
  /** A conversation that is its agent's main chat. */
  main_chat: boolean;
}

export interface DockOpenItemsResponse {
  project_id: string | null;
  /** Grows with every change of the list: of two answers, the higher revision is the newer list. */
  revision: number;
  /** Most recently active first. */
  items: DockOpenItem[];
}

export interface UserPreferences {
  display: UserDisplayPreferences;
  chat: UserChatPreferences;
  notifications: UserNotificationPreferences;
}

export interface TokenResponse {
  token: string;
  refresh_token: string | null;
  expires_in: number;
  user: UserSummary;
}

export interface AuthSessionResponse {
  status: 'authenticated';
  user: UserSummary;
  expires_at: string;
  token?: string | null;
  refresh_token?: string | null;
  expires_in?: number | null;
  recovery_codes?: string[] | null;
}

export interface MfaChallengeResponse {
  status: 'mfa_required' | 'mfa_setup_required';
  method: 'totp';
  challenge_token: string;
  expires_in: number;
}

export interface MfaSetupResponse {
  status: 'mfa_setup';
  method: 'totp';
  challenge_token: string;
  secret: string;
  provisioning_uri: string;
}

export type AuthLoginResponse = AuthSessionResponse | MfaChallengeResponse;

export interface ExchangeTokenResponse {
  token: string;
  target: string;
  expires_in: number;
  ui_url: string;
}

export interface BootstrapStatusResponse {
  setup_available: boolean;
  setup_complete: boolean;
}

export interface ApiKeyMetadata {
  key_id: string;
  name: string;
  prefix: string;
  created_at: string | null;
  last_used_at: string | null;
  expires_at: string | null;
}

export interface ApiKeyCreateResponse extends ApiKeyMetadata {
  api_key: string;
}

export interface ProviderTestResult {
  ok: boolean;
  model_resolved: string | null;
  model_sent?: string | null;
  latency_ms: number | null;
  error_type: string | null;
  error_detail: string | null;
  tested_at: string | null;
  executor_routed?: boolean | null;
  executor_id?: string | null;
  executor_backend?: string | null;
  model_called?: boolean;
  message?: string | null;
}

export interface HarnessPrepareResult {
  provider_id: string;
  executor_ids: string[];
}

export interface ApiErrorPayload {
  code?: string;
  message?: string;
  details?: Record<string, unknown> | null;
}

export interface ApiErrorResponse {
  error?: ApiErrorPayload;
  detail?: string | ApiErrorPayload;
}

export interface CursorPage<T> {
  items: T[];
  cursor: string | null;
  has_more: boolean;
}

export type DashboardIssueSeverity = 'critical' | 'warning' | 'info';

export type DashboardIssueKind =
  | 'executor_unavailable'
  | 'executor_degraded'
  | 'executor_config_not_converged'
  | 'tool_observation_missing'
  | 'tool_observation_stale'
  | 'mcp_auth_fault'
  | 'mcp_runtime_fault'
  | 'schedule_failed'
  | 'schedule_auto_disabled'
  | 'provider_unavailable'
  | 'provider_health'
  | 'provider_quota'
  | 'provider_auth'
  | 'app_unhealthy'
  | 'getting_started';

export interface DashboardIssueResource {
  type:
    | 'executor'
    | 'mcp_server'
    | 'schedule'
    | 'provider'
    | 'setup'
    | 'llm_provider'
    | 'app';
  id: string;
  label: string;
}

export interface DashboardIssue {
  id: string;
  severity: DashboardIssueSeverity;
  kind: DashboardIssueKind;
  title: string;
  detail: string;
  resource: DashboardIssueResource;
  observed_at: string | null;
  action_url: string;
  action_label?: string;
  dismiss_token?: string | null;
  task_id?: string | null;
  task_retry_available?: boolean;
  /** A failed task's agent, the conversation it handles the incident in, and the person's request's progress. */
  agent_id?: string | null;
  agent_name?: string | null;
  agent_conversation_id?: string | null;
  agent_fix?: 'none' | 'working' | 'replied' | 'waiting' | 'awaiting_owner' | 'failed' | null;
  /** The key a dismissal of this notice is stored under; the server names its own, the page its own. */
  notice_key?: string;
}

export interface DashboardIssuesSummary {
  total: number;
  critical: number;
  warning: number;
  info: number;
  truncated: boolean;
}

export interface DashboardIssuesResponse {
  generated_at: string;
  issues: DashboardIssue[];
  summary: DashboardIssuesSummary;
}

export interface ConversationContext {
  type: string;
  ref: string | null;
  platform_data: Record<string, unknown>;
  memory_labels: Record<string, string>;
}

export interface ConversationTodoItem {
  content: string;
  status: string;
  priority?: string | null;
}

export interface ConversationStepState {
  step_run_id: string;
  step_name?: string | null;
  status: string;
  conversation_id?: string | null;
  session_id?: string | null;
  started_at?: string | null;
  completed_at?: string | null;
  todos: ConversationTodoItem[];
}

export interface ConversationTaskState {
  task_id: string;
  title?: string | null;
  status: string;
  current_step?: ConversationStepState | null;
  relevant_step?: ConversationStepState | null;
}

export interface ConversationPendingSummary {
  notification_id: string;
  notification_type: string;
  task_id?: string | null;
  step_name?: string | null;
  step_run_id?: string | null;
  question?: string | null;
  label?: string | null;
  message?: string | null;
  options?: unknown[];
  questions?: QuestionSetQuestion[];
  context?: Record<string, unknown> | null;
  metadata?: Record<string, unknown>;
  created_at?: string | null;
  // Safe managed-child origin metadata. Present when the notification's
  // conversation is a managed-conversation target; used only to label an
  // acknowledgement and, when an origin conversation id is present, to
  // offer navigation back to it. Never carries internal session ids.
  managed_conversation_title?: string | null;
  managed_target_agent_id?: string | null;
  managed_origin_conversation_id?: string | null;
  // Safe escalation-approval fields. Present when notification_type is
  // "escalation"; nullable/optional so other pending summary uses
  // (question, credential_request, auth_challenge) are unaffected.
  session_id?: string | null;
  call_id?: string | null;
  tool_call_id?: string | null;
  tool_name?: string | null;
  arguments_display?: Record<string, unknown> | null;
  risk?: string | null;
  reasoning?: string | null;
  timeout_seconds?: number | null;
}

export interface ConversationPendingState {
  notification_types: string[];
  pending_input?: ConversationPendingSummary | null;
  credential_request?: ConversationPendingSummary | null;
  auth_challenge?: ConversationPendingSummary | null;
  escalation?: ConversationPendingSummary | null;
}

export interface ConversationStateEnvelope {
  conversation_id: string;
  conversation_kind: 'normal' | 'task' | 'task_step' | 'external_channel';
  linked_task_id?: string | null;
  linked_step_run_id?: string | null;
  state_version: number;
  snapshot_generated_at: string;
  capabilities: string[];
  offsets: {
    active_session_id?: string | null;
    active_session_last_seq?: number | null;
    task_state_revision?: string | null;
    step_state_revision?: string | null;
  };
  active_turn: {
    has_active_turn: boolean;
    chat_mode?: string | null;
    chat_mode_source?: string | null;
  };
  active_session: {
    session_id?: string | null;
    status?: string | null;
    completion_reason?: string | null;
    todos?: ConversationTodoItem[];
  };
  task?: ConversationTaskState | null;
  pending: ConversationPendingState;
}

export interface ConversationStateDelta {
  delta_id: string;
  state_version: number;
  snapshot_required: boolean;
  changed_paths: string[];
  replace: Record<string, unknown>;
  source: {
    kind: string;
    task_id?: string | null;
    step_run_id?: string | null;
  };
}

export interface Conversation {
  project_icon?: string | null;
  project_name?: string | null;
  project_color?: string | null;
  project_avatar_url?: string | null;
  agent_display_name?: string | null;
  agent_avatar_url?: string | null;
  remote_agent?: RemoteAgentIdentity | null;
  /** A member of the project on another instance who wrote it. It is kept under the agent's owner. */
  author?: RemotePerson | null;
  can_continue?: boolean;
  /** Agents the caller may continue a read-only conversation with, the preferred one first. */
  continue_agent_ids?: string[];
  conversation_id: string;
  root_controller_conversation_id?: string | null;
  user_email: string;
  agent_id: string;
    agent_profile_id?: string | null;
    /** Conversation-level step profile limiting this chat's tools. */
    step_profile_id?: string | null;
    project_id: string | null;
    visibility?: ResourceVisibility;
    is_readonly_for_caller?: boolean;
    project_assignable?: boolean;
    title: string | null;
    title_source: string;
    /** Topic icon as `lucide:<name>` from the conversation icon allowlist. */
    icon?: string | null;
    icon_source?: 'unset' | 'cognis' | 'manual';
    context: ConversationContext;
    active_session_id: string | null;
    active_executor_id: string | null;
    active_executor_assigned_at: string | null;
    active_executor_expires_at: string | null;
    active_executor_source: string | null;
    active_session_status: string | null;
    active_session_completion_reason: string | null;
    active_session_updated_at?: string | null;
    active_turn_chat_mode: ChatMode | null;
    active_turn_chat_mode_source: ChatModeSource | null;
    pending_notification_types: string[];
    attention_actions?: AttentionActionSummary[];
    starred_at: string | null;
    status: string;
    last_message_at: string | null;
    last_read_at: string | null;
    has_unread: boolean;
    has_active_turn: boolean;
    managed_agent?: {
      channel: 'agent_work' | 'managed_agent_conversation';
      kind?: 'agent' | 'channel';
      link_id?: string | null;
      /** The work item its owner writes through; null for work a chat controls. */
      work_item_id?: string | null;
      controller_agent_id?: string | null;
      controller_conversation_id?: string | null;
      controller_session_id?: string | null;
      target_agent_id?: string | null;
      target_agent_profile_id?: string | null;
      conversation_state?: string | null;
      turn_state?: string | null;
      last_result_summary?: string | null;
      last_error?: string | null;
      control_metadata?: Record<string, unknown> | null;
      follow_up_conversation_id?: string | null;
      follow_up_session_id?: string | null;
      closed_reason?: string | null;
    } | null;
    created_at: string | null;
    updated_at: string | null;
  conversation_state?: ConversationStateEnvelope | null;
}

export interface MessageMetadata {
  private_controller_instruction?: boolean;
  ts?: string;
  channel?: string;
  sender?: string;
  untrusted?: boolean;
  /** Comments sent with this message; details load through the feedback API. */
  feedback?: {
    submission_id: string; manifest_hash: string;
    /** Content-free sizes of the comment list, so the row reserves its height while it loads. */
    count?: number; layout?: number[][];
  };
}

export interface SlashCommandSuggestion {
  kind: 'command' | 'parameter';
  command: string;
  value: string;
  label: string;
  insert_text: string;
  description?: string | null;
  suffix: 'space' | 'none';
  badges: string[];
}

export interface SlashCommandSuggestionsResponse {
  items: SlashCommandSuggestion[];
}

export interface AgentDirectChat {
  agent: Agent;
  conversation: Conversation;
}

export interface BackgroundWorkTodo {
  content: string;
  status: string;
  priority: string;
}

export type BackgroundWorkKind =
  | 'task'
  | 'managed_conversation'
  | 'delegated_session'
  | 'background_command'
  | 'loop'
  | 'goal';

export type BackgroundWorkAction = 'stop' | 'run_now';

export interface BackgroundWorkItem {
  kind: BackgroundWorkKind;
  work_id: string;
  /** Controls the current user may apply now; decided by the server. */
  actions: BackgroundWorkAction[];
  subtitle?: string | null;
  next_run_at?: string | null;
  expires_at?: string | null;
  controller_conversation_id: string;
  controller_session_id?: string | null;
  target_conversation_id?: string | null;
  task_id?: string | null;
  session_id?: string | null;
  parent_session_id?: string | null;
  executor_id?: string | null;
  title: string;
  agent_id: string;
  agent_profile_id?: string | null;
  status: string;
  started_at?: string | null;
  updated_at?: string | null;
  todos: BackgroundWorkTodo[];
}

export interface BackgroundCommandDetail {
  shell_id: string;
  executor_id: string;
  session_id: string | null;
  command: string;
  description?: string | null;
  cwd: string | null;
  pid: number | null;
  status: string;
  done?: boolean;
  completion_reason?: string | null;
  runtime_seconds: number;
  idle_seconds: number;
  exit_code: number | null;
  output_tail: string;
  output_chars: number;
  trimmed_chars: number;
}

export interface BackgroundWorkActionResult {
  kind: BackgroundWorkKind;
  work_id: string;
  action: BackgroundWorkAction;
  status: string;
}

export interface BackgroundWorkProjection {
  items: BackgroundWorkItem[];
  active_count: number;
  truncated: boolean;
  generated_at: string;
}

export interface WaitingConversationPage {
  conversations: CursorPage<Conversation>;
  active_conversation_ids: string[];
  /** Omitted by controllers predating the degraded-activity response contract. */
  activity_complete?: boolean;
}

export interface BackgroundWorkRead {
  background_work: BackgroundWorkProjection;
  background_work_changed: boolean;
  agent_direct_chats: AgentDirectChat[];
}

export interface SidebarProjection {
  agents: Agent[];
  agent_direct_chats: AgentDirectChat[];
  conversations: CursorPage<Conversation>;
  /** Complete filtered Waiting snapshot hydrated independently of history. */
  waiting_conversations?: Conversation[];
  /** Supplemental failure must not discard successful history/agents. */
  waiting_error?: string | null;
  context_types: string[];
  removed_conversation_ids?: string[];
  full_resync_required?: boolean;
  is_delta?: boolean;
  sync_timestamp?: string | null;
  sidebar_revision?: string | null;
  background_work?: BackgroundWorkProjection | null;
  background_work_changed?: boolean;
}

export interface ConversationOpenRequest {
  agent_id: string;
  agent_profile_id?: string | null;
  agent_profile_mode?: 'auto' | 'default' | null;
  context_type?: string;
  include_state?: boolean;
  candidate_conversation_ids?: string[];
  candidate_conversations?: LastOpenedConversationCandidate[];
}

export interface LastOpenedConversationCandidate {
  conversation_id: string;
  opened_at?: string | null;
  agent_id?: string | null;
  agent_profile_id?: string | null;
  context_type?: string | null;
}

/** The agent suggested for a new conversation (`POST /api/v1/conversations/route`). */
export interface ConversationAgentRoute {
  agent_id: string;
  confidence: number | null;
  reason: string;
  alternatives: { agent_id: string; confidence: number | null }[];
}

export interface ConversationTitleSuggestion {
  title: string | null;
  source: string;
  generated_at: string | null;
  available: boolean;
  reason: string | null;
}

export interface ManagedConversationActionResponse {
  status: string;
  conversation_id: string;
  managed_agent?: Conversation['managed_agent'];
  result?: Record<string, unknown> | null;
}

export interface ProjectSource {
  source_id: string;
  project_id: string;
  name: string;
  local_path: string | null;
  remote_url: string | null;
  default_branch: string | null;
  credential_ref: string | null;
  instructions: string | null;
  metadata: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
}

export interface ProjectGrant {
  grant_id: string;
  project_id: string;
  grantee_type: string;
  grantee_user_email: string | null;
  grantee_username?: string | null;
  grantee_group_id: string | null;
  permission: string;
  granted_by: string;
  granted_at: string | null;
  revoked_at: string | null;
  note: string | null;
  grantee_disabled?: boolean;
  /** Set when `grantee_type` is `remote_person`: somebody on another Cognis instance. */
  person?: RemotePerson | null;
  /** Only with `person`. A declined invitation also has a `revoked_at`. */
  status?: 'active' | 'declined' | 'revoked' | null;
}

export interface Project {
  color?: string;
  project_id: string;
  owner_email: string;
  owner_username?: string | null;
  owner_disabled?: boolean;
  name: string;
  description: string | null;
  instructions: string | null;
  default_workflow_id: string | null;
  avatar_image_id: string | null;
  avatar_url: string | null;
  metadata: Record<string, unknown>;
  status: string;
  sources: ProjectSource[];
  workflow_ids: string[];
  active_schedule_count: number;
  grants: ProjectGrant[];
  agents?: ProjectAgent[];
  /** Skills shared with the project; filled by the project detail only. */
  skills?: ProjectSkill[];
  /** Apps of the project the caller can read; filled by the project detail only. */
  apps?: ProjectApp[];
  is_shared_with_me: boolean;
  shared_by_email: string | null;
  granted_permission: string | null;
  caller_role?: ProjectRole | null;
  is_readonly_for_caller: boolean;
  created_at: string | null;
  updated_at: string | null;
}

/** An app of a project, as the project detail lists it. */
export interface ProjectApp {
  configuration_id: string;
  package_id: string;
  title: string;
  health_status: PackageHealthStatus;
  icon_url: string | null;
  entry: PackageEntryRef | null;
}

/** A skill shared with a project (`GET /api/v1/projects/{id}/skills`). */
export interface ProjectSkill {
  skill_id: string;
  name: string;
  description: string | null;
  owner_email: string | null;
  share_id: string;
  granted_by: string;
  granted_at: string;
}

export type SkillShareAudience = 'user' | 'project' | 'instance';

/** An active skill share (`/api/v1/skills/{id}/shares`). */
export interface SkillShare {
  share_id: string;
  skill_id: string;
  audience_type: SkillShareAudience;
  audience_id: string | null;
  audience_label: string;
  audience_username?: string | null;
  granted_by: string;
  granted_at: string;
}

export type ResourceVisibility = 'project' | 'private';
export type ProjectRole = 'owner' | 'manager' | 'member' | 'viewer';
export type ProjectGrantRole = Exclude<ProjectRole, 'owner'>;
export type ExecutorScope = 'owner_executor' | 'grantee_executor';

export interface ProjectAgent {
  project_id: string;
  agent_id: string;
  agent_name: string;
  agent_display_name: string | null;
  agent_description: string | null;
  agent_avatar_url: string | null;
  agent_owner_email: string;
  is_default: boolean;
  executor_scope: ExecutorScope;
  shared_with_members: boolean;
  /** Whether its owner lets members on other Cognis instances use it, in a project of somebody else. */
  shared_with_remote_members?: boolean;
  added_by: string;
  is_owned_by_caller: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface AgentSkillUsage {
  skill_id: string;
  name: string;
  assignment: 'attached' | 'unattached' | 'global' | 'auto_loaded';
  load_count: number;
  search_load_count: number;
  last_loaded_at: string | null;
  suggestion: 'consider_removing' | 'consider_attaching' | null;
}

export interface AgentProjectAssignment {
  project_id: string;
  project_name: string;
  project_avatar_url: string | null;
  project_status: string;
  is_default: boolean;
  executor_scope: ExecutorScope;
  caller_role: ProjectRole | null;
  shared_with_members?: boolean;
  shared_with_remote_members?: boolean;
}

export interface ProjectTaskSummary {
  task_id: string;
  title: string | null;
  status: string;
  agent_id: string | null;
  workflow_id: string | null;
  created_by: string;
  visibility: ResourceVisibility;
  is_readonly_for_caller: boolean;
  created_at: string | null;
  updated_at: string | null;
  priority: number;
  source_type: string;
  source_ref: string | null;
  started_at: string | null;
  completed_at: string | null;
  result_summary: string | null;
}

export interface ProjectActivity {
  deliverables: Array<{
    deliverable_id: string;
    title: string | null;
    format: string;
    status: string;
    conversation_id: string | null;
    task_id: string | null;
    step_run_id?: string | null;
    is_readonly_for_caller?: boolean;
    content_preview?: string | null;
    created_at: string | null;
    lineage_id?: string | null;
    revision?: number;
    icon?: DeliverableIcon | null;
  }>;
  artifacts: Array<{
    artifact_id: string;
    filename: string;
    mime_type: string;
    size_bytes: number;
    kind: string;
    purpose: string;
    conversation_id: string | null;
    owner_email: string | null;
    created_at: string | null;
    lineage_id?: string | null;
    revision?: number;
  }>;
}

export interface MessageEvent {
  seq: number | null;
  session_id?: string | null;
  type: string;
  data: Record<string, unknown>;
  timestamp: string | null;
}

export interface ArtifactTextPreview {
  artifact_id: string;
  filename: string;
  mime_type: string;
  size_bytes: number;
  content: string;
  truncated: boolean;
  preview_kind: 'csv' | 'markdown' | 'mermaid' | 'text';
  table?: { headers: string[]; rows: string[][] };
  rich_payload: unknown;
}

export interface AttachmentRef {
  artifact_id: string;
  kind: string;
  mime_type: string;
  filename: string;
  size_bytes: number;
  url?: string | null;
  app_delivery_id?: string | null;
  /**
   * Optional metadata used by the composer for voice recordings to render an
   * inline audio player. Server-side AttachmentRef does not include this; it
   * is populated only on the client during the iMessage-style record flow.
   */
  duration_seconds?: number | null;
  /** Local Blob URL for client-side playback before send. */
  blob_url?: string | null;
  /**
   * Marks the attachment as a voice recording so the composer transcribes it
   * before sending and strips it from the outgoing turn payload.
   */
  voice_recording?: boolean;
  /**
   * Client-only upload tracking. Present while a picked file is uploading in
   * the background (`artifact_id` is then a `local:` placeholder). Stripped
   * before attachments are sent to the server. `queued` waits for an upload
   * slot; `rejected` was refused before upload (for example, too large).
   */
  local_id?: string;
  upload_state?: 'queued' | 'uploading' | 'uploaded' | 'failed' | 'rejected';
  upload_progress?: number;
  upload_error?: string | null;
}

/** Server-advertised chat attachment limits (`GET /api/v1/artifacts/upload/limits`). */
export interface AttachmentUploadLimits {
  max_upload_bytes: number;
  max_attachments_per_message: number;
}

export interface FileDiff {
  path: string;
  diff: string;
  truncated?: boolean;
  original_size?: number;
  omitted_count?: number;
}

export interface ActiveStreamSnapshot {
  conversation_id: string;
  session_id: string;
  message_id: string;
  turn_id?: string | null;
  retry_reason?: string | null;
  retry_source_turn_id?: string | null;
  content: string;
  chunk_count: number;
  content_offset: number;
  updated_at?: string | null;
}

export interface MessageRuntimeMetadata {
  agent_id?: string;
  agent_name?: string;
  agent_display_name?: string | null;
  requested_agent_profile_id?: string | null;
  agent_profile_id?: string | null;
  agent_profile_source?: string | null;
  agent_profile_synthetic?: boolean | null;
  provider_id?: string | null;
  model?: string | null;
  reasoning_effort?: string | null;
  fast_mode?: boolean | null;
  reasoning_mode?: string | null;
}

export interface ToolOutputPresentationMetadata {
  output_size?: number;
  truncated?: boolean;
  agent_visible_truncated?: boolean;
  has_full_output?: boolean;
  recovery_call_id?: string | null;
  tool_output_artifact_id?: string | null;
  anchors_available?: boolean;
  anchor_count?: number;
  transport_truncated?: boolean;
  live_output_available?: boolean;
  output_page_available?: boolean;
}

export interface ActiveToolOutputSnapshot extends ToolOutputPresentationMetadata {
  conversation_id: string;
  session_id: string;
  call_id: string;
  tool_name: string;
  turn_id?: string | null;
  status: string;
  result: string;
  stream?: string | null;
  is_error?: boolean;
  chunk_count?: number;
  content_offset?: number;
  updated_at?: string | null;
}

export interface ToolOutputChunk {
  index: number;
  offset: number;
  stream?: string | null;
  text: string;
}

export interface ToolOutputPageResponse {
  conversation_id: string;
  session_id?: string | null;
  call_id: string;
  status: string;
  source: 'live_spool' | 'stored_output' | 'event_preview' | string;
  content: string;
  chunks: ToolOutputChunk[];
  offset: number;
  limit: number;
  next_offset?: number | null;
  prev_offset?: number | null;
  has_more_before: boolean;
  has_more_after: boolean;
  output_size: number;
  total_lines?: number | null;
  recoverable: boolean;
  truncated: boolean;
  spool_truncated: boolean;
}

export interface ActiveThinkingBlockSnapshot {
  block_id: string;
  title: string;
  content: string;
  source: string;
  complete: boolean;
  started_at?: string | null;
  completed_at?: string | null;
  duration_ms?: number | null;
  provider_block_index?: number | null;
}

export interface ActiveThinkingSnapshot {
  session_id: string;
  message_id: string;
  turn_id?: string | null;
  blocks: ActiveThinkingBlockSnapshot[];
  updated_at?: string | null;
}

export type SearchKind = 'reasoning' | 'intention' | 'summary';
export type SearchMode = 'auto' | 'lexical' | 'vector' | 'hybrid';

export interface SearchBackends {
  lexical: string;
  vector: string;
  mode_used: string;
}

export interface SearchMatch {
  session_id: string;
  kind: SearchKind | string;
  ref_id: string | null;
  role: string | null;
  ts: string | null;
  snippet: string;
  score: number;
  score_breakdown: Record<string, number>;
  agent_id: string | null;
  session_title: string | null;
  session_intention: string | null;
}

export interface SearchLexicalCapabilities {
  backend: string;
  unaccent: boolean;
  pg_trgm: boolean;
  kinds: string[];
}

export interface SearchVectorState {
  provider: string;
  model: string | null;
  dim: number | null;
  sparse_model: string | null;
  queue_depth: number;
  last_index_at: string | null;
  backfill_status: string;
  backfill_total: number | null;
  backfill_processed: number | null;
  backfill_job_id: string | null;
}

export interface SearchHealth {
  enabled: boolean;
  lexical: SearchLexicalCapabilities;
  vector: SearchVectorState;
  notes: string[];
}

export interface ConversationSearchMatch {
  conversation_id: string;
  conversation_title: string | null;
  agent_id: string;
  project_id: string | null;
  status: string;
  session_id: string;
  intaris_session_id: string;
  title: string | null;
  intention: string | null;
  last_activity_at: string | null;
  match_count: number;
  top_match: SearchMatch;
  extra_matches: SearchMatch[];
  kind_rank: number;
}

export interface ConversationSearchResponse {
  matches: ConversationSearchMatch[];
  next_cursor: string | null;
  total_estimated: number | null;
  backend: SearchBackends;
}

export interface ConversationFlatSearchMatch {
  conversation_id: string;
  conversation_title: string | null;
  agent_id: string;
  project_id: string | null;
  status: string;
  session_id: string;
  intaris_session_id: string;
  match: SearchMatch;
  kind_rank: number;
}

export interface ConversationFlatSearchResponse {
  matches: ConversationFlatSearchMatch[];
  next_cursor: string | null;
  total_estimated: number | null;
  backend: SearchBackends;
}

export interface Session {
  session_id: string;
  activity_scope_id: string;
  conversation_id: string;
  parent_session_id: string | null;
  previous_session_id: string | null;
  user_email: string;
  agent_id: string;
  agent_profile_id?: string | null;
  model_override?: string | null;
  model_override_provider_id?: string | null;
  reasoning_effort_override?: string | null;
  fast_mode_override?: boolean | null;
  runtime_override_revision?: number;
  delegation_mode: string | null;
  delegation_task: string | null;
  status: string;
  intaris_session_id: string | null;
  mnemory_session_id: string | null;
  started_at: string | null;
  idle_since: string | null;
  completed_at: string | null;
  completion_reason: string | null;
  result_summary: string | null;
  result_content: string | null;
  result_anchors: Record<string, unknown>[] | null;
  result_sections: Record<string, unknown>[] | null;
  updated_at: string | null;
}

export interface IntarisSessionDetail {
  analytics_enabled?: boolean;
  guardrails_enabled?: boolean;
  inference_target?: { provider_id: string; model: string; requested: string; reason: string } | null;
  session_id: string;
  intaris_session_id: string;
  title: string | null;
  intention: string | null;
  summary: string | null;
  status: string;
  maximum_outcome?: 'deny' | 'escalate' | 'approve' | null;
  escalation_timeout_seconds?: number | null;
  total_calls: number;
  approved_count: number;
  denied_count: number;
  escalated_count: number;
  context_usage?: ContextUsage | null;
  token_usage?: TokenUsage | null;
  last_generation?: GenerationPerformanceSnapshot | null;
  runtime_selection?: RuntimeSelection | null;
}

export interface RuntimeSelection {
  revision: number;
  profile_id: string;
  profile_source: string;
  model: string | null;
  provider_id: string | null;
  model_source: string;
  reasoning_effort: string | null;
  reasoning_effort_source: string;
  fast_mode: boolean | null;
  fast_mode_source: string;
}

export interface AgentRuntimeProfile {
  profile_id: string;
  description?: string;
  provider_id?: string | null;
  model?: string | null;
  reasoning_effort?: string | null;
  fast_mode?: boolean | null;
  /** Context window limit in tokens; null inherits llm_config.context_window_limit. */
  context_window_limit?: number | null;
  system_prompt_extra?: string | null;
  memory_enabled?: boolean | null;
  memory_backend_options?: Record<string, unknown>;
  enabled?: boolean;
  agent_switchable?: boolean;
  quick_switch?: boolean;
  quick_switch_index?: number;
  quick_switch_color?: 'neutral' | 'blue' | 'teal' | 'amber' | 'violet' | 'rose';
}

/** Request body for POST /api/v1/agents/context-window-preview. */
export interface ContextWindowPreviewRequest {
  provider_id?: string | null;
  model?: string | null;
  max_tokens?: number | null;
  include_limits?: number[];
}

/** Budget derived from one context window limit; null limit means the model maximum. */
export interface ContextWindowOption {
  context_window_limit: number | null;
  effective_context_window: number;
  available_prompt_tokens: number;
  trigger_tokens: number;
  cross_turn_target_tokens: number;
  within_turn_target_tokens: number;
}

export interface ContextWindowPreview {
  provider_id: string | null;
  model: string;
  catalog_context_window: number;
  catalog_max_input_tokens: number | null;
  minimum_context_window_limit: number;
  slider_min_tokens: number;
  slider_step_tokens: number;
  /** Anchor ticks below the catalog window, ascending. */
  anchors: number[];
  /** Smallest limit that already yields the model-maximum budget; null when none does. */
  no_effect_from_limit: number | null;
  /** Slider grid below the catalog window, stored off-grid values, then the model maximum (null). */
  options: ContextWindowOption[];
}

export interface AgentCapabilities {
  /** Intaris analytics, independent of guardrails. Defaults to true. */
  analytics_enabled?: boolean;
  /** Provider-owned memory backend id. */
  memory_backend: string;
  memory_backend_options?: Record<string, unknown>;
  /** Guardrails backend: "intaris" (default) | "none" */
  guardrails_backend: string;
  intaris_evaluation?: IntarisEvaluation;
  /** Used only by the "rules" evaluation. Defaults to "balanced". */
  guardrails_preset?: GuardrailsPreset;
  minimum_outcome?: 'deny' | 'escalate' | 'approve' | null;
  maximum_outcome?: 'deny' | 'escalate' | 'approve' | null;
  /** "unattended" denies Intaris escalations instead of asking the user. */
  approval_mode?: 'ask' | 'unattended';
  escalation_timeout_seconds?: number | null;
}

export interface MemoryModeDescriptor {
  id: string;
  label: string;
  description: string;
  recommended_for: string;
  tooltip: string;
  behavior: {
    core_bootstrap: boolean;
    auto_recall: boolean;
    auto_remember: boolean;
    tools: boolean;
  };
}

export interface MemoryBackendDescriptor {
  id: string;
  display_name: string;
  description: string;
  defaults: Record<string, unknown>;
  merge_semantics: 'shallow_field_override';
  modes: MemoryModeDescriptor[];
}

export interface MemoryBackendList {
  /** Installed backends only. */
  items: MemoryBackendDescriptor[];
  /** The backend this controller writes to new agents. */
  new_agent_default: string;
}

export type MemoryImportBackend = 'mnemory' | 'notes';

export interface AgentMemoryImportResult {
  source: MemoryImportBackend;
  target: MemoryImportBackend;
  copied: number;
  already_copied: number;
  /** Reason (over_budget, agent_notes, empty) -> count. */
  skipped: Record<string, number>;
}

/**
 * The agent of another instance that answers in a chat. Its names come from there: show them as plain text,
 * and always with the instance.
 */
export interface RemoteAgentIdentity {
  /** Starts another chat with it. */
  agent_id: string;
  item_id: string;
  name: string;
  /** Both empty for an external agent. */
  owner_name: string;
  owner_handle: string;
  /** The host that answers. */
  instance: string;
  /** An agent outside Cognis that the person added themselves. */
  is_external?: boolean;
  /** The project of that instance through which the person has the agent. Its chats can be shared with it. */
  project_id?: string | null;
  project_name?: string | null;
}

/** How an external agent wants to know who asks. */
export interface ExternalWayIn {
  kind: 'none' | 'bearer' | 'api_key' | 'oauth2';
  header: string | null;
  token_url: string | null;
  scopes: string[];
}

/** What the Agent Card of an external agent says. All of it is what the agent claims: show it as plain text. */
export interface ExternalAgentCard {
  name: string;
  description: string;
  provider: string;
  host: string;
  card_url: string;
  skills: { name: string; description: string }[];
  streaming: boolean;
  takes_files: boolean;
  ways_in: ExternalWayIn[];
  /** Names what was shown, to confirm exactly that. */
  terms: string;
}

/** `GET /api/v1/external-agents`: an agent outside Cognis that the person added. */
export interface ExternalAgent {
  external_agent_id: string;
  /** Starts a chat with it. */
  agent_id: string;
  name: string;
  own_name: string | null;
  status: 'ready' | 'review' | 'unavailable';
  review: 'card' | 'way_in' | 'credential' | null;
  problem: string | null;
  card: ExternalAgentCard;
  way_in: ExternalWayIn;
  /** A reference to the stored credential, never its value. */
  credential: string | null;
  client_id: string | null;
  local_conversation_id: string | null;
  created_at: string;
  updated_at: string;
}

/** `GET /api/v1/agents/{id}/access-keys`: a key with which a program outside Cognis uses the agent. */
export interface AccessKey {
  access_key_id: string;
  agent_id: string;
  name: string;
  /** `not_shown`: nobody has seen the key yet. `unavailable`: it does not work now, for `unavailable_reason`. */
  status: 'active' | 'not_shown' | 'expired' | 'unavailable';
  unavailable_reason?: AccessKeyRefusal | null;
  step_profile_id: string;
  returns_documents: boolean;
  origin: string | null;
  expires_at: string | null;
  last_used_at: string | null;
  created_at: string;
}

/**
 * Why a program with a key cannot use an agent now: access keys are turned off, this instance has
 * no public address, or the program's address is on the list of blocked instances.
 */
export type AccessKeyRefusal = 'access_keys_disabled' | 'no_public_address' | 'origin_blocked';

/** `GET /api/v1/agents/{id}/access-keys`. */
export interface AccessKeyPage {
  keys: AccessKey[];
  card_url: string | null;
  /** Why no key works here at the moment, or null. */
  unavailable_reason?: AccessKeyRefusal | null;
}

/** The only answer that has the key itself. Never keep it. */
export interface AccessKeySecret {
  secret: string;
  card_url: string;
}

/** What people on other instances get from an agent. */
export interface AgentFederation {
  step_profile_id: string;
  returns_documents: boolean;
}

/** What the person confirmed after they saw a card. */
export interface ExternalWayInChoice {
  terms: string;
  way_in: number;
  credential: string;
  client_id: string;
}

export interface Agent {
  /** Set for an agent of another instance, which has nothing else than its name here. */
  remote_agent?: RemoteAgentIdentity;
  is_contact_only?: boolean;
  contact_conversation_id?: string | null;
  agent_id: string;
  owner_email: string;
  name: string;
  display_name: string | null;
  description: string | null;
  system_prompt: string | null;
  personality: Record<string, unknown> | null;
  skills: Record<string, unknown> | null;
  tools: Record<string, unknown> | null;
  permissions: Record<string, unknown> | null;
  llm_config: Record<string, unknown> | null;
  capabilities?: AgentCapabilities | null;
  agent_profiles?: Record<string, AgentRuntimeProfile>;
  default_agent_profile_id?: string | null;
  execution: Record<string, unknown> | null;
  personality_synced: boolean;
  personality_sync_error: string | null;
  personality_sync_checked_at: string | null;
  avatar_url: string | null;
  avatar_image_id: string | null;
  agent_type: string;
  is_system: boolean;
  hidden: boolean;
  editable_fields: string[];
  has_overrides: boolean;
  disabled: boolean;
  disableable: boolean;
  sync_metadata: Record<string, unknown> | null;
  is_shared_with_me: boolean;
  shared_by_email: string | null;
  granted_permission: string | null;
  executor_scope: string | null;
  is_readonly_for_caller: boolean;
  shared_via_project_ids?: string[];
  status: string;
  created_at: string | null;
  updated_at: string | null;
}

/** The app setup (agent template) that made an agent: GET /agents/{id}/template. */
export interface AgentTemplateResponse {
  configuration_id: string;
  package_id: string;
  package_version: string;
  title: string;
  /** Parts of the agent the person changed; the setup never writes over them. */
  kept_groups: string[];
  /** The same parts as a review names them, in the same order. */
  kept_labels: string[];
}

export interface AgentGrant {
  grant_id: string;
  agent_id: string;
  grantee_type: string;
  grantee_user_email: string | null;
  grantee_username?: string | null;
  grantee_group_id: string | null;
  permission: string;
  executor_scope: string;
  granted_by: string;
  granted_at: string | null;
  revoked_at: string | null;
  note: string | null;
  grantee_overrides: Record<string, unknown> | null;
  grantee_disabled?: boolean;
  // Only for grantee_type 'remote_person': somebody on another Cognis instance.
  grantee_handle?: string | null;
  grantee_name?: string | null;
}

/** What people on other instances who have an agent get. */
export interface AgentFederation {
  step_profile_id: string;
  returns_documents: boolean;
}

export type KnowledgebaseStatus = 'active' | 'archived' | 'deleted';

export interface KnowledgebaseModel {
  knowledgebase_id: string;
  owner_email: string | null;
  access_level: 'owner' | 'shared';
  name: string;
  description: string | null;
  status: KnowledgebaseStatus;
  metadata_schema: Record<string, unknown>;
  settings: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
  archived_at: string | null;
}

export interface KnowledgebaseShareRequest {
  user_email: string;
  permission: 'view';
  note?: string | null;
}

export interface KnowledgebaseShareModel {
  grant_id: string;
  user_email: string;
  user_name: string | null;
  user_username?: string | null;
  user_disabled?: boolean;
  permission: 'view';
  granted_at: string;
  note: string | null;
}

export interface KnowledgebaseShareCandidate {
  email: string;
  name: string | null;
  username?: string | null;
}

export interface KnowledgebaseCreateRequest {
  name: string;
  description?: string | null;
  metadata_schema?: Record<string, unknown>;
  settings?: Record<string, unknown>;
}

export interface KnowledgebaseUpdateRequest {
  name?: string;
  description?: string | null;
  metadata_schema?: Record<string, unknown>;
  settings?: Record<string, unknown>;
  status?: 'active' | 'archived';
}

export interface KnowledgebaseHealth {
  enabled: boolean;
  vector_backend: string;
  embedding_route_configured: boolean;
  healthy: boolean;
  notes: string[];
}

export interface KnowledgebaseCapabilities {
  enabled: boolean;
  vector_backend: string;
  backend_ready: boolean;
  embedding_ready: boolean;
  indexer_ready: boolean;
  ask_ready: boolean;
  supported_mime_types: string[];
  supported_extensions: string[];
  limits: Record<string, number>;
  notes: string[];
}

export type KnowledgebaseArtifactStatus =
  | 'queued'
  | 'running'
  | 'indexed'
  | 'stale'
  | 'failed'
  | 'removed'
  | 'detached';

export interface KnowledgebaseArtifactModel {
  kb_artifact_id: string;
  knowledgebase_id: string;
  source_path: string | null;
  artifact_id: string | null;
  pending_artifact_id: string | null;
  pending_source_hash: string | null;
  active_generation: number;
  desired_generation: number;
  status: KnowledgebaseArtifactStatus;
  source_hash: string | null;
  source_filename: string | null;
  source_mime_type: string | null;
  source_size_bytes: number | null;
  metadata: Record<string, unknown>;
  chunk_count: number;
  last_job_id: string | null;
  last_error: string | null;
  last_diagnostics: Record<string, unknown>;
  attached_at: string | null;
  indexed_at: string | null;
  stale_at: string | null;
  removed_at: string | null;
}

/**
 * Generic ingested-document view of a knowledgebase artifact.
 *
 * This is a client-only projection: today it is derived from
 * `KnowledgebaseArtifactModel` (see `documentFromArtifact` in
 * `$lib/knowledge/documents.ts`). When a dedicated `documents` backend
 * endpoint lands it is expected to return this exact shape directly;
 * only `$lib/api/client.ts` document methods need to change.
 */
export interface KnowledgebaseDocumentModel {
  doc_id: string;
  knowledgebase_id: string;
  artifact_id: string | null;
  display_name: string;
  /** Generic folder-relative path used to reconstruct a browse tree. Null for flat/unpathed uploads. */
  source_path: string | null;
  mime_type: string | null;
  size_bytes: number | null;
  status: KnowledgebaseArtifactStatus;
  chunk_count: number;
  metadata: Record<string, unknown>;
  last_job_id: string | null;
  last_error: string | null;
  attached_at: string | null;
  indexed_at: string | null;
}

export interface KnowledgebaseDocumentListResponse {
  documents: KnowledgebaseArtifactModel[];
  next_cursor: string | null;
}

export interface KnowledgebaseDocumentDetail extends KnowledgebaseArtifactModel {
  last_job: KnowledgebaseIndexJobModel | null;
}

export type KnowledgebaseDocumentConflictPolicy = 'skip' | 'replace' | 'keep_both';

export type KnowledgebaseDocumentUploadStatus =
  | 'created'
  | 'updated'
  | 'unchanged'
  | 'skipped'
  | 'failed';

export interface KnowledgebaseDocumentUploadOutcome {
  filename: string;
  source_path: string | null;
  status: KnowledgebaseDocumentUploadStatus;
  artifact_id: string | null;
  kb_artifact_id: string | null;
  job_id: string | null;
  error_code: string | null;
  message: string | null;
}

export interface KnowledgebaseDocumentUploadResponse {
  outcomes: KnowledgebaseDocumentUploadOutcome[];
}

export interface KnowledgebaseDocumentContentResponse {
  kb_artifact_id: string;
  artifact_id: string;
  source_path: string | null;
  content_mode: 'source' | 'extracted';
  mime_type: string;
  text: string;
  size_bytes: number;
  extraction_method: string | null;
  diagnostics: Record<string, unknown>;
}

export type KnowledgebaseJobStatus = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export type KnowledgebaseJobType =
  | 'index_artifact'
  | 'reindex_artifact'
  | 'delete_artifact_index'
  | 'delete_stale_vectors'
  | 'rebuild_knowledgebase';

export interface KnowledgebaseIndexJobModel {
  job_id: string;
  knowledgebase_id: string;
  kb_artifact_id: string | null;
  artifact_id: string | null;
  generation: number;
  job_type: KnowledgebaseJobType;
  status: KnowledgebaseJobStatus;
  attempts: number;
  error: string | null;
  diagnostics: Record<string, unknown>;
  chunks_indexed: number;
  chunks_deleted: number;
  queued_at: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface KnowledgebaseChunkLocator {
  artifact_id: string;
  artifact_hash: string | null;
  chunk_id: string;
  chunk_index: number;
  char_start: number | null;
  char_end: number | null;
  byte_start: number | null;
  byte_end: number | null;
  line_start: number | null;
  line_end: number | null;
  page_start: number | null;
  page_end: number | null;
  paragraph_start: number | null;
  paragraph_end: number | null;
  timestamp_start_ms: number | null;
  timestamp_end_ms: number | null;
  extraction_method: string;
}

export interface KnowledgebaseSourceCitation {
  artifact_id: string;
  filename: string | null;
  mime_type: string | null;
  locator: KnowledgebaseChunkLocator;
}

export type KnowledgebaseFilterOp = 'eq' | 'in' | 'contains' | 'overlap' | 'gte' | 'lte' | 'between';

export interface KnowledgebaseFilter {
  field: string;
  op: KnowledgebaseFilterOp;
  value: unknown;
}

export interface KnowledgebaseSearchRequest {
  query: string;
  limit?: number;
  filters?: KnowledgebaseFilter[];
}

export interface KnowledgebaseSearchMatch {
  chunk_id: string;
  kb_artifact_id: string;
  artifact_id: string;
  snippet: string;
  score: number;
  score_breakdown: Record<string, number>;
  metadata: Record<string, unknown>;
  citation: KnowledgebaseSourceCitation;
}

export interface KnowledgebaseSearchResponse {
  matches: KnowledgebaseSearchMatch[];
  diagnostics: Record<string, unknown>;
}

export interface KnowledgebaseSourceContextRequest {
  chunk_id: string;
  before_chars?: number;
  after_chars?: number;
}

export interface KnowledgebaseSourceContextResponse {
  chunk_id: string;
  artifact_id: string;
  text: string;
  locator: KnowledgebaseChunkLocator;
  warnings: string[];
}

export interface KnowledgebaseDiagnostics {
  enabled: boolean;
  artifact_counts: Record<string, number>;
  job_counts: Record<string, number>;
  chunk_count: number;
  backend_health: Record<string, unknown>;
}

export interface KnowledgebaseAttachRequest {
  artifact_id: string;
  source_path?: string | null;
  metadata?: Record<string, unknown>;
}

export type KnowledgebaseAskStatus = 'answered' | 'insufficient_evidence' | 'error';

export interface KnowledgebaseAskError {
  code: 'synthesis_timeout' | 'provider_error' | 'invalid_response' | 'unsupported_citation';
  message: string;
  correlation_id: string | null;
}

export interface KnowledgebaseFacetRequest {
  fields: string[];
  filters?: KnowledgebaseFilter[];
  search?: Record<string, string>;
  limit_per_field?: number;
}

export interface KnowledgebaseFacetValue { value: unknown; count: number; }
export interface KnowledgebaseFacetField {
  field: string;
  type: 'string' | 'number' | 'boolean' | 'datetime' | 'array';
  values: KnowledgebaseFacetValue[];
  cardinality: number;
  truncated: boolean;
}
export interface KnowledgebaseFacetResponse {
  fields: KnowledgebaseFacetField[];
  documents_scanned: number;
}

export interface KnowledgebaseAskRequest {
  question: string;
  filters: KnowledgebaseFilter[];
  limit: number;
  max_answer_tokens?: number;
}

export interface KnowledgebaseAskResponse {
  status: KnowledgebaseAskStatus;
  answer: string | null;
  cited_chunk_ids: string[];
  matches: KnowledgebaseSearchMatch[];
  error: KnowledgebaseAskError | null;
}

export interface ToolParameterProperty {
  type: string;
  description?: string;
  enum?: string[];
  items?: Record<string, unknown>;
  properties?: Record<string, ToolParameterProperty>;
  required?: string[];
}

export interface ToolParameters {
  type?: string;
  properties?: Record<string, ToolParameterProperty>;
  required?: string[];
}

export interface ToolDefinitionSummary {
  tool_id?: string | null;
  name: string;
  description: string;
  parameters: ToolParameters;
  category: string;
  profile_group?: string | null;
  read_only: boolean;
  capabilities: string[];
  classification_status?: string | null;
  classification_source?: string | null;
  classification_confidence?: number | null;
  source: ToolSource;
  timeout_seconds: number;
  non_bypassable: boolean;
  aliases?: Array<Record<string, unknown>>;
  canonical_name?: string | null;
  primary_name?: string | null;
  configurable?: boolean;
  surfaces?: Record<string, string>;
}

export interface ToolSource {
  type: string;
  server_name?: string | null;
  server_id?: string | null;
  raw_tool_name?: string | null;
  skill_id?: string | null;
  skill_version_id?: string | null;
  skill_content_hash?: string | null;
}

export interface EffectiveToolItem {
  tool_id: string;
  name: string;
  description: string;
  category: string;
  profile_group?: string | null;
  read_only: boolean;
  capabilities: string[];
  classification_status?: string | null;
  classification_source?: string | null;
  classification_confidence?: number | null;
  source: ToolSource;
  permission: string;
  enabled: boolean;
  disabled_reason?: string | null;
  timeout_seconds: number;
  non_bypassable: boolean;
  aliases?: Array<Record<string, unknown>>;
  canonical_name?: string | null;
  primary_name?: string | null;
  configurable?: boolean;
  surfaces?: Record<string, string>;
  /**
   * Stage 36: ids of assigned executors that observe this tool. Empty
   * for non-executor (controller) tools.
   */
  available_on?: string[];
}

export interface EffectiveToolsState {
  tools: EffectiveToolItem[];
  connected: boolean;
  observed_at: string | null;
  stale_after: string | null;
}

export interface EffectiveToolsExecutorSummary {
  executor_id: string | null;
  executor_type: string | null;
  selection_source: string;
  /**
   * Stage 36 multi-executor agents — populated when this entry is part
   * of the agent's full assigned pool (primary + additional). Optional
   * for back-compat with the singular ``executor`` field.
   */
  is_primary?: boolean | null;
  is_active?: boolean | null;
  state?: string | null;
  description?: string | null;
}

export interface EffectiveToolsResponse {
  /** Active or primary executor (back-compat). */
  executor: EffectiveToolsExecutorSummary;
  /**
   * Stage 36: full assigned pool (primary executors first, then
   * additional). Empty when the legacy single-executor resolver runs.
   */
  executors?: EffectiveToolsExecutorSummary[];
  configured_state: EffectiveToolsState;
  live_state: EffectiveToolsState;
  warnings: string[];
}

export interface EffectiveToolsPreviewRequest {
  tools?: Record<string, unknown>;
  permissions?: Record<string, unknown>;
  execution?: Record<string, unknown>;
  skills?: Record<string, unknown>;
  agent_id?: string | null;
}

export interface MCPServer {
  name: string;
  type: string;
  details: Record<string, unknown>;
}

export interface MCPServerTestItem {
  name: string;
  ok: boolean;
  tools: string[];
  error_type: string | null;
  error_detail: string | null;
  duration_ms: number | null;
}

export interface MCPServerTestResponse {
  ok: boolean;
  items: MCPServerTestItem[];
}

export interface MCPAuthConfig {
  type: 'none' | 'static_headers' | 'oauth2' | 'credential_bearer';
  credential_ref?: string | null;
  credential_agent_id?: string | null;
  issuer?: string | null;
  authorization_server?: string | null;
  resource?: string | null;
  send_resource_indicator?: boolean;
  scopes?: string[];
  client_id?: string | null;
  client_secret_ref?: string | null;
  redirect_uri?: string | null;
  flow?: 'auto' | 'authorization_code' | 'device_code';
  callback_mode?: 'auto' | 'controller_public' | 'executor_loopback' | 'loopback_manual';
  oauth_executor_id?: string | null;
  dynamic_client_registration?: boolean;
  client_metadata_document_url?: string | null;
  authorization_params?: Record<string, string>;
  authorization_group?: string | null;
  member_origins?: string[];
}

export interface MCPValueIssueResponse {
  field: string;
  executor_id: string;
  executor_name: string;
  code: string;
  message: string;
  severity: 'error' | 'warning';
}

export interface MCPServerConfigResponse {
  server_id: string;
  name: string;
  transport: string;
  command: string | null;
  url: string | null;
  args: string[];
  env: Record<string, string>;
  headers: Record<string, string>;
  auth_config: MCPAuthConfig;
  timeout_seconds: number;
  description: string | null;
  shared: boolean;
  owner_email: string;
  status: string;
  /** controller: the controller lists and calls it for its owner, with no executor. */
  host: MCPServerHost;
  invalid_reason: string | null;
  value_issues: MCPValueIssueResponse[];
  created_at: string | null;
  updated_at: string | null;
}

export interface MCPServerCreateRequest {
  server_id?: string | null;
  name: string;
  transport: string;
  command?: string | null;
  url?: string | null;
  args?: string[];
  env?: Record<string, string>;
  headers?: Record<string, string>;
  auth_config?: MCPAuthConfig | null;
  timeout_seconds?: number;
  description?: string | null;
  shared?: boolean;
  host?: MCPServerHost;
}

export type MCPServerHost = 'executor' | 'controller';

export interface MCPServerUpdateRequest {
  name?: string;
  transport?: string;
  command?: string | null;
  url?: string | null;
  args?: string[];
  env?: Record<string, string>;
  headers?: Record<string, string>;
  auth_config?: MCPAuthConfig | null;
  timeout_seconds?: number;
  description?: string | null;
  status?: string;
  shared?: boolean;
  host?: MCPServerHost;
}

export interface ChannelCapabilities {
  chat_types: string[];
  supports_threads: boolean;
  supports_reactions: boolean;
  supports_edits: boolean;
  supports_media: boolean;
  supports_typing: boolean;
  supports_read_receipts: boolean;
  supports_markdown: boolean;
  supports_buttons: boolean;
  max_message_length: number;
}

export interface ChannelCredentialField {
  name: string;
  label: string;
  description: string;
  required: boolean;
  secret: boolean;
}

export interface ChannelSettingField {
  name: string;
  label: string;
  description: string;
  field_type: string;
  default: unknown;
  options?: string[] | null;
}

export interface ChannelMeta {
  channel_type: string;
  label: string;
  description: string;
  icon: string | null;
  docs_url: string | null;
  capabilities: ChannelCapabilities;
  credential_fields: ChannelCredentialField[];
  setting_fields: ChannelSettingField[];
  connection_mode: string;
}

export interface ChannelAccountStatus {
  account_id: string;
  channel_type: string;
  status: string;
  enabled: boolean;
  connected_at: string | null;
  last_message_at: string | null;
  last_error: string | null;
  reconnect_attempts: number;
  active_chats?: number;
}

export interface ChannelAccount {
  account_id: string;
  channel_type: string;
  display_name: string;
  enabled: boolean;
  agent_id: string;
  default_agent_profile_id?: string | null;
  config: Record<string, unknown>;
  credential_refs: Record<string, string>;
  default_conversation_id?: string | null;
  allow_new_conversations?: boolean;
  preferred_for_task_delivery?: boolean;
  adapter_location?: string;
  executor_id?: string | null;
  allowed_senders: string[];
  dm_policy: string;
  group_policy: string;
  created_at: string | null;
  updated_at: string | null;
  status?: ChannelAccountStatus | { status: string };
}

export interface ChannelContact {
  contact_id: string;
  channel_type: string;
  sender_id: string;
  user_email: string;
  display_name: string | null;
  verified: boolean;
  created_at: string | null;
}

export interface PairingRequest {
  request_id: string;
  owner_email: string;
  account_id: string;
  account_display_name: string | null;
  agent_id: string | null;
  agent_name: string | null;
  channel_type: string;
  sender_id: string;
  sender_name: string | null;
  chat_id: string;
  chat_name: string | null;
  code: string;
  status: string;
  attempts: number;
  expires_at: string;
  created_at: string;
  completed_at: string | null;
}

export interface IntarisMCPServer {
  name: string;
  transport: string | null;
  enabled: boolean;
  tools_count: number;
  agent_pattern: string;
}

export interface ExecutorStatus {
  executor_type: string;
  status: string;
  active_executors: number;
  capabilities: Record<string, unknown>;
  native_tools: string[];
  /** Optional for compatibility with controllers predating package availability reporting. */
  available_executor_types?: string[];
}

export interface ResourceSnapshotFreshness {
  age_seconds: number;
  stale_after_seconds: number;
  stale: boolean;
}

export interface CPUResourceSnapshot {
  model: string | null;
  physical_cores: number | null;
  logical_cores: number | null;
  utilization_percent: number | null;
}

export interface MemoryResourceSnapshot {
  total_bytes: number | null;
  available_bytes: number | null;
  used_bytes: number | null;
  unified: boolean | null;
}

export interface AcceleratorResourceSnapshot {
  backend: 'metal' | 'nvidia';
  name: string | null;
  total_memory_bytes: number | null;
  used_memory_bytes: number | null;
  utilization_percent: number | null;
}

export interface DiskResourceSnapshot {
  total_bytes: number | null;
  free_bytes: number | null;
}

export interface OllamaResourceSnapshot {
  status: 'reachable' | 'unreachable' | 'unknown';
  version: string | null;
  installed_model_count: number | null;
  running_model_count: number | null;
  running_models: string[] | null;
}

export interface ReceiptJournalSnapshot {
  state: 'ok' | 'unavailable';
  set_aside_at: string | null;
  set_aside_reason: string | null;
}

export interface ExecutorRuntimeResourceSnapshot {
  uptime_seconds: number | null;
  active_calls: number | null;
  configured: boolean | null;
  state: string | null;
  receipt_journal?: ReceiptJournalSnapshot | null;
}

export interface ExecutorResourceSnapshot {
  schema_version: number;
  observed_at: string;
  freshness: ResourceSnapshotFreshness | null;
  os: string | null;
  arch: string | null;
  cpu: CPUResourceSnapshot | null;
  memory: MemoryResourceSnapshot | null;
  accelerators: AcceleratorResourceSnapshot[] | null;
  ollama_model_store: DiskResourceSnapshot | null;
  /** Absent from controllers older than this field. */
  shared_memory?: DiskResourceSnapshot | null;
  ollama: OllamaResourceSnapshot | null;
  runtime: ExecutorRuntimeResourceSnapshot | null;
}

export type RuntimeCapabilityState = 'ready' | 'installable' | 'unavailable' | 'unknown';

export interface RuntimeCapabilityStatus {
  state: RuntimeCapabilityState;
  reason_code: string;
  message: string;
  version?: string | null;
}

export interface BrowserCapabilityReport {
  runtimes: Record<string, RuntimeCapabilityStatus>;
  engines: Record<string, RuntimeCapabilityStatus>;
  channels: Record<string, RuntimeCapabilityStatus>;
}

export interface RuntimeCapabilityReport {
  schema_version: 1;
  observed_at: string;
  executor_version: string;
  image_variant?: 'minimal' | 'general' | 'development' | null;
  desired_tools: string[];
  observed_tools: string[];
  supported_tools: string[];
  supported_components: string[];
  components: Record<string, RuntimeCapabilityStatus>;
  browser: BrowserCapabilityReport;
  officecli: RuntimeCapabilityStatus;
  mcp_launch: RuntimeCapabilityStatus;
  git: RuntimeCapabilityStatus;
  node: RuntimeCapabilityStatus;
  uv: RuntimeCapabilityStatus;
  lsp: RuntimeCapabilityStatus;
}

export type HarnessKind = 'claude_code' | 'codex_cli';

export interface HarnessHostReport {
  harness: HarnessKind;
  supported: boolean;
  state: 'ready' | 'installing' | 'configuring' | 'not_installed' | 'install_failed' | 'unusable';
  version: string | null;
  code: string | null;
  message: string;
  can_retry: boolean;
  /** Set for a private executor: why a shared provider cannot use it. */
  shared_provider_message: string | null;
}

export interface ExecutorConfig {
  executor_id: string;
  name: string;
  executor_type: string;
  available: boolean;
  unavailable_reason: string | null;
  labels: Record<string, string>;
  enabled_tools: string[];
  enabled_tool_groups: string[];
  config: ExecutorRuntimeConfig;
  local_inference_enabled: boolean;
  ollama_management_enabled: boolean;
  ollama_port: number;
  ollama_endpoint: string;
  local_inference_config_status: 'applying' | 'confirmed' | 'unconfirmed';
  /** Read-only: the executor's host runs it with COGNIS_EXECUTOR_MODE=inference. */
  inference_only: boolean;
  status: string;
  runtime_state: string;
  desired_config_version: number;
  applied_config_version: number;
  runtime_metadata: ExecutorRuntimeMetadata;
  resource_snapshot: ExecutorResourceSnapshot | null;
  harnesses?: HarnessHostReport[];
  last_observed_at: string | null;
  observed_tools?: Array<Record<string, unknown>>;
  observed_capabilities?: RuntimeCapabilityReport | null;
  is_default: boolean;
  shared: boolean;
  owner_email: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface ExecutorCreateRequest {
  executor_id?: string | null;
  name: string;
  executor_type?: string;
  labels?: Record<string, string>;
  enabled_tools?: string[];
  enabled_tool_groups?: string[];
  config?: ExecutorRuntimeConfig;
  is_default?: boolean;
  shared?: boolean;
}

export interface ExecutorUpdateRequest {
  expected_config_version?: number;
  expected_updated_at?: string;
  name?: string;
  labels?: Record<string, string>;
  enabled_tools?: string[];
  enabled_tool_groups?: string[];
  config?: ExecutorRuntimeConfig;
  status?: string;
  is_default?: boolean;
  shared?: boolean;
}

export type LocalModelCatalogSource = 'installed' | 'ollama' | 'huggingface';
export type LocalModelCapability = 'chat' | 'tools' | 'vision' | 'embeddings' | 'reasoning';

export interface LocalModelQuantization {
  name: string;
  requested_ref: string;
  file_name: string | null;
  size_bytes: number | null;
  bits_per_weight: number | null;
}

export interface LocalModelCatalogItem {
  catalog_id: string;
  source: LocalModelCatalogSource;
  requested_ref: string;
  title: string;
  publisher: string | null;
  repository_url: string | null;
  model_card_url: string | null;
  revision_sha: string | null;
  license: string | null;
  description: string | null;
  downloads: number | null;
  likes: number | null;
  last_modified: string | null;
  pipeline_tag: string | null;
  tags: string[];
  base_models: string[];
  capabilities: LocalModelCapability[];
  parameter_count: number | null;
  quantizations: LocalModelQuantization[];
  file_size_bytes: number | null;
  advertised_max_context: number | null;
  architecture: Record<string, number>;
  architecture_name: string | null;
  metadata_status: 'basic' | 'complete' | 'error';
  metadata_confidence: 'low' | 'medium' | 'high';
  metadata_diagnostics: string[];
  reference_integrity: 'pinned' | 'floating' | 'unknown';
  warnings: string[];
}

export interface LocalModelCatalogSourceStatus {
  source: LocalModelCatalogSource;
  available: boolean;
  detail: string | null;
  retry_after_seconds: number | null;
}

export interface LocalModelCatalogResponse {
  items: LocalModelCatalogItem[];
  next_cursor: string | null;
  sources: LocalModelCatalogSourceStatus[];
  cached: boolean;
  pagination_note: string | null;
}

export interface LocalModelSelector {
  executor_ids?: string[];
  match_labels?: Record<string, string>;
}

export interface LocalModelDeployment {
  deployment_id: string;
  owner_email: string;
  shared: boolean;
  runtime_type: 'ollama';
  requested_ref: string;
  canonical_name: string;
  runtime_name: string;
  source: 'ollama' | 'huggingface';
  digest: string | null;
  revision: string | null;
  selector: LocalModelSelector;
  desired_state: 'present' | 'absent';
  update_policy: 'if_changed' | 'always' | 'manual';
  prune_policy: 'retain' | 'delete';
  max_parallel: number;
  generation: number;
  provider_id: string | null;
  lifecycle_state: 'managed' | 'needs_provider';
  capacity_override_acknowledged: boolean;
  capacity_assessment_generation: number | null;
  reconcile_requested_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface LocalModelDeploymentCreate {
  requested_ref: string;
  selector: LocalModelSelector;
  provider_id: string;
  desired_state?: 'present' | 'absent';
  update_policy?: 'if_changed' | 'always' | 'manual';
  prune_policy?: 'retain' | 'delete';
  max_parallel?: number;
  capacity_override_acknowledged?: boolean;
  capacity_assessment_generation?: number | null;
  shared?: boolean;
}

export interface LocalModelManagedDeploymentCreate {
  requested_ref: string;
  selector: LocalModelSelector;
  desired_state?: 'present' | 'absent';
  update_policy?: 'if_changed' | 'always' | 'manual';
  prune_policy?: 'retain' | 'delete';
  max_parallel?: number;
  capacity_override_acknowledged?: boolean;
  capacity_assessment_generation?: number | null;
  shared?: boolean;
  force_create_provider?: boolean;
}

export interface LocalModelManagedDeploymentCreateResponse {
  deployment: LocalModelDeployment;
  provider_id: string;
  provider_created: boolean;
  provider_reason_code: string;
}

export interface LocalModelDeploymentUpdate {
  requested_ref?: string;
  digest?: string | null;
  provider_id?: string;
  selector?: LocalModelSelector;
  desired_state?: 'present' | 'absent';
  update_policy?: 'if_changed' | 'always' | 'manual';
  prune_policy?: 'retain' | 'delete';
  max_parallel?: number;
  capacity_override_acknowledged?: boolean;
  capacity_assessment_generation?: number | null;
}

export interface LocalModelProviderCandidate {
  provider_id: string;
  display_name: string;
  owner_email: string;
  executor_ids: string[];
  contains_model: boolean;
  managed_local: boolean;
  healthy_host_count: number;
  reason_codes: string[];
}

export interface LocalModelProviderRecommendation {
  requested_ref: string;
  runtime_name: string;
  recommended_provider_id: string | null;
  candidates: LocalModelProviderCandidate[];
}

export interface LocalModelProviderFindOrCreateResponse {
  provider_id: string;
  created: boolean;
  reason_code: string;
}

export interface LocalModelTargetStatus {
  target_id: string;
  deployment_id: string;
  executor_id: string;
  generation: number;
  observed_generation: number;
  state: 'pending' | 'reconciling' | 'ready' | 'absent' | 'blocked' | 'error';
  observed_digest: string | null;
  observed_size_bytes: number | null;
  current_operation_id: string | null;
  last_error: string | null;
  reconcile_requested_at: string | null;
  reconcile_started_at: string | null;
  reconciled_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface LocalModelOperation {
  operation_id: string;
  deployment_id: string;
  executor_id: string;
  generation: number;
  action: 'pull' | 'delete';
  state: 'queued' | 'running' | 'cancel_requested' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';
  progress_seq: number;
  progress_bytes: number;
  phase: string | null;
  sanitized_error: string | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  cancel_requested_at: string | null;
  finished_at: string | null;
}

export interface LocalModelFitMetadata {
  requested_ref: string;
  weights_bytes?: number | null;
  file_size_bytes?: number | null;
  parameter_count?: number | null;
  quantization?: string | null;
  bits_per_weight?: number | null;
  layer_count?: number | null;
  kv_head_count?: number | null;
  head_dimension?: number | null;
  advertised_max_context?: number | null;
}

export interface LocalModelFitPlanRequest {
  model: LocalModelFitMetadata;
  selector: LocalModelSelector;
  provider_id?: string;
  context_tokens: number;
}

export type LocalModelFitStatus = 'FIT' | 'FIT_WITH_OFFLOAD' | 'NO_FIT' | 'UNKNOWN';

export interface LocalModelFitAssessment {
  status: LocalModelFitStatus;
  confidence: 'high' | 'medium' | 'low';
  available_bytes: number | null;
  accelerator_available_bytes: number | null;
  host_available_bytes: number | null;
  reason_codes: string[];
}

export interface LocalModelFitBreakdown {
  weights_bytes: number | null;
  kv_cache_min_bytes: number | null;
  kv_cache_max_bytes: number | null;
  runtime_buffer_bytes: number | null;
  reserved_headroom_bytes: number | null;
  required_min_bytes: number | null;
  required_max_bytes: number | null;
}

export interface LocalModelExecutorFit {
  executor_id: string;
  executor_name: string;
  context_tokens: number;
  static: LocalModelFitAssessment;
  admission: LocalModelFitAssessment;
  breakdown: LocalModelFitBreakdown;
  unified_memory: boolean | null;
  snapshot_age_seconds: number | null;
  advertised_max_exceeded: boolean;
  assumptions: string[];
}

export interface LocalModelContextOption {
  context_tokens: number;
  zone: 'green' | 'yellow' | 'red' | 'unknown';
  limiting_executor_ids: string[];
}

export interface LocalModelFitPlan {
  assessment_generation: number;
  advisory_only: true;
  requested_context_tokens: number;
  advertised_max_context: number | null;
  advertised_max_exceeded: boolean;
  recommended_context_tokens: number | null;
  context_options: LocalModelContextOption[];
  executors: LocalModelExecutorFit[];
}

export interface ExecutorSignalConfig {
  direct_enabled?: boolean;
  command?: string;
}

export interface ExecutorBrowserConfig {
  enabled?: boolean;
  auto_install?: boolean;
  headed_allowed?: boolean;
  engine?: string;
  runtime?: 'playwright' | 'patchright';
  channel?: string;
  max_sessions?: number;
  idle_timeout_seconds?: number;
  persistent_profiles_enabled?: boolean;
  profile_mode_default?: 'ephemeral' | 'persistent_local';
  profile_base_dir?: string;
  realistic_launch?: boolean;
  xvfb_auto?: boolean;
  locale?: string;
  timezone_id?: string;
  viewport_width?: number;
  viewport_height?: number;
  stealth_enabled?: boolean;
  stealth_evasions?: string[] | string;
  realistic_user_agent?: boolean;
  default_timezone_id?: string;
  default_accept_language?: string;
  auto_consent?: 'accept' | 'reject' | 'off';
  auto_consent_disabled_domains?: string[] | string;
  auto_consent_delay_ms?: number;
  humanize_input?: boolean;
  humanize_intensity?: 'off' | 'low' | 'medium' | 'high';
  fingerprint_hardening?: boolean;
  site_pacing?: {
    defaults?: Record<string, unknown>;
    sites?: Record<string, Record<string, unknown> | null> | string[];
  };
  extra_args?: string[];
}

export interface ExecutorOfficeCliConfig {
  enabled?: boolean;
  auto_install?: boolean;
  version?: string;
  binary_path?: string;
  cache_dir?: string;
}

export interface ExecutorHarnessRuntimeConfig {
  auto_install?: boolean;
  claude_code_path?: string | null;
  codex_path?: string | null;
  max_sessions?: number;
  idle_seconds?: number;
}

export interface ExecutorRuntimeConfig {
  mcp_server_ids?: string[];
  local_inference_enabled?: boolean;
  ollama_runtime?: {
    port?: number;
    endpoint?: string;
    management_enabled?: boolean;
    max_concurrent_pulls?: number;
    disk_headroom_bytes?: number;
    request_timeout_seconds?: number;
    model_store_path?: string | null;
  };
  harness_runtime?: ExecutorHarnessRuntimeConfig;
  lsp_enabled?: boolean;
  lsp_auto_install?: boolean;
  lsp_diagnostics_timeout_ms?: number;
  lsp_idle_timeout_seconds?: number;
  lsp_max_concurrent_servers?: number;
  lsp_python_type_diagnostics?: boolean;
  signal?: ExecutorSignalConfig;
  browser?: ExecutorBrowserConfig;
  officecli?: ExecutorOfficeCliConfig;
  [key: string]: unknown;
}

export interface ExecutorMCPServerRuntimeStatus {
  server_id?: string | null;
  name: string;
  status: string;
  phase: string;
  error_class?: string | null;
  timed_out?: boolean;
  message?: string;
  stderr_summary?: string;
  tool_count?: number;
}

export interface ExecutorRuntimeIssue {
  source?: string;
  kind?: string;
  title?: string;
  severity?: string;
  message?: unknown;
  details?: unknown;
  [key: string]: unknown;
}

export interface ExecutorRuntimeMetadata {
  schema_version?: number;
  configure_capabilities?: string[];
  legacy_metadata?: boolean;
  single_controller_process?: boolean;
  warnings?: string[];
  degraded_issues?: ExecutorRuntimeIssue[];
  mcp_servers?: ExecutorMCPServerRuntimeStatus[];
  environment?: Record<string, string>;
  platform?: Record<string, unknown>;
  local_inference_enabled?: boolean;
  capabilities?: { harness_without_local_inference?: boolean };
  ollama_runtime?: {
    runtime_type: 'ollama';
    port: number;
    endpoint: string;
    management_enabled: boolean;
    max_concurrent_pulls: number;
    disk_headroom_bytes: number;
  };
  [key: string]: unknown;
}

export interface ExecutorTokenResponse {
  executor_id: string;
  token: string;
  expires_in: number | null;
}

export interface SkillVersion {
  version_id: string;
  skill_id: string;
  version_number: number;
  content_hash: string;
  schema_version: number;
  instructions: string;
  tools: Record<string, unknown>[] | null;
  linked_tool_ids: string[] | null;
  prompt_templates: Record<string, unknown> | null;
  secret_placeholders: string[] | null;
  steps: Record<string, unknown>[] | null;
  decomposition_source_hash: string | null;
  decomposition_stale: boolean;
  source_url: string | null;
  resolved_url: string | null;
  commit_sha: string | null;
  import_checksum: string | null;
  imported_at: string | null;
  import_format: string | null;
  asset_manifest: SkillAsset[] | null;
  created_at: string | null;
}

export interface SkillAsset {
  filename: string;
  asset_id: string;
  artifact_namespace: string;
  artifact_object_id: string;
  content_hash: string;
  size_bytes: number;
  content_type: string;
  url: string | null;
}

export interface SkillAssetInput {
  filename: string;
  existing_asset_id?: string;
  source_artifact_id?: string;
  content?: string;
  content_b64?: string;
  content_type?: string;
}

export interface Skill {
  skill_id: string;
  name: string;
  description: string | null;
  instructions: string;
  tools: Record<string, unknown>[] | null;
  linked_tool_ids: string[] | null;
  prompt_templates: Record<string, unknown> | null;
  steps: Record<string, unknown>[] | null;
  tags: string[] | null;
  attach_to_all_agents: boolean;
  auto_load?: boolean; // Deprecated alias for attach_to_all_agents
  is_system: boolean;
  source: string;
  current_version_id: string | null;
  current_version: SkillVersion | null;
  owner_email: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface SkillCreate {
  name: string;
  description?: string;
  instructions: string;
  tools?: Record<string, unknown>[];
  linked_tool_ids?: string[];
  prompt_templates?: Record<string, unknown>;
  steps?: Record<string, unknown>[];
  decomposition_source_hash?: string;
  tags?: string[];
  attach_to_all_agents?: boolean;
  auto_load?: boolean; // Deprecated alias for attach_to_all_agents
  secret_placeholders?: string[];
  assets?: SkillAssetInput[];
}

export interface SkillUpdate {
  name?: string;
  description?: string;
  instructions?: string;
  tools?: Record<string, unknown>[];
  linked_tool_ids?: string[];
  prompt_templates?: Record<string, unknown>;
  steps?: Record<string, unknown>[];
  decomposition_source_hash?: string;
  tags?: string[];
  attach_to_all_agents?: boolean;
  auto_load?: boolean; // Deprecated alias for attach_to_all_agents
  secret_placeholders?: string[];
  assets?: SkillAssetInput[];
}

export interface SkillImportRequest {
  url?: string;
  content?: string;
  content_b64?: string;
  filename?: string;
  format?: string;
  name?: string;
  tags?: string[];
  linked_tool_ids?: string[];
  attach_to_all_agents?: boolean;
  auto_load?: boolean;
}

export interface SkillExportResponse {
  format: string;
  content: string | null;
  content_b64: string | null;
  content_type: string | null;
  filename: string;
  warnings: string[];
}

export interface SkillDecompositionPreview {
  skill_id: string;
  source_hash: string;
  rationale: string;
  steps: Record<string, unknown>[];
}

export interface TaskDelivery {
  mode: string;
  target: string | null;
}

export type IntarisEvaluation = 'legacy' | 'strict' | 'balanced' | 'bounded_autonomy' | 'rules';

export type GuardrailsPreset = 'cautious' | 'balanced' | 'autonomous';

export interface SessionPolicy {
  intaris_evaluation?: IntarisEvaluation | null;
  allow_policies: Array<string | Record<string, unknown>>;
  deny_policies: Array<string | Record<string, unknown>>;
}

export interface CompletionDeliveryPolicy {
  on_finish_instructions?: string | null;
  completion_mode_family: CompletionModeFamily;
  allow_silent_completion: boolean;
}

export type InteractionModeOverride = 'none' | 'explicit_gates' | 'step_requests';

export interface WorkflowState {
  action_context?: { triggered_by: string; surface: string; deliverable_id: string; action: string } | null;
  current_step_index: number;
  step_outputs: Record<string, Record<string, unknown>>;
  loop_iterations: Record<string, number>;
  status: string;
  skipped_steps?: string[];
  last_evaluation_feedback?: string | null;
  pending_pause_type?: string | null;
  pending_pause_payload?: Record<string, unknown> | null;
  current_step_status?: string | null;
  resume_failed_step?: boolean;
}

export interface Dependency {
  task_id: string;
  depends_on: string;
  required: boolean;
}

export interface PendingPause {
  pause_id: string;
  pause_type: string;
  task_id: string | null;
  step_name: string | null;
  step_run_id: string | null;
  session_id: string | null;
  question: string | null;
  questions: QuestionSetQuestion[] | null;
  options: Array<Record<string, unknown>> | null;
  context: Record<string, unknown> | null;
  /** A gate's draft text, which an option with `edit: true` may replace. */
  draft?: GateDraft | null;
  /** A gate's technical evidence; shown only behind a disclosure. */
  detail?: string | null;
}

/** Text a gate asks its owner to approve; `editable` allows posting an edited version. */
export interface GateDraft { text: string; format: 'markdown' | 'plain'; editable: boolean; sha256: string }

/** Response fields naming the draft shown, with the edited text when it changed. */
export interface GateDraftResponse { draft_sha256: string; draft_text?: string }

export interface QuestionSetOption {
  id: string;
  label: string;
  description: string | null;
}

export interface QuestionSetQuestion {
  id: string;
  question: string;
  header: string | null;
  options: QuestionSetOption[];
  multiple: boolean;
  allow_custom: boolean;
  required: boolean;
}

export interface QuestionSetAnswer {
  question_id: string;
  selected_option_ids: string[];
  custom_answer: string | null;
}

export interface QuestionSetReply {
  answers: QuestionSetAnswer[];
  mode: 'structured' | 'plain_text';
}

export interface TaskDeliverableFreshness {
  state: 'current' | 'stale' | 'historical' | 'unknown';
  replacement_status: string | null;
  label: string;
}

export interface TaskOutputPresentation {
  deliverable_id: string | null;
  step_run_id: string | null;
  freshness: TaskDeliverableFreshness | null;
  format: string;
  title: string | null;
}

/** A deliverable's identity icon: an icon-set name or a same-origin authorized image URL. */
export interface DeliverableIcon {
  kind: 'name' | 'image';
  name?: string | null;
  url?: string | null;
  alt?: string | null;
  /** Resolved document accent: a hue token or `#rrggbb`. */
  accent?: string | null;
}

export interface Deliverable {
  task_freshness?: TaskDeliverableFreshness | null;
  deliverable_id: string;
  author_email?: string | null;
  author_agent_id?: string | null;
  step_run_id: string | null;
  conversation_id?: string | null;
  session_id?: string | null;
  turn_id?: string | null;
  version: number;
  attempt_number: number;
  lineage_id?: string | null;
  revision?: number;
  supersedes_deliverable_id?: string | null;
  latest_deliverable_id?: string | null;
  latest_revision?: number | null;
  revision_count?: number | null;
  is_latest?: boolean | null;
  content: string;
  format: 'markdown' | 'plain' | 'html' | 'rich' | string;
  title: string | null;
  target: 'channel' | 'none' | string | null;
  outputs: Record<string, unknown>;
  rich_payload?: Record<string, unknown> | null;
  validation_warnings?: string[];
  render_metadata?: Record<string, unknown>;
  export_metadata?: Record<string, unknown>;
  icon?: DeliverableIcon | null;
  status: string;
  evaluator_feedback: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface DeliverableRevisionSummary {
  deliverable_id: string;
  author_email?: string | null;
  author_disabled?: boolean;
  author_agent_id?: string | null;
  revision: number;
  title: string | null;
  format: string;
  status: string;
  step_run_id: string | null;
  task_id: string | null;
  conversation_id: string | null;
  created_at: string | null;
  is_latest: boolean;
  icon?: DeliverableIcon | null;
}

export interface DeliverableRevisions {
  lineage_id: string;
  latest_deliverable_id: string;
  revisions: DeliverableRevisionSummary[];
}

export interface ArtifactRevisionSummary {
  artifact_id: string;
  author_email?: string | null;
  author_disabled?: boolean;
  author_agent_id?: string | null;
  revision: number;
  filename: string;
  mime_type: string;
  size_bytes: number;
  owner_email: string | null;
  project_id: string | null;
  created_at: string | null;
  is_latest: boolean;
}

export interface ArtifactRevisions {
  lineage_id: string;
  latest_artifact_id: string;
  latest_revision: number;
  revisions: ArtifactRevisionSummary[];
}

export interface DeliverableShareLink {
  url: string;
  expires_at: string;
}

export interface DeliverableShareOptions {
  ttl_seconds?: number;
  expires_at?: string;
}

export interface StepRun {
  deliverable_freshness?: Record<string, TaskDeliverableFreshness>;
  step_run_id: string;
  task_id: string;
  step_name: string;
  step_type: string;
  status: string;
  attempt: number;
  attempt_number: number;
  superseded_by_step_run_id: string | null;
  agent_id: string;
  workspace_root: string | null;
  working_directory: string | null;
  conversation_id: string | null;
  session_id: string | null;
  intaris_session_id: string | null;
  deliverable_id: string | null;
  require_deliverable: boolean | null;
  output: Record<string, unknown> | null;
  evaluation: Record<string, unknown> | null;
  runtime_info: Record<string, unknown> | null;
  deliverables: Deliverable[];
  todos: TaskProgressTodo[];
  started_at: string | null;
  completed_at: string | null;
  updated_at: string | null;
  duration_seconds?: number | null;
  accumulated_duration_seconds?: number | null;
  latest_attempt_duration_seconds?: number | null;
  is_projection?: boolean;
}

export interface WorkflowRun {
  task_id: string;
  workflow_id: string | null;
  project_id: string | null;
  attempt_number: number;
  workflow_state: WorkflowState | null;
  current_step_name: string | null;
  pending_pause: PendingPause | null;
}

export interface Task {
  task_id: string;
  title: string;
  description: string;
  expected_output: string | null;
  status: string;
  priority: number;
  created_by: string;
  agent_id: string;
  agent_profile_id?: string | null;
  created_by_agent_id: string | null;
  source_type: string;
  source_ref: string | null;
  origin?: WorkOrigin | null;
  external?: WorkExternal | null;
  delivery: TaskDelivery;
  on_finish_instructions?: string | null;
  completion_mode_family: CompletionModeFamily;
  allow_silent_completion: boolean;
  interaction_mode_override: InteractionModeOverride | null;
  step_profile_id?: string | null;
  escalation_timeout_seconds: number | null;
  session_policy: SessionPolicy | null;
  workflow_id: string | null;
  project_id: string | null;
  attempt_number: number;
  workspace_root: string | null;
  working_directory: string | null;
  workflow_state: WorkflowState | null;
  queue_name: string;
  scheduled_for: string | null;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  updated_at: string | null;
  result_summary: string | null;
  result_data: Record<string, unknown> | null;
  applied_completion_mode: 'default' | 'direct' | 'silent' | null;
  applied_completion_reason: string | null;
  progress?: TaskProgressProjection | null;
}

export interface TaskBoardItem {
  task_id: string;
  title: string;
  status: string;
  priority: number;
  agent_id: string;
  workflow_id: string | null;
  project_id: string | null;
  source_type: string;
  source_ref: string | null;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  updated_at: string | null;
  result_summary: string | null;
  attention_type?: string | null;
  attention_actions?: AttentionActionSummary[];
  progress_summary?: TaskBoardProgressSummary | null;
}

export interface TaskBoardProgressSummary {
  todo_total: number;
  todo_completed: number;
  todo_in_progress: number;
  current_step_name: string | null;
  current_step_status: string | null;
  changed_files: number;
  additions: number;
  deletions: number;
}

export interface TaskBoardDoneGroup {
  key: string;
  title: string;
  latest: TaskBoardItem;
  task_count: number;
  failed_count: number;
  cancelled_count: number;
}

export interface TaskBoardColumn {
  items: TaskBoardItem[];
  groups: TaskBoardDoneGroup[];
  cursor: string | null;
  has_more: boolean;
  total_count: number;
}

export interface TaskBoard {
  columns: Record<string, TaskBoardColumn>;
}

export interface TaskDetail extends Task {
  output_presentation?: TaskOutputPresentation | null;
  deliverable_freshness?: Record<string, TaskDeliverableFreshness>;
  dependencies: Dependency[];
  step_runs: StepRun[];
  final_deliverable?: Deliverable | null;
  workflow_run: WorkflowRun | null;
  pending_pause: PendingPause | null;
  workflow_projection: TaskWorkflowProjection | null;
}

export interface TaskProgressTodo {
  content: string;
  status: string;
  priority?: string;
}

export interface TaskProgressWorkItem {
  kind: 'managed_conversation' | 'delegated_session';
  work_id: string;
  step_name: string;
  step_run_id: string;
  title: string | null;
  agent_id: string;
  status: string;
  result_summary: string | null;
  error: string | null;
  todos: TaskProgressTodo[];
  conversation_id?: string | null;
  session_id?: string | null;
  started_at?: string | null;
  updated_at?: string | null;
}

export interface TaskProgressProjection {
  todos: TaskProgressTodo[];
  work_items: TaskProgressWorkItem[];
  active_count: number;
  completed_count: number;
  truncated: boolean;
}

export interface WorkflowStepProjection {
  name: string;
  type: string;
  status: string;
  attempt_count: number;
  max_attempts: number;
  started_at: string | null;
  completed_at: string | null;
  duration_seconds: number | null;
  action_required: boolean;
  pause_type: string | null;
  summary: string | null;
  error: string | null;
  has_output: boolean;
  has_logs: boolean;
  has_deliverable: boolean;
  skip_reason: string | null;
  step_run_id: string | null;
  output_url: string | null;
  logs_url: string | null;
  deliverables_url: string | null;
  metadata: Record<string, unknown>;
}

export interface WorkflowPhaseProjection {
  id: string;
  title: string;
  description: string;
  status: string;
  steps: WorkflowStepProjection[];
}

export interface TaskWorkflowProjection {
  workflow_id: string;
  workflow_version: number | null;
  workflow_digest: string | null;
  current_phase_id: string | null;
  current_step_name: string | null;
  phases: WorkflowPhaseProjection[];
}

export interface TaskComment {
  comment_id: string;
  task_id: string;
  author_email: string;
  author_disabled?: boolean;
  body: string;
  intent: string;
  noop: boolean;
  target_step: string | null;
  confidence: number | null;
  applied: boolean;
  attempt_number: number;
  metadata: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
}

export interface TaskRerunResponse {
  ok: boolean;
  source_task_id: string;
  task_id: string;
  status: string;
  created_new: boolean;
}

export interface TaskChatResponse {
  conversation_id: string;
  session_id: string;
}

export interface TaskControlChatResponse extends TaskChatResponse {
  task_id: string;
  agent_id: string;
  agent_profile_id: string | null;
  task_status: string;
  attempt_number: number;
}

export interface WorkflowStep {
  name: string;
  type: string;
  description?: string;
  prompt?: string;
  objective?: string | null;
  responsibilities?: string[];
  defer_to?: string[];
  agent_override?: string | null;
  agent_profile_id?: string | null;
  reasoning_effort?: string | null;
  input?: {
    type: string;
    source?: string | string[] | null;
    reuse_session_from?: string | null;
  } | string | string[] | null;
  allow_questions?: boolean;
  step_profile_id?: string | null;
  step_profile_mode?: 'soft' | 'hard' | string;
  step_profile?: {
    matrix?: Record<string, string[]>;
    tool_overrides?: {
      include?: string[];
      exclude?: string[];
    } | null;
    allow_tool_search?: boolean;
    all_tools?: boolean;
    deferred?: string[];
    agent_group_exposure?: string[];
  } | null;
  completion?: Record<string, unknown> | null;
  gate?: Record<string, unknown> | null;
  on_reject?: Record<string, unknown> | null;
  outcome_routes?: Array<Record<string, unknown>> | null;
  require_deliverable?: boolean;
  when?: string | null;
  on_skip?: Record<string, unknown> | null;
  on_error?: 'fail' | 'continue' | 'skip' | 'gate' | null;
  next?: string | null;
  tool_call?: {
    tool: string;
    args?: Record<string, unknown>;
    summary?: string | null;
    outputs?: Record<string, unknown>;
    fail_on_error?: boolean;
    timeout_seconds?: number | null;
    allow_side_effects?: boolean;
    redact_args?: string[];
  } | null;
  condition?: {
    if: string;
    then?: string | null;
    else?: string | null;
    output?: Record<string, unknown> | null;
    revision_source?: string | null;
    max_loop_iterations?: number | null;
    on_exhausted?: 'continue' | 'fail' | 'gate';
  } | null;
  complete?: {
    status?: 'completed' | 'failed';
    summary: string;
    content?: string | null;
    outputs?: Record<string, unknown>;
    notification?: Record<string, unknown> | null;
    delivery_mode_override?: string | null;
  } | null;
}

export interface WorkflowPhaseDefinition {
  id: string;
  title: string;
  description: string;
  step_names: string[];
}

export interface WorkflowPresentation {
  phases: WorkflowPhaseDefinition[];
}

export interface StepProfileDefinition {
  profile_id: string;
  name: string;
  description?: string;
  mode: 'soft' | 'hard' | string;
  has_override?: boolean;
  is_custom?: boolean;
  is_system?: boolean;
  revision?: number;
  config: {
    matrix?: Record<string, string[]>;
    tool_overrides?: {
      include?: string[];
      exclude?: string[];
    } | null;
    allow_tool_search?: boolean;
    all_tools?: boolean;
    deferred?: string[];
    agent_group_exposure?: string[];
  };
  /** Reference counts by kind (workflows, tasks, schedules, agents, ...); settings list only. */
  usage?: Record<string, number>;
}

export interface StepProfileReferences {
  profile_id: string;
  /** Every use, by kind. */
  counts: Record<string, number>;
  /** IDs of the uses the caller owns, by kind; other owners' uses are only counted. */
  references: Record<string, string[]>;
  /** Every use can move to a replacement (no workflow, unfinished task workflow or task step chat). */
  replaceable: boolean;
}

export interface Workflow {
  workflow_id: string;
  name: string;
  description: string;
  version: number;
  criteria: string;
  tags: string[];
  interaction: Record<string, unknown>;
  defaults: Record<string, unknown>;
  steps: WorkflowStep[];
  presentation?: WorkflowPresentation | null;
  work?: Record<string, string> | null;
  is_system: boolean;
  owner_email: string | null;
  lifecycle: 'persistent' | 'ephemeral' | string;
  archived_at: string | null;
  lineage: Record<string, unknown> | null;
  editable_fields: string[];
  has_overrides: boolean;
  disabled: boolean;
  disableable: boolean;
  override_warnings: string[];
  definition_digest?: string | null;
}

export interface Schedule {
  schedule_id: string;
  name: string;
  description: string | null;
  schedule_type: string;
  cron_expr: string | null;
  interval_seconds: number | null;
  one_shot_at: string | null;
  timezone: string;
  agent_id: string;
  agent_profile_id?: string | null;
  workflow_id: string | null;
  project_id: string | null;
  skill_id: string | null;
  task_template: Record<string, unknown>;
  enabled: boolean;
  max_concurrent_runs: number;
  delete_after_run: boolean;
  retry_failed_tasks: boolean;
  fail_paused_task_on_next_fire: boolean;
  on_finish_instructions?: string | null;
  completion_mode_family: CompletionModeFamily;
  allow_silent_completion: boolean;
  interaction_mode_override: InteractionModeOverride | null;
  step_profile_id?: string | null;
  session_policy: SessionPolicy | null;
  last_fired_at: string | null;
  next_fire_at: string | null;
  last_run_status: string | null;
  consecutive_errors: number;
  disabled_reason: string | null;
  /** Runs the workflow's leading deterministic steps before creating a task. */
  precheck: boolean;
  last_checked_at: string | null;
  last_check_outcome: 'idle' | 'dispatched' | 'failed' | 'bypassed' | 'skipped' | null;
  last_check_summary: string | null;
  consecutive_check_errors: number;
  /** Idle checks since the last fire that created a task. */
  idle_checks_since_run: number;
  /** Artifact or deliverable lineages whose new revision runs the precheck. */
  trigger_lineages: string[];
  /** A requested check that has not started yet. */
  recheck_requested_at: string | null;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
  human_schedule: string | null;
  is_expired: boolean;
  expiration_grace_until: string | null;
}

export interface ScheduleTriggerResponse extends Schedule {
  task_id: string | null;
}

export interface ScheduleRun {
  task_id: string;
  title: string;
  status: string;
  created_at: string | null;
  started_at: string | null;
  completed_at: string | null;
  result_summary: string | null;
}

export interface Setting {
  key: string;
  value: unknown;
  category: string;
  section: string;
  label: string;
  description: string;
  default_value: unknown;
  value_type: string;
  options: unknown[] | null;
  minimum: number | null;
  maximum: number | null;
  unit: string | null;
  is_overridden: boolean;
  apply_scope: string;
  updated_by: string | null;
  updated_at: string | null;
}

export interface SettingsCategory {
  category: string;
  items: Setting[];
}

export interface ModelEntry {
  /** Form-only provenance. Never serialized into provider configuration. */
  _configuredFields?: string[];
  _initialValues?: Record<string, unknown>;
  model_id: string;
  display_name?: string;
  context_window: number;
  max_input_tokens?: number | null;
  max_context_window?: number | null;
  max_output_tokens: number;
  supports_tools: boolean;
  supports_parallel_tools?: boolean;
  supports_structured_output?: boolean;
  supports_streaming: boolean;
  supports_vision: boolean;
  supports_audio_input: boolean;
  supports_speech_synthesis?: boolean;
  supports_transcription?: boolean;
  supports_pdf_input: boolean;
  supports_file_input: boolean;
  supports_embedding: boolean;
  supports_reasoning: boolean;
  supports_fast_mode: boolean;
  fast_mode_tier?: string | null;
  fast_mode_parameter?: 'speed' | 'service_tier' | null;
  reasoning_efforts: string[];
  supports_prompt_caching: boolean;
  primary_cache_ttl?: '5m' | '1h';
  auxiliary_cache_ttl?: '5m' | '1h';
  supported_cache_ttls?: ('5m' | '1h')[];
  supports_tool_search: boolean;
  supports_defer_loading: boolean;
  supports_openai_namespace_tools: boolean;
  supports_openai_allowed_tools: boolean;
  supports_openai_apply_patch: boolean;
  supports_responses_api: boolean;
  supports_extended_thinking: boolean;
  supports_image_generation: boolean;
  supports_video_generation?: boolean;
  supports_video_input?: boolean;
  video_capabilities?: Record<string, unknown>;
  supported_image_mime_types: string[];
  supported_audio_mime_types: string[];
  supported_openai_params: string[];
  max_tools?: number;
  input_cost_per_mtok?: number;
  output_cost_per_mtok?: number;
  cache_read_cost_per_mtok?: number | null;
  cache_write_cost_per_mtok?: number | null;
  model_mode?: string | null;
  pricing?: Record<string, unknown>;
  tier: string;
  untiered_tariff?: UsageUntieredTariffDeclaration | null;
  source?: string;
  confidence?: string;
  description?: string;
  visibility?: string;
  supported_in_api?: boolean;
  available_in_plans?: string[];
  provider_metadata?: Record<string, unknown>;
  runtime_metadata?: Record<string, unknown>;
}

export interface UsageOperationScope {
  version: 1;
  resource: 'openai.embeddings.create' | 'openai.images.generate';
  abi_revision: 1;
}

export type UsageServiceTierApplicability =
  | { version: 1; state: 'unknown' | 'applicable'; scope?: null }
  | { version: 1; state: 'not_applicable'; scope: UsageOperationScope };

export interface UsageUntieredTariffDeclaration {
  version: 1;
  scope: UsageOperationScope;
  billing_basis: 'aggregate_input_tokens' | 'aggregate_input_output_tokens';
}

export function defaultModelEntry(modelId: string): ModelEntry {
  return {
    model_id: modelId,
    context_window: 128000,
    max_input_tokens: undefined,
    max_context_window: undefined,
    max_output_tokens: 16384,
    supports_tools: true,
    supports_streaming: true,
    supports_vision: false,
    supports_audio_input: false,
    supports_pdf_input: false,
    supports_file_input: false,
    supports_embedding: false,
    supports_reasoning: false,
    supports_fast_mode: false,
    reasoning_efforts: [],
    supports_prompt_caching: false,
    supports_tool_search: false,
    supports_defer_loading: false,
    supports_openai_namespace_tools: false,
    supports_openai_allowed_tools: false,
    supports_openai_apply_patch: false,
    supports_responses_api: false,
    supports_extended_thinking: false,
    supports_image_generation: false,
    supported_image_mime_types: [],
    supported_audio_mime_types: [],
    supported_openai_params: [],
    provider_metadata: {},
    runtime_metadata: {},
    tier: 'standard'
  };
}

export interface LLMProvider {
  provider_id: string;
  display_name: string;
  location: string;
  backend: string;
  owner_email?: string | null;
  config: Record<string, unknown>;
  /** Config paths whose value is set but shown masked; sending the mask back keeps the value. */
  masked_config?: string[];
  is_default: boolean;
  status: string;
  created_at: string | null;
  updated_at: string | null;
  models: ModelEntry[];
  last_test: ProviderTestResult | null;
}

export interface LLMProviderOAuthStatus {
  provider_id: string;
  status: string;
  verification_url: string | null;
  authorization_url: string | null;
  redirect_uri: string | null;
  user_code: string | null;
  interval: number | null;
  expires_at: number | null;
  /** When the token of a Claude Code sign-in stops working (Unix seconds). */
  token_expires_at: number | null;
}

export interface CodexUsageWindow {
  used_percent: number;
  window_duration_mins: number | null;
  resets_at: string | null;
  reset_after_seconds: number | null;
  limit?: number | null;
  remaining?: number | null;
}

export interface CodexUsageCredits {
  has_credits: boolean | null;
  unlimited: boolean | null;
  balance: string | number | null;
}

export interface CodexUsageAdditionalLimit {
  limit_id: string | null;
  limit_name: string | null;
  primary: CodexUsageWindow | null;
  secondary: CodexUsageWindow | null;
  allowed: boolean | null;
  limit_reached: boolean | null;
}

export type ProviderUsageSource =
  | 'chatgpt_codex_usage'
  | 'anthropic_subscription_usage'
  | 'anthropic_rate_limit_headers'
  | 'claude_code_subscription_usage'
  | 'claude_code_rate_limit_events'
  | 'elevenlabs_subscription_usage'
  | 'unsupported'
  | string;

export interface ProviderMonitoringOptions {
  enabled: boolean;
  interval_minutes: number;
  warning_percent: number;
  critical_percent: number;
}

export interface ProviderMonitor {
  provider_id: string;
  display_name: string;
  monitoring: ProviderMonitoringOptions;
  health_status: string;
  health_detail: string;
  health_checked_at: string | null;
  checked_at: string | null;
  next_refresh_at: string | null;
  usage: ProviderUsage | null;
  error: string | null;
  alert_severity: 'warning' | 'critical' | null;
  stale: boolean;
}

export interface ProviderUsage {
  provider_id: string;
  ok: boolean;
  source: ProviderUsageSource;
  usage_url: string | null;
  fetched_at: string | null;
  observed_at?: string | null;
  plan_type: string | null;
  primary: CodexUsageWindow | null;
  secondary: CodexUsageWindow | null;
  credits: CodexUsageCredits | null;
  rate_limit_reached_type: string | null;
  allowed: boolean | null;
  limit_reached: boolean | null;
  additional_rate_limits: CodexUsageAdditionalLimit[];
  rate_limit_headers?: Record<string, string> | null;
  unavailable_reason?: string | null;
}

export type CodexUsage = ProviderUsage;

export interface ModelRoutingEntry {
  model: string | null;
  reasoning_effort: string | null;
  /** Read-only: `auto` when Cognis chooses the model. Changing a value pins it. */
  mode?: 'auto' | 'pinned' | null;
}

export type ModelGrade = 'fast' | 'standard' | 'smart' | 'frontier';

export interface ModelTarget {
  provider_id: string;
  model: string;
}

export interface ModelGradeView {
  grade: ModelGrade;
  route_id: string | null;
  mode: 'auto' | 'pinned' | null;
  /** Provider-neutral family and version, e.g. `anthropic/claude-opus@5.6`. */
  identity: string | null;
  version_policy: 'latest' | 'pinned' | null;
  plan: string | null;
  targets: ModelTarget[];
  /** `user`: the person's own grade, which their agents use instead of the instance's. */
  owner_scope: 'global' | 'user';
}

export interface ModelPlanGrade {
  grade: ModelGrade;
  identity: string | null;
  targets: ModelTarget[];
}

export interface ModelPlanView {
  plan_id: string;
  label: string;
  description: string;
  presets: string[];
  available: boolean;
  grades: ModelPlanGrade[];
}

/**
 * Plans for the instance's grades (`plans`, `current`, from the shared providers) and for
 * the caller's own (`personal_*`, from their own providers). `system_grades` names the
 * grades the instance has; empty when a person can only add their own subscription.
 */
export interface ModelPlansResponse {
  plans: ModelPlanView[];
  recommended: string | null;
  current: ModelGradeView[];
  provider_presets: string[];
  system_grades: ModelGrade[];
  personal_plans: ModelPlanView[];
  personal_recommended: string | null;
  personal_provider_presets: string[];
  personal_current: ModelGradeView[];
}

export interface ModelPlanApplyRequest {
  plan_id: string;
  /** `user` fills only the caller's own grades; `global` (default, administrators) the instance's. */
  scope?: 'global' | 'user';
  dry_run?: boolean;
}

export interface ModelChange {
  kind:
    | 'grade_set'
    | 'grade_switched'
    | 'role_set'
    | 'role_cleared'
    | 'retired_migrated'
    | 'capability_added'
    | 'offer';
  subject: string;
  before: string | null;
  after: string | null;
}

export interface ModelReconcileResponse {
  plan: string | null;
  dry_run: boolean;
  companions_required: boolean;
  changes: ModelChange[];
  grades: ModelGradeView[];
  capabilities: Record<string, boolean>;
}

export interface ModelCapabilitiesResponse {
  capabilities: Record<
    | 'chat'
    | 'image_generation'
    | 'text_to_speech'
    | 'speech_to_text'
    | 'video_generation'
    | 'embedding'
    | 'attachment_analysis',
    boolean
  >;
  roles: Record<string, boolean>;
  companions_required: boolean;
}

export interface ModelOfferView {
  offer_id: string;
  kind: 'update' | 'retired';
  status: 'open' | 'accepted' | 'dismissed' | 'superseded' | 'applied_auto' | 'unresolved';
  subject_type: 'named_route' | 'role' | 'agent' | 'agent_profile' | 'system_agent_override';
  subject_ref: string;
  subject_label: string;
  from_model: string;
  to_model: string | null;
  owner_scope: 'global' | 'user';
  created_at: string | null;
}

export interface ModelOfferAcceptResponse {
  offer: ModelOfferView;
  changes: Record<string, unknown>;
  preview: boolean;
}

export interface ModelDiscoveryResult {
  provider_id: string;
  ok: boolean;
  added: string[];
  retired: string[];
  error: string | null;
}

export interface ModelRouting {
  companion_lite?: ModelRoutingEntry;
  companion_smart?: ModelRoutingEntry;
  companion_embedding?: ModelRoutingEntry;
  intaris_evaluation?: ModelRoutingEntry;
  intaris_judge?: ModelRoutingEntry;
  intaris_analysis?: ModelRoutingEntry;
  intaris_analysis_deep?: ModelRoutingEntry;
  intaris_embedding?: ModelRoutingEntry;
  mnemory_extraction?: ModelRoutingEntry;
  mnemory_retrieval?: ModelRoutingEntry;
  mnemory_consolidation?: ModelRoutingEntry;
  mnemory_maintenance?: ModelRoutingEntry;
  mnemory_embedding?: ModelRoutingEntry;
  default: ModelRoutingEntry;
  classifier: ModelRoutingEntry;
  auxiliary_generation: ModelRoutingEntry;
  evaluator: ModelRoutingEntry;
  speech_to_text: ModelRoutingEntry;
  recording_transcription?: ModelRoutingEntry;
  text_to_speech: ModelRoutingEntry;
  audio_narrative?: ModelRoutingEntry;
  image_generation: ModelRoutingEntry;
  video_generation?: ModelRoutingEntry;
  video_editing?: ModelRoutingEntry;
  video_analysis?: ModelRoutingEntry;
  attachment_analysis: ModelRoutingEntry;
  captcha_solving?: ModelRoutingEntry;
  embedding: ModelRoutingEntry;
}

export interface TtsSynthesizeRequest {
  text: string;
  message_id?: string | null;
  agent_id?: string | null;
  voice?: string | null;
  provider_id?: string | null;
  model?: string | null;
  format?: string;
  speed?: number;
  low_latency?: boolean;
  use_user_preferences?: boolean;
  adaptation?: 'as_is' | 'listenable';
}

export interface TtsSynthesizeResponse {
  audio_url: string;
  content_type: string;
  duration_seconds: number | null;
  voice: string;
  model: string;
  cached: boolean;
  parts?: SpeechPart[];
  adapted?: boolean;
  script_artifact_id?: string | null;
  warnings?: string[];
}

export interface SpeechPart {
  artifact_id: string;
  audio_url: string;
  content_type: string;
  duration_seconds?: number | null;
}

export interface AudioJob {
  job_id: string;
  deliverable_id: string;
  content_ref?: string | null;
  mode: 'narration' | 'podcast';
  length?: 'shorter' | 'default' | 'longer' | null;
  target_words?: number | null;
  status: 'queued' | 'scripting' | 'synthesizing' | 'completed' | 'failed' | 'cancelled' | 'interrupted';
  completed_parts: number;
  total_parts: number;
  parts: SpeechPart[];
  script_artifact_id: string | null;
  script_url: string | null;
  error_code: string | null;
  created_at: string;
  warnings?: string[];
}

export type RecordingStatus =
  | 'awaiting_audio'
  | 'queued'
  | 'transcribing'
  | 'transcribed'
  | 'failed'
  | 'interrupted'
  | 'cancelled';
export type RecordingTitleSource = 'unset' | 'client' | 'cognis' | 'user';
export type RecordingSourceClient = 'macos' | 'pwa' | 'upload';
export type RecordingSegmentUploadState =
  | 'initiating'
  | 'uploading'
  | 'completing'
  | 'completed'
  | 'failed';

export interface RecordingTrack {
  track_id: string;
  kind: 'microphone' | 'system' | 'mixed' | 'file';
  channel_index?: number;
  device_name?: string | null;
}

export interface RecordingGap {
  at_ms: number;
  duration_ms: number;
  reason: 'interrupted' | 'sleep' | 'paused';
}

export interface RecordingAppActivity {
  start_ms: number;
  end_ms: number;
  bundle_id?: string | null;
  app_name?: string | null;
}

export interface RecordingCalendarEvent {
  title?: string | null;
  starts_at?: string | null;
  ends_at?: string | null;
  organizer?: string | null;
  attendees?: { name?: string | null; email?: string | null }[];
  meeting_url?: string | null;
}

export interface RecordingLocation {
  name?: string | null;
  latitude?: number | null;
  longitude?: number | null;
  accuracy_m?: number | null;
}

export interface RecordingCreate {
  schema?: 'cognis.recording/v1';
  client_recording_id: string;
  title?: string | null;
  source_client: RecordingSourceClient;
  client_version?: string | null;
  started_at: string;
  ended_at?: string | null;
  duration_ms?: number;
  timezone?: string | null;
  language_hint?: string | null;
  tracks: RecordingTrack[];
  gaps?: RecordingGap[];
  app_activity?: RecordingAppActivity[];
  calendar_event?: RecordingCalendarEvent | null;
  location?: RecordingLocation | null;
  project_id?: string | null;
}

export interface RecordingSegmentCreate {
  sequence: number;
  offset_ms: number;
  duration_ms?: number | null;
  mime_type: string;
  size_bytes: number;
  sha256: string;
}

export interface RecordingUploadSession {
  segment_id: string;
  sequence: number;
  state: RecordingSegmentUploadState;
  part_size: number;
  part_count: number;
  received_parts: number[];
  error_code?: string | null;
}

export interface RecordingSegmentView {
  artifact_id: string;
  audio_url: string | null;
  content_type: string;
  duration_seconds?: number | null;
  sequence: number;
  offset_ms: number;
  url_expires_at?: string | null;
}

export interface RecordingTranscriptionView {
  transcription_id: string;
  status: 'queued' | 'transcribing' | 'transcribed' | 'failed' | 'interrupted' | 'cancelled';
  error_code?: string | null;
  route_role?: string | null;
  provider_id?: string | null;
  model?: string | null;
  total_chunks: number;
  completed_chunks: number;
  uncertain_chunks: number;
  uncertain_audio_ms: number;
  created_at: string;
}

export interface RecordingView {
  recording_id: string;
  client_recording_id: string;
  status: RecordingStatus;
  title: string | null;
  title_source: RecordingTitleSource;
  source_client: RecordingSourceClient;
  started_at: string;
  ended_at: string | null;
  duration_ms: number;
  timezone: string | null;
  language_hint: string | null;
  tracks: RecordingTrack[];
  gaps: RecordingGap[];
  app_activity: RecordingAppActivity[];
  calendar_event: RecordingCalendarEvent | null;
  location: RecordingLocation | null;
  segments: RecordingSegmentView[];
  uploads: RecordingUploadSession[];
  transcript_artifact_id: string | null;
  transcription: RecordingTranscriptionView | null;
  error_code: string | null;
  can_delete: boolean;
  created_at: string;
  updated_at: string;
}

export interface TranscriptSpeaker {
  speaker_id: string;
  label: string;
  display_name?: string | null;
  track_id?: string | null;
  is_local_user?: boolean;
}

export interface TranscriptSegment {
  segment_id: string;
  start_ms: number;
  end_ms: number;
  speaker_id?: string | null;
  track_id?: string | null;
  source_app?: string | null;
  text: string;
  confidence?: number | null;
}

export interface RecordingTranscript {
  schema?: 'cognis.recording.transcript/v1';
  language?: string | null;
  provenance: {
    producer: 'client' | 'cognis';
    provider_id?: string | null;
    model?: string | null;
    route_role?: string | null;
    executor_id?: string | null;
    client_engine?: string | null;
    created_at: string;
  };
  speakers: TranscriptSpeaker[];
  segments: TranscriptSegment[];
}

export interface RecordingPatch {
  title?: string | null;
  speakers?: { speaker_id: string; display_name: string | null }[] | null;
}

export interface RecordingTranscriptionCreate {
  idempotency_key: string;
  route_role?: 'recording_transcription' | 'speech_to_text' | null;
  resend_uncertain?: boolean;
  confirmed_audio_ms?: number | null;
}

export interface RecordingSummary {
  status: RecordingStatus;
  duration_ms: number;
  started_at: string;
  source_client: RecordingSourceClient;
  title_source: RecordingTitleSource;
}

export interface RecordingUpdatedEvent {
  recording_id: string;
  status: RecordingStatus | null;
  title: string | null;
  updated_at: string;
  deleted: boolean;
}

export interface AudioJobCreateRequest {
  content_ref?: string;
  deliverable_id?: string;
  mode: 'narration' | 'podcast';
  idempotency_key: string;
  target_minutes?: number;
  length?: 'shorter' | 'default' | 'longer';
  voice?: string;
}

export interface PodcastLengthEstimate {
  length: 'shorter' | 'default' | 'longer';
  target_words: number;
  seconds_min: number;
  seconds_max: number;
}

export interface DocumentAudioContext {
  supported: boolean;
  can_estimate?: boolean;
  can_generate: boolean;
  can_cancel: boolean;
  detail: string | null;
  jobs: AudioJob[];
}

export interface SttTranscribeResponse {
  text: string;
  language: string | null;
  duration_seconds: number | null;
  model: string;
}

export interface SecretMetadata {
  name: string;
  scope: string;
  agent_id: string | null;
  description: string | null;
  /** The record is kept without a value; absent from older controllers. */
  revoked?: boolean;
}

/**
 * Credential kinds. `bitwarden_account` signs in to a vault connection: only its owner creates
 * it, and no agent can request, be granted or read it.
 */
export type CredentialKind =
  | 'text'
  | 'token'
  | 'username_password'
  | 'totp_seed'
  | 'recovery_codes'
  | 'browser_storage_state'
  | 'claude_code_profile'
  | 'bitwarden_account';

export interface CredentialMetadata {
  credential_id: string;
  kind: CredentialKind;
  label: string;
  metadata: Record<string, unknown>;
  field_names: string[];
  /** `builtin` keeps the value in Cognis; any other source (`vaultwarden`) is a link. */
  source: string;
  /** The vault connection of a linked credential; null when built in. */
  connection_id?: string | null;
  scope: string;
  agent_id: string | null;
  description: string | null;
  version: number;
  status: string;
  last_verified_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export type CredentialStoreServer = 'bitwarden_us' | 'bitwarden_eu' | 'custom';

/** A connection to a Bitwarden-compatible vault; it references its account credential, never a value. */
export interface CredentialStoreConnection {
  connection_id: string;
  name: string;
  provider: string;
  server: CredentialStoreServer;
  /** Set only for a `custom` server. */
  base_url: string | null;
  credential_id: string;
  credential_label: string | null;
  enabled: boolean;
  revision: number;
  /** Credentials linked to items of this vault. */
  link_count: number;
  last_ok_at: string | null;
  last_error_code: string | null;
  last_error_at: string | null;
  created_at: string;
  updated_at: string;
  /** What the answering replica holds; not persisted. */
  replica_state: CredentialStoreReplicaState;
  /** Cognis never changes the vault while this is set. */
  read_only: boolean;
  /** The collection of new items; null keeps them among the account's own items. */
  new_items_collection_id: string | null;
  /** Agents of the owner that link items of this vault without per-item approval. */
  operators: CredentialStoreOperator[];
}

/** Only `read` is accepted today; `read_write` is refused with `credential_store_mode_not_supported`. */
export type CredentialStoreOperatorMode = 'read' | 'read_write';

export interface CredentialStoreOperator {
  agent_id: string;
  mode: CredentialStoreOperatorMode;
}

export interface CredentialStoreOperatorRequest {
  mode: CredentialStoreOperatorMode;
}

export type CredentialStoreReplicaState = 'idle' | 'unlocking' | 'ready' | 'stale' | 'error';

/** A selectable vault server; `verified` is false for what no test has exercised. */
export interface CredentialStoreServerInfo {
  id: CredentialStoreServer;
  label: string;
  verified: boolean;
  requires_base_url: boolean;
}

/** Test a connection that is not saved yet. */
export interface CredentialStoreTestDraftPayload {
  server: CredentialStoreServer;
  base_url?: string | null;
  credential_id: string;
}

/** Counts or a typed error code; never an item name or a server message. */
export interface CredentialStoreTestResult {
  ok: boolean;
  item_count: number | null;
  collection_count: number | null;
  error_code: string | null;
}

export interface CredentialStoreCreatePayload {
  name: string;
  credential_id: string;
  server: CredentialStoreServer;
  base_url?: string | null;
  provider?: string;
  enabled?: boolean;
  read_only?: boolean;
  new_items_collection_id?: string | null;
  operators?: CredentialStoreOperator[];
}

/** One vault item by name; reading the list never returns a value. */
export interface CredentialStoreItem {
  item_id: string;
  name: string;
  item_type: string;
  field_names: string[];
  collection_ids: string[];
  /** The credential that already stands for the item, if one can be used. */
  linked_credential_id: string | null;
}

export interface CredentialStoreCollection {
  collection_id: string;
  /** Null when the account may not read the name. */
  name: string | null;
  /** Whether the vault lets the account add items here. */
  writable: boolean;
}

export interface CredentialStoreItems {
  /** `ok`, `source_stale` or `source_unavailable`; items are listed only with `ok`. */
  state: string;
  items: CredentialStoreItem[];
  collections: CredentialStoreCollection[];
  truncated: boolean;
}

/** A vault item the person chose, to be used through a credential reference. */
export interface CredentialLinkCreatePayload {
  connection_id: string;
  item_id: string;
}

/** Only the fields present change; null clears `base_url` and the collection of new items. */
export interface CredentialStoreUpdatePayload {
  name?: string;
  credential_id?: string;
  server?: CredentialStoreServer;
  base_url?: string | null;
  read_only?: boolean;
  new_items_collection_id?: string | null;
}

export interface CredentialStoreEnabledPayload {
  enabled: boolean;
}

/** The Vaultwarden item a credential request asks to link: display data, never a value. */
export interface CredentialRequestLink {
  connection_id: string;
  item_id: string;
  item_name: string;
  item_type: string;
  field_names: string[];
}

export interface CredentialUpsertPayload {
  credential_id: string;
  kind: string;
  label: string;
  payload: Record<string, unknown>;
  metadata: Record<string, unknown>;
  scope?: string;
  agent_id?: string | null;
  description?: string | null;
  expires_at?: string | null;
}

export interface WebConfigStatus {
  backend: string;
  /** First active backend of each axis. */
  search_backend: string;
  fetch_backend: string;
  /** Configured priority order, including backends that are not usable yet. */
  search_backends: string[];
  fetch_backends: string[];
  /** Priority order filtered to enabled and configured backends. */
  active_search_backends: string[];
  active_fetch_backends: string[];
  browser_search_enabled: boolean;
  fetch_fallback_browser: boolean;
  browser_fetch_session_idle_seconds: number;
  browser_fetch_wait_timeout_seconds: number;
  browser_fetch_navigation_timeout_seconds: number;
  browser_fetch_wait_until: string;
  browser_fetch_network_idle_after_dom_seconds: number;
  browser_fetch_headed_fallback_enabled: boolean;
  browser_search_engines: string[];
  browser_search_parallel: number;
  browser_search_max_sessions_per_user: number;
  browser_search_session_idle_seconds: number;
  browser_search_min_interval_seconds: number;
  browser_search_captcha_cooldown_seconds: number;
  browser_human_timing: 'off' | 'low' | 'normal' | 'high';
  search_browser_budget_seconds: number;
  fetch_primary_budget_ratio: number;
  tavily_configured: boolean;
  tavily_enabled: boolean;
  brave_configured: boolean;
  brave_enabled: boolean;
  searxng_url: string;
  searxng_engines: string;
  searxng_categories: string;
  searxng_language: string;
  searxng_configured: boolean;
  searxng_enabled: boolean;
  available_backends: string[];
  available_search_backends: string[];
  available_fetch_backends: string[];
}

export interface WebBackendUpdatePayload {
  enabled: boolean;
  api_key?: string | null;
  remove_configuration?: boolean;
  searxng_url?: string;
  searxng_engines?: string;
  searxng_categories?: string;
  searxng_language?: string;
}

export interface WebDefaultsUpdatePayload {
  search_backends?: Array<'browser' | 'searxng' | 'brave' | 'tavily' | 'direct'>;
  fetch_backends?: Array<'direct' | 'browser' | 'tavily'>;
  browser_search_enabled?: boolean;
}

export interface ProviderHealth {
  name: string;
  status: string;
  latency_ms?: number | null;
  circuit_state?: string | null;
  error?: string | null;
  details?: Record<string, unknown> | null;
}

export interface HealthResponse {
  status: string;
  providers: Record<string, ProviderHealth>;
  usage_analytics_enabled?: boolean;
  remember_queue?: {
    depth: number;
  } | null;
  federation?: {
    active: boolean;
    reason: FederationUnavailableReason | null;
    /** The address at which people can sign in with their home instance, if they can. */
    home_login_origin?: string | null;
  } | null;
}

export type FederationUnavailableReason =
  | 'federation_disabled'
  | 'no_public_https_origin'
  | 'federation_key_missing'
  | 'federation_key_invalid'
  | 'federation_ca_invalid';

export type FederationMode = 'open' | 'allowlist' | 'off';

/** `GET /api/v1/system/federation`, for administrators. */
export interface FederationStatus {
  active: boolean;
  reason: FederationUnavailableReason | null;
  mode: FederationMode;
  origin: string | null;
  trusted_instances: string[];
  blocked_instances: string[];
  /** Whether programs may use agents with an access key, independent of `mode`. */
  access_keys_enabled: boolean;
}

export interface SystemDiagnostics {
  readiness: Record<string, boolean>;
  ui: Record<string, unknown>;
  database: Record<string, unknown>;
  config: Record<string, unknown>;
  providers: Array<Record<string, unknown>>;
  agents: Record<string, unknown>;
  key_fingerprint: string | null;
}

export interface Escalation {
  call_id: string;
  session_id: string | null;
  tool_name: string | null;
  arguments_display?: Record<string, unknown> | null;
  decision: string;
  resolved: boolean;
  reasoning: string | null;
  risk: string | null;
  timeout_seconds?: number;
  received_at?: number;
  managed_conversation_title?: string | null;
  managed_target_agent_id?: string | null;
  managed_origin_conversation_id?: string | null;
}

export interface Notification {
  notification_id: string;
  notification_type: string;
  conversation_id: string;
  task_id: string | null;
  step_name: string | null;
  step_run_id: string | null;
  session_id: string | null;
  payload: Record<string, unknown>;
  status: string;
  resolution: Record<string, unknown> | null;
  created_at: string | null;
  resolved_at: string | null;
  /** The task a request belongs to, by title and origin. */
  work?: TaskWorkContext | null;
  /** The site a requested credential will be bound to. */
  credential_site?: CredentialRequestSite | null;
}

/** Where a typed credential will belong, in plain ASCII made by the server. */
export interface CredentialRequestSite {
  sites: string[];
  /** The sites of the stored credential, when the new value changes them. None is an empty list. */
  previous: string[] | null;
}

export interface TaskWorkContext {
  task_id: string;
  title: string;
  origin?: { type: string; id?: string | null; label?: string | null; anchor?: string | null } | null;
}

export type AttentionActionKind =
  | 'escalation'
  | 'gate'
  | 'step_question'
  | 'credential_request'
  | 'auth_challenge'
  | 'oauth_authorization'
  | 'unsupported';

export interface AttentionActionSource {
  notification_id: string;
  conversation_id: string;
  managed_origin_conversation_id: string | null;
  task_id: string | null;
  step_name: string | null;
  step_run_id: string | null;
  session_id: string | null;
}

export interface AttentionActionSummary {
  action_id: string;
  kind: AttentionActionKind;
  status: string;
  availability: 'actionable' | 'read_only' | 'resolving' | 'recovery_required' | 'unsupported' | 'expired' | 'resolved';
  title: string;
  source: AttentionActionSource;
  can_resolve: boolean;
  has_action_form?: boolean;
  expires_at: string | null;
  revision: number;
  convergence_id: string;
}

export interface AttentionActionChoice {
  action: string;
  label: string;
  intent: 'primary' | 'secondary' | 'danger';
  input: 'none' | 'note' | 'feedback' | 'structured' | 'credential' | 'auth_fields';
  /** The gate option accepts an edited draft. */
  edit?: boolean;
}

/** Where in the user's vault a requested value is saved: display data, never a value. */
export interface CredentialRequestVault {
  action: 'create' | 'update';
  store_name: string;
  item_name: string;
  collection_name: string | null;
  /** Where a browser may enter the value, as a sentence. */
  browser_use: string;
}

export interface AttentionActionDisplay {
  message: string | null;
  tool_name: string | null;
  arguments_display: Record<string, unknown> | null;
  reasoning: string | null;
  risk: string | null;
  questions: QuestionSetQuestion[];
  required_fields: string[];
  credential_id: string | null;
  credential_kind: string | null;
  credential_label: string | null;
  credential_scope: string | null;
  credential_link: CredentialRequestLink | null;
  /** The site a typed value will be bound to, and the one it is taken from. */
  credential_site?: CredentialRequestSite | null;
  credential_vault: CredentialRequestVault | null;
  authorization_url: string | null;
  user_code: string | null;
  callback_mode: string | null;
  executor_name: string | null;
  mcp_server_id: string | null;
  draft?: GateDraft | null;
  /** A gate's technical evidence; shown only behind a disclosure. */
  detail?: string | null;
  /** The task the action belongs to, by title and origin. */
  work?: TaskWorkContext | null;
}

export interface AttentionActionDetail extends AttentionActionSummary {
  display: AttentionActionDisplay;
  allowed_actions: AttentionActionChoice[];
}

export interface AttentionActionResolvePayload {
  expected_revision: number;
  submission_id: string;
  action: string;
  note?: string;
  feedback?: string;
  answers?: QuestionSetAnswer[];
  response_fields?: Record<string, string>;
  credential?: CredentialUpsertPayload;
  draft_text?: string;
  draft_sha256?: string;
}

export interface AttentionActionResolveResponse {
  action_id: string;
  status: string;
  decision: string | null;
  revision: number;
  convergence_id: string;
}

export interface VapidPublicKeyResponse {
  enabled: boolean;
  public_key: string | null;
  reason: string | null;
}

export interface PushSubscriptionResponse {
  subscription_id: string;
  enabled: boolean;
  /** Endpoint permanently rejected by the push service; resubscribe. */
  gone?: boolean;
}

export interface PushSubscriptionStatusResponse {
  configured: boolean;
  enabled_subscriptions: number;
  last_error: string | null;
}

export interface PushSubscriptionTestResponse {
  sent_to: number;
  errors: number;
}

export interface PushSubscriptionPayload {
  endpoint: string;
  expirationTime?: number | null;
  keys: {
    p256dh: string;
    auth: string;
  };
  platform?: string | null;
}

export interface WebSocketAuthenticatedEvent {
  type: 'authenticated';
}

export interface WebSocketChunkEvent {
  type: 'chunk';
  conversation_id?: string;
  session_id?: string;
  message_id: string;
  turn_id?: string | null;
  content: string;
  index: number;
  content_offset?: number;
  chat_mode?: ChatMode;
  chat_mode_source?: ChatModeSource;
}

export interface WebSocketAssistantStreamSnapshotEvent extends ActiveStreamSnapshot {
  type: 'assistant_stream_snapshot';
}

export interface WebSocketChunkGapEvent {
  type: 'chunk_gap';
  conversation_id?: string;
  session_id?: string;
  message_id: string;
  turn_id?: string | null;
  dropped_count: number;
  recoverable: boolean;
}

export interface ContextUsage {
  /** Session this measurement belongs to; absent from older controllers. */
  session_id?: string | null;
  runtime_metadata_revision?: number;
  turn_id?: string | null;
  runtime_selection_revision?: number | null;
  measured_at?: string | null;
  measurement_source?: 'projected_prompt' | string | null;
  prompt_tokens: number;
  max_context_tokens: number;
  max_input_tokens?: number;
  percentage: number;
  model: string;
  reasoning_effort: string | null;
  agent_id?: string | null;
  agent_profile_id?: string | null;
  requested_agent_profile_id?: string | null;
  agent_profile_source?: string | null;
  agent_profile_synthetic?: boolean | null;
  provider_id?: string | null;
  available_prompt_tokens?: number;
  effective_prompt_budget?: number;
  reserve_output_tokens?: number;
  effective_reserve_output_tokens?: number;
  context_projection_policy?: ContextProjectionPolicyUsage | null;
  raw_prompt_tokens?: number | null;
  estimator_identity?: string | null;
  prompt_token_calibration?: PromptTokenCalibration | null;
  last_llm_usage?: TokenUsage;
  prompt_cache?: PromptCacheUsage | null;
  last_projection?: LastContextProjection | null;
  /** Tool calls that reused evidence cleared since the last projection. */
  projection_recoveries?: number | null;
}

export interface PromptTokenCalibration {
  provider_id?: string | null;
  model: string;
  estimator_identity: string;
  observed_ratio: number;
  applied_ratio: number;
  raw_prompt_tokens: number;
  actual_prompt_tokens: number;
  source_request_id: string;
  updated_at: string;
}

export interface GenerationPerformanceSnapshot {
  is_local: boolean;
  provider_id: string | null;
  provider_name: string | null;
  runtime: string | null;
  location: string | null;
  executor_id: string | null;
  executor_name: string | null;
  model: string;
  digest: string | null;
  quantization: string | null;
  configured_context_tokens: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  prompt_tokens_per_second: number | null;
  generation_tokens_per_second: number | null;
  time_to_first_token_seconds: number | null;
  load_duration_seconds: number | null;
  total_duration_seconds: number | null;
  processor: string | null;
  gpu_residency: string | null;
  measured_at: string;
}

export interface TokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cached_tokens?: number;
  cache_read_input_tokens?: number;
  cache_write_tokens?: number;
  cache_creation_input_tokens?: number;
}

/** The single context projection rule in tokens of the effective prompt budget. */
export interface ContextProjectionPolicyUsage {
  available_prompt_tokens: number;
  trigger_tokens: number;
  cross_turn_target_tokens: number;
  within_turn_target_tokens: number;
  /** Compaction runs instead when a projection cannot get below these. */
  cross_turn_exhaustion_tokens: number;
  within_turn_exhaustion_tokens: number;
}

export type PromptCacheState = 'warm' | 'expiring_soon' | 'cold' | 'not_cached' | 'unknown';

/** Prompt-cache state from the same window the projection policy uses. Times are UNIX seconds. */
export type PromptCacheUsage =
  | { mode: 'provider_managed'; keepalive_active: boolean }
  | {
      mode: 'explicit';
      state: PromptCacheState;
      keepalive_active: boolean;
      evaluated_at: number;
      source?: 'observation' | 'last_model_response';
      ttl_seconds?: number;
      confirmed_at?: number;
      cold_after?: number | null;
      expiring_soon_after?: number | null;
    };

export interface LastContextProjection {
  phase: 'cross_turn' | 'within_turn' | string;
  before_prompt_tokens: number;
  after_prompt_tokens: number;
  /** ISO 8601 */
  at: string;
}

export interface WebSocketMessageCompleteEvent {
  type: 'message_complete';
  conversation_id?: string;
  session_id?: string;
  message_id: string;
  turn_id?: string | null;
  content?: string;
  seq: number;
  token_usage: Record<string, unknown> | null;
  context_usage: ContextUsage | null;
  last_generation?: GenerationPerformanceSnapshot | null;
  queued_count: number;
  messages?: QueuedMessage[];
  completed_at?: string | null;
  attachments?: AttachmentRef[];
  chat_mode?: ChatMode;
  chat_mode_source?: ChatModeSource;
  partial?: boolean;
  finish_reason?: string | null;
  assistant_phase_index?: number;
  turn_cycle_index?: number | null;
  runtime?: MessageRuntimeMetadata | null;
}

export interface WebSocketTurnStartedEvent {
  type: 'turn_started';
  conversation_id?: string;
  session_id?: string;
  message_id?: string;
  turn_id?: string | null;
  chat_mode?: ChatMode;
  chat_mode_source?: ChatModeSource;
}

export interface WebSocketTurnSettledEvent {
  type: 'turn_settled';
  conversation_id?: string;
  session_id?: string;
  message_id?: string;
  turn_id?: string | null;
  queued_count?: number;
  completed_at?: string | null;
  chat_mode?: ChatMode;
  chat_mode_source?: ChatModeSource;
}

export interface WebSocketToolCallEvent {
  type: 'tool_call';
  conversation_id?: string;
  session_id?: string;
  seq?: number;
  turn_id?: string | null;
  call_id: string;
  tool_name: string;
  status: string;
  arguments?: Record<string, unknown>;
  timestamp?: string | null;
}

export interface WebSocketToolProgressEvent {
  type: 'tool_progress';
  conversation_id?: string;
  session_id?: string;
  turn_id?: string | null;
  call_id: string;
  tool_name: string;
  progress?: {
    phase?: string;
    input_chars?: number;
    input_lines?: number;
    complete?: boolean;
  };
  timestamp?: string | null;
}

export interface WebSocketDelegationStartedEvent {
  type: 'delegation_started';
  conversation_id?: string;
  parent_session_id?: string;
  child_session_id: string;
  mode: string;
  agent_id?: string;
  task?: string;
}

export interface WebSocketDelegationProgressEvent {
  type: 'delegation_progress';
  conversation_id?: string;
  child_session_id: string;
  step?: string;
  progress?: string;
  tool_call_count?: number;
  max_tool_calls?: number;
  last_tool?: string;
  todos?: Record<string, unknown>[];
}

export interface WebSocketDelegationCompletedEvent {
  type: 'delegation_completed';
  conversation_id?: string;
  child_session_id: string;
  agent_id?: string;
  task?: string;
  result?: string;
  todos?: Record<string, unknown>[];
}

export interface WebSocketDelegationFailedEvent {
  type: 'delegation_failed';
  conversation_id?: string;
  child_session_id: string;
  agent_id?: string;
  task?: string;
  reason?: string;
  todos?: Record<string, unknown>[];
}

export interface WebSocketWorkflowStepStartedEvent {
  type: 'workflow_step_started';
  conversation_id?: string;
  task_id: string;
  step_name: string;
  step_run_id?: string;
}

export interface WebSocketWorkflowComposedEvent {
  type: 'workflow_composed';
  conversation_id?: string;
  task_id?: string | null;
  schedule_id?: string | null;
  workflow_id: string;
  workflow_name: string;
  lifecycle: string;
  steps: string[];
}

export interface WebSocketWorkflowStepCompletedEvent {
  type: 'workflow_step_completed';
  conversation_id?: string;
  task_id: string;
  step_name: string;
  attempt?: number;
}

export interface WebSocketWorkflowGateEvent {
  type: 'workflow_gate';
  conversation_id?: string;
  notification_id?: string;
  task_id: string;
  step_name?: string;
  message?: string;
  options?: Array<Record<string, unknown>>;
  context?: Record<string, unknown>;
}

export interface WebSocketWorkflowQuestionEvent {
  type: 'workflow_step_question';
  conversation_id?: string;
  notification_id?: string;
  task_id?: string;
  step_name?: string;
  questions?: QuestionSetQuestion[];
  context?: Record<string, unknown>;
  managed_conversation_title?: string | null;
  managed_target_agent_id?: string | null;
  managed_origin_conversation_id?: string | null;
}

export interface WebSocketWorkflowGateResolvedEvent {
  type: 'workflow_gate_resolved';
  conversation_id?: string;
  notification_id?: string;
  decision?: string;
}

export interface WebSocketWorkflowQuestionResolvedEvent {
  type: 'workflow_step_question_resolved';
  conversation_id?: string;
  notification_id?: string;
  decision?: string;
}

export interface WebSocketAuthChallengeEvent {
  type: 'auth_challenge';
  conversation_id?: string;
  notification_id: string;
  task_id?: string | null;
  step_name?: string;
  label?: string;
  message?: string;
  kind?: string;
  metadata?: Record<string, unknown>;
  required_fields?: unknown[];
  expires_at?: string;
  managed_conversation_title?: string | null;
  managed_target_agent_id?: string | null;
  managed_origin_conversation_id?: string | null;
}

export interface WebSocketAuthChallengeResolvedEvent {
  type: 'auth_challenge_resolved';
  conversation_id?: string;
  notification_id?: string;
  decision?: string;
}

export interface WebSocketCredentialRequestEvent {
  type: 'credential_request';
  conversation_id?: string;
  notification_id: string;
  task_id?: string | null;
  step_name?: string;
  label?: string;
  message?: string;
  credential_id?: string;
  kind?: string;
  metadata?: Record<string, unknown>;
  required_fields?: unknown[];
  link?: CredentialRequestLink | null;
  vault?: CredentialRequestVault | null;
}

export interface WebSocketCredentialRequestResolvedEvent {
  type: 'credential_request_resolved';
  conversation_id?: string;
  notification_id?: string;
  decision?: string;
}

export interface WebSocketWorkflowCompletedEvent {
  type: 'workflow_completed';
  conversation_id?: string;
  task_id: string;
  turn_id?: string | null;
  result?: string;
}

export interface WebSocketWorkflowFailedEvent {
  type: 'workflow_failed';
  conversation_id?: string;
  task_id: string;
  turn_id?: string | null;
  reason?: string;
}

export interface WebSocketWorkflowCancelledEvent {
  type: 'workflow_cancelled';
  conversation_id?: string;
  task_id: string;
  turn_id?: string | null;
  reason?: string;
}

export interface WebSocketTaskPausedEvent {
  type: 'task_paused';
  conversation_id?: string;
  task_id: string;
  turn_id?: string | null;
}

export interface WebSocketQueuedEvent {
  type: 'queued';
  conversation_id?: string;
  queued_count: number;
  messages?: QueuedMessage[];
  reason?: string | null;
  code?: string | null;
  command?: string | null;
  task_id?: string | null;
  command_result?: boolean;
}

export interface QueuedMessage {
  queue_id: string;
  client_message_id?: string | null;
  content: string;
  kind?: 'automatic_continuation';
  continuation_reason?: string | null;
  attachments: AttachmentRef[];
  created_at?: string | null;
  updated_at?: string | null;
  status?: 'queued' | 'recoverable' | 'committing';
  cancel_requested?: boolean;
  can_edit?: boolean;
  position: number;
}

export interface QueuedMessagesResponse {
  messages: QueuedMessage[];
  queued_count: number;
}

export interface WebSocketQueuedMessagesUpdatedEvent {
  type: 'queued_messages_updated';
  conversation_id?: string;
  queued_count: number;
  messages: QueuedMessage[];
}

export interface WebSocketReconnectedEvent {
  type: 'reconnected';
  conversation_id?: string;
  session_id?: string;
  missed_events_count: number;
  last_seq?: number;
  has_active_turn?: boolean;
  /** Emitted by the web client itself after a socket re-authenticates. */
  client_resync?: boolean;
}

export interface WebSocketScopeInvalidatedEvent {
  type: 'scope_invalidated';
  /** Server-proven metadata refresh, never an access-revocation signal. */
  metadata_only?: boolean;
  reason:
    | 'event_store_session_invalidated'
    | 'chat_scope_changed'
    | 'task_progress_changed'
    | 'notification_state_changed'
    | 'executor_state_changed'
    | 'sidebar_changed'
    | 'schedule_action_changed';
  revision: string;
  scope_key?: string;
  conversation_id?: string;
  session_id?: string;
  task_id?: string;
  schedule_id?: string;
  step_run_id?: string;
}

export interface WebSocketExecutorMonitorEvent {
  type: 'executor_monitor_update';
  executor_id: string;
  details_revision: string | null;
  status: string;
  runtime_state: string;
  desired_config_version: number;
  applied_config_version: number;
  last_observed_at: string | null;
  resource_snapshot: ExecutorResourceSnapshot | null;
}

export interface WebSocketWorkInvalidatedEvent {
  type: 'work_invalidated';
  reason: 'work_invalidated';
  revision: string;
  work_scope_key: string;
}

/** Work items (`cognis/core/work_items.py`, docs/specs/work-items.md). */
export type WorkItemState = 'queued' | 'running' | 'waiting_for_you' | 'paused' | 'done' | 'failed' | 'cancelled';
export type WorkItemAction = 'answer' | 'approve' | 'deny' | 'retry' | 'cancel' | 'open' | 'send' | 'continue';
export type WorkOriginType = 'app' | 'document' | 'chat' | 'schedule' | 'task' | 'api';
/** Where a task started (`cognis/models/task.py` WorkOrigin), stamped by the server. */
export interface WorkOrigin { type: WorkOriginType; id: string | null; anchor: string | null }
/** The external item (a PR, an issue, a ledger row) a piece of work is about. */
export interface WorkExternal { system: string; key: string; url: string | null; title: string | null }
export interface WorkItemOrigin { type: WorkOriginType; id: string | null; label?: string | null; anchor: string | null }
export interface WorkItem {
  id: string;
  kind: 'task' | 'conversation';
  title: string;
  agent_id: string | null;
  project_id: string | null;
  origin: WorkItemOrigin | null;
  external: WorkExternal | null;
  state: WorkItemState;
  waiting: {
    kind: 'question' | 'gate' | 'approval' | 'credential' | 'watch'; prompt: string | null; options: string[]; since: string | null;
    /** A gate's draft text; owners only. */
    draft?: GateDraft | null;
    /** A watch's identity for `POST /work-items/{id}/resume`, and when it times out. */
    key?: string | null;
    generation?: number | null;
    deadline?: string | null;
  } | null;
  step: { name: string; index: number; count: number } | null;
  last_result: WorkItemResult | null;
  failure: { reason: string | null; at: string | null } | null;
  /** A failure its agent is handling in a turn right now; it needs nobody yet. */
  agent_on_it?: boolean;
  open_url: string;
  /** A failed document action's run, for its owner. */
  action_run?: { document_id: string; action: string; run_id: string } | null;
  started_at: string | null;
  updated_at: string;
  actions: WorkItemAction[];
  /** A managed conversation's todos, for its owner only. */
  todos?: { content: string; status: string }[];
  /** A task's pipeline stages (`cognis/core/work_stages.py`); empty without stage metadata. */
  stages?: WorkItemStage[];
  /** What the person allowed when board work started (`cognis/core/work_authorization.py`). */
  authorization?: WorkAuthorization | null;
  /** Estimated USD cost, owners only; null when any of its usage is unpriced (never 0 for unknown). */
  cost_usd?: number | null;
}
/** What the work produced: the agent's final message (markdown), a deliverable, files by reference. */
export interface WorkItemResult {
  summary: string | null;
  deliverable_id: string | null;
  deliverable_title?: string | null;
  attachments?: { artifact_id: string; filename: string | null; mime_type: string | null; size_bytes: number | null; kind: string | null }[];
  at: string | null;
}
/** `tasks.work_authorization`: stages that run without asking, who allowed them, and the start text. */
export interface WorkAuthorization {
  stages: string[];
  by: string;
  at: string;
  pipeline: string | null;
  text: string | null;
  /** Digest of the workflow definition the stages were authorized for; another revision asks again. */
  workflow_digest: string | null;
}
export type WorkItemStageState = 'pending' | 'running' | 'waiting' | 'done' | 'failed' | 'skipped' | 'cancelled';
export interface WorkItemStage {
  id: string;
  label: string;
  kind: 'agent' | 'gate' | 'watch' | 'communication' | 'action';
  state: WorkItemStageState;
  owner: { kind: 'agent' | 'person' | 'other'; id: string | null };
  started_at: string | null;
  finished_at: string | null;
  /** Owners only. */
  evidence: { label: string; url: string | null; artifact_id: string | null }[];
}
/** `POST /work-items/{id}/resume`: end a watch (owner only). */
export interface WorkItemResumeRequest {
  key: string; generation: number; outcome: 'met' | 'failed';
  evidence?: { label: string; url?: string; artifact_id?: string }[];
}
export interface WorkItemList { items: WorkItem[]; next_cursor: string | null; revision: number }
export interface WorkItemQuery {
  origin_type?: WorkOriginType; origin_id?: string; origin_anchor?: string;
  /** Repeatable, at most 100: items about any of these external keys. */
  external_key?: string | string[];
  state?: WorkItemState | WorkItemState[]; project_id?: string; agent_id?: string; limit?: number;
  /** Also failures older than the recent-failure window (a row's run history). */
  include_history?: boolean;
}
/** Start work on an item-list row; the server reads the row itself (`POST /deliverables/{id}/work`). */
export interface StartWorkRequest {
  block_id: string; key: string; verb: string; idempotency_key: string;
  text?: string; agent_id?: string; params?: Record<string, unknown>;
  /** A declared pipeline of a task verb, and the stages allowed without asking (the default when left out). */
  pipeline?: string; authorize?: string[];
}
export interface StartWorkResponse { work_item: WorkItem; created: boolean }
/** One action's input; an inline answer names an option label (`option`) and/or text (`note`). */
export interface WorkItemActionInput {
  answers?: QuestionSetAnswer[]; option?: string; note?: string; instruction?: string;
  /** Edited gate draft; send it only when the text changed. */
  draft_text?: string;
  /** `waiting.draft.sha256` of the draft shown; a newer draft answers 409. */
  draft_sha256?: string;
}
/** `POST /work-items/{id}/send`: the owner's message to work started from a document (202, the item). */
export interface WorkItemSendRequest { text: string; idempotency_key?: string | null }

export interface WebSocketSessionRecoveredEvent {
  type: 'session_recovered';
  conversation_id?: string;
  session_id: string;
  reason?: string;
}

export interface WebSocketConversationUpdatedEvent {
  type: 'conversation_updated';
  conversation_id?: string;
  agent_id?: string;
  context_type?: string;
  context_data?: Record<string, unknown> | null;
  title?: string;
  has_unread?: boolean;
  has_active_turn?: boolean;
  active_turn_chat_mode?: ChatMode | null;
  active_turn_chat_mode_source?: ChatModeSource | null;
  active_session_status?: string | null;
  active_session_completion_reason?: string | null;
  active_session_updated_at?: string | null;
  pending_notification_types?: string[];
  last_read_at?: string | null;
  last_message_at?: string | null;
  updated_at?: string | null;
  turn_id?: string | null;
  created_conversation_id?: string;
}

export interface WebSocketConversationStateSnapshotEvent {
  type: 'conversation_state_snapshot';
  conversation_id: string;
  state: ConversationStateEnvelope;
}

export interface WebSocketConversationStateDeltaEvent extends ConversationStateDelta {
  type: 'conversation_state_delta';
  conversation_id: string;
}

export interface WebSocketConversationRuntimeSnapshotEvent {
  type: 'conversation_runtime_snapshot';
  conversation_id: string;
  queued_count: number;
  queued_messages: QueuedMessage[];
  has_active_turn?: boolean;
  active_turn_chat_mode?: ChatMode | null;
  active_turn_chat_mode_source?: ChatModeSource | null;
  active_streams: ActiveStreamSnapshot[];
  active_tool_outputs: ActiveToolOutputSnapshot[];
  active_thinking: ActiveThinkingSnapshot[];
  runtime_generation?: string;
  server_time?: string;
  build_id?: string;
  last_generation?: GenerationPerformanceSnapshot | null;
}

export interface WebSocketToolResultEvent {
  type: 'tool_result';
  conversation_id?: string;
  session_id?: string;
  seq?: number;
  turn_id?: string | null;
  call_id: string;
  tool_name: string;
  result: string;
  is_error: boolean;
  duration_ms: number | null;
  timestamp?: string | null;
  attachments?: AttachmentRef[];
  file_diffs?: FileDiff[];
  evaluation?: {
    decision: string;
    reasoning?: string;
    risk?: string;
    path?: string;
    latency_ms?: number;
  };
  tool_output_presentation?: ToolOutputPresentationMetadata;
  output_size?: number;
  truncated?: boolean;
  agent_visible_truncated?: boolean;
  has_full_output?: boolean;
  recovery_call_id?: string | null;
  tool_output_artifact_id?: string | null;
  anchors_available?: boolean;
  anchor_count?: number;
  transport_truncated?: boolean;
}

export interface WebSocketToolResultChunkEvent {
  type: 'tool_result_chunk' | 'tool_output_chunk';
  conversation_id?: string;
  session_id?: string;
  call_id: string;
  tool_name?: string;
  delta?: string;
  content?: string;
  text?: string;
  stream?: 'stdout' | 'stderr' | string | null;
  is_error?: boolean;
  turn_id?: string | null;
  chunk_index?: number | null;
  content_offset?: number | null;
  timestamp?: string | null;
}

export interface WebSocketAssistantThinkingChunkEvent {
  type: 'assistant_thinking_chunk';
  conversation_id?: string;
  session_id?: string;
  message_id: string;
  turn_id?: string | null;
  block_id: string;
  delta: string;
  title?: string | null;
  complete: boolean;
  started_at?: string | null;
  completed_at?: string | null;
  duration_ms?: number | null;
  source?: string | null;
  provider_block_index?: number | null;
}

export interface WebSocketAssistantThinkingBlockEvent {
  type: 'assistant_thinking_block';
  conversation_id?: string;
  session_id?: string;
  /** seq present on replay frames only */
  seq?: number;
  message_id: string;
  turn_id?: string | null;
  block_id: string;
  title?: string | null;
  /** Full content — present on replay frames */
  content?: string;
  complete: boolean;
  started_at?: string | null;
  completed_at?: string | null;
  duration_ms?: number | null;
  source?: string | null;
  provider_block_index?: number | null;
}

export interface WebSocketErrorEvent {
  type: 'error';
  code: string;
  message: string;
  recoverable: boolean;
  error_detail?: string | null;
  detail?: Record<string, unknown> | null;
}

export interface WebSocketPongEvent {
  type: 'pong';
}

export interface WebSocketSystemMessageEvent {
  type: 'system_message';
  conversation_id?: string;
  session_id?: string | null;
  seq?: number;
  notice_id?: string | null;
  kind?: string | null;
  scope?: string | null;
  turn_id?: string | null;
  reason_class?: string | null;
  provider_id?: string | null;
  model?: string | null;
  retry_after_seconds?: number | null;
  provider_retry_after_seconds?: number | null;
  retry_at?: string | null;
  attempt?: number | null;
  max_attempts?: number | null;
  attempts?: number | null;
  attempts_per_cycle?: number | null;
  continuation_attempts?: number | null;
  recoverable?: boolean | null;
  follow_up_conversation_id?: string | null;
  follow_up_session_id?: string | null;
  text: string;
  chat_mode?: ChatMode;
  chat_mode_source?: ChatModeSource;
  command_result?: boolean;
  command?: string | null;
  code?: string | null;
  resolved_agent_profile_id?: string | null;
  executor_id?: string | null;
}

export interface WebSocketNoticeEvent {
  type: 'history_notice';
  conversation_id?: string;
  seq?: number;
  title: string;
  description: string;
  tone?: 'info' | 'warning' | 'error';
}

export interface WebSocketEscalationEvent {
  type: 'escalation';
  conversation_id?: string;
  session_id?: string;
  task_id?: string;
  call_id: string;
  tool_call_id?: string | null;
  tool_name: string | null;
  risk: string | null;
  reasoning: string | null;
  timeout_seconds: number;
  managed_conversation_title?: string | null;
  managed_target_agent_id?: string | null;
  managed_origin_conversation_id?: string | null;
}

export interface WebSocketEscalationResolvedEvent {
  type: 'escalation_resolved';
  conversation_id?: string;
  call_id: string;
  decision: string;
  reason?: string | null;
}

export interface WebSocketSessionCompactedEvent {
  type: 'session_compacted';
  conversation_id: string;
  session_id: string;
  previous_session_id?: string | null;
  message?: string | null;
  command_result?: boolean;
  summary_preview: string;
  method: string;
  turns_compacted: number;
  events_compacted?: number | null;
  trigger?: string;
  reason?: string;
  tokens_before?: number;
  tokens_after?: number;
  prompt_tokens?: number;
  max_context_tokens?: number;
  max_input_tokens?: number;
  available_prompt_tokens?: number;
  compaction_threshold_prompt_tokens?: number;
  previous_usage_percentage?: number | null;
  effective_usage_percentage?: number | null;
  hard_pressure_exceeded?: boolean;
  used_timeout_fallback?: boolean;
  phase?: string | null;
  status?: string | null;
  provider_id?: string | null;
  model_id?: string | null;
  fallback_reason?: string | null;
}

export interface WebSocketRecapAvailableEvent {
  type: 'recap_available';
  conversation_id: string;
}

export interface WebSocketHandoffAvailableEvent {
  type: 'handoff_available';
  conversation_id: string;
}

export interface WebSocketSessionCompactionStartedEvent {
  type: 'session_compaction_started';
  conversation_id: string;
  session_id: string;
  trigger?: string | null;
  reason?: string | null;
  prompt_tokens?: number;
  max_context_tokens?: number;
  max_input_tokens?: number;
  available_prompt_tokens?: number;
  compaction_threshold_prompt_tokens?: number;
  previous_usage_percentage?: number | null;
  effective_usage_percentage?: number | null;
  hard_pressure_exceeded?: boolean;
  used_timeout_fallback?: boolean;
  phase?: string | null;
  status?: string | null;
  provider_id?: string | null;
  model_id?: string | null;
  fallback_reason?: string | null;
}

export interface WebSocketSessionCompactionFinishedEvent {
  type: 'session_compaction_finished';
  conversation_id: string;
  session_id: string;
  trigger?: string | null;
  reason?: string | null;
  status?: string | null;
  fallback_reason?: string | null;
}

export interface WebSocketSessionResetEvent {
  type: 'session_reset';
  conversation_id: string;
  session_id: string;
  previous_session_id: string;
}

export interface WebSocketHistoryRebasedEvent {
  type: 'history_rebased';
  conversation_id: string;
  session_id: string;
  previous_session_id?: string | null;
  operation: 'undo' | 'redo';
  undo_available?: boolean;
  redo_available?: boolean;
  message?: string | null;
}

export interface WebSocketConversationCreatedEvent {
  type: 'conversation_created';
  conversation_id: string;
  old_conversation_id: string;
}

export interface WebSocketUserMessageEvent {
  type: 'user_message';
  conversation_id?: string;
  session_id?: string;
  message_id?: string | null;
  event_id?: string | null;
  timestamp?: string | null;
  seq?: number | null;
  turn_id?: string | null;
  content: string;
  attachments?: AttachmentRef[];
  queue_id?: string | null;
  client_message_id?: string | null;
  chat_mode?: ChatMode;
  chat_mode_source?: ChatModeSource;
}

export interface WebSocketMcpOAuthStatusChangedEvent {
  type: 'mcp_oauth_status_changed';
  server_id: string;
  status: Record<string, unknown>;
}

/**
 * Canonical sidebar row sent to owner connections after sidebar-visible
 * lifecycle or metadata changes.
 */
export interface WebSocketSidebarConversationUpsertEvent {
  type: 'sidebar_conversation_upsert';
  conversation_id: string;
  revision?: string;
  conversation?: Conversation;
  completed_reply?: { message_id: string; preview: string } | null;
}

export interface WebSocketSidebarConversationRemovedEvent {
  type: 'sidebar_conversation_removed';
  conversation_id: string;
}

export type CognisWebSocketEvent =
  | { type: 'document_changed'; view_id: string; lineage_id: string; head_id: string | null; heads: Record<string, string | null>; unavailable?: boolean; action_runs_changed?: boolean; comments_changed?: boolean }
  | { type: 'project_changed'; view_id: string; parts: SharedProjectPart[]; chat_id: string | null; task_id: string | null; unavailable: boolean }
  | WebSocketExecutorMonitorEvent
  | { type: 'inbox_changed' }
  | { type: 'preferences_changed' }
  | { type: 'dock_open_items_changed' }
  | ({ type: 'recording_updated' } & RecordingUpdatedEvent)
  | WebSocketAuthenticatedEvent
  | WebSocketChunkEvent
  | WebSocketAssistantStreamSnapshotEvent
  | WebSocketChunkGapEvent
  | WebSocketTurnStartedEvent
  | WebSocketTurnSettledEvent
  | WebSocketMessageCompleteEvent
  | WebSocketToolCallEvent
  | WebSocketToolProgressEvent
  | WebSocketToolResultEvent
  | WebSocketToolResultChunkEvent
  | WebSocketAssistantThinkingChunkEvent
  | WebSocketAssistantThinkingBlockEvent
  | WebSocketConversationUpdatedEvent
  | WebSocketConversationStateSnapshotEvent
  | WebSocketConversationStateDeltaEvent
  | WebSocketConversationRuntimeSnapshotEvent
  | WebSocketDelegationStartedEvent
  | WebSocketDelegationProgressEvent
  | WebSocketDelegationCompletedEvent
  | WebSocketDelegationFailedEvent
  | WebSocketWorkflowComposedEvent
  | WebSocketWorkflowStepStartedEvent
  | WebSocketWorkflowStepCompletedEvent
  | WebSocketWorkflowGateEvent
  | WebSocketWorkflowQuestionEvent
  | WebSocketWorkflowGateResolvedEvent
  | WebSocketWorkflowQuestionResolvedEvent
  | WebSocketAuthChallengeEvent
  | WebSocketAuthChallengeResolvedEvent
  | WebSocketCredentialRequestEvent
  | WebSocketCredentialRequestResolvedEvent
  | WebSocketWorkflowCompletedEvent
  | WebSocketWorkflowFailedEvent
  | WebSocketWorkflowCancelledEvent
  | WebSocketTaskPausedEvent
  | WebSocketSystemMessageEvent
  | WebSocketNoticeEvent
  | WebSocketEscalationEvent
  | WebSocketEscalationResolvedEvent
  | WebSocketSessionCompactionStartedEvent
  | WebSocketSessionCompactionFinishedEvent
  | WebSocketSessionCompactedEvent
  | WebSocketRecapAvailableEvent
  | WebSocketHandoffAvailableEvent
  | WebSocketSessionResetEvent
  | WebSocketHistoryRebasedEvent
  | WebSocketConversationCreatedEvent
  | WebSocketUserMessageEvent
  | WebSocketMcpOAuthStatusChangedEvent
  | WebSocketQueuedEvent
  | WebSocketQueuedMessagesUpdatedEvent
  | WebSocketReconnectedEvent
  | WebSocketScopeInvalidatedEvent
  | WebSocketWorkInvalidatedEvent
  | WebSocketSessionRecoveredEvent
  | WebSocketTtsSentenceReadyEvent
  | WebSocketSidebarConversationUpsertEvent
  | WebSocketSidebarConversationRemovedEvent
  | import('$lib/side-threads/types').SideThreadUpdatedEvent
  | import('$lib/side-threads/types').SideThreadDeltaEvent
  | WebSocketErrorEvent
  | WebSocketPongEvent;

export type NoticeSeverity = 'info' | 'warning' | 'critical';

/** Content-free references a system notice is about (cognis/core/inbox.py NoticeSubject). */
export interface NoticeSubject {
  agent_id?: string | null;
  task_id?: string | null;
  conversation_id?: string | null;
  schedule_id?: string | null;
  package_id?: string | null;
  configuration_id?: string | null;
  executor_id?: string | null;
  provider_id?: string | null;
  route?: string | null;
  model?: string | null;
  capability?: string | null;
  hook?: string | null;
  check_id?: string | null;
  tool_name?: string | null;
  rule_id?: string | null;
  code?: string | null;
}

export interface InboxItem {
  notification_id: string;
  kind: string;
  title: string;
  body: string;
  href: string;
  created_at: string;
  read_at: string | null;
  /** System notices only; other entries leave these empty. */
  severity?: NoticeSeverity | null;
  subject?: NoticeSubject | null;
  resolved_at?: string | null;
  occurrence?: number;
  /** POST /api/v1/inbox/{id}/fix sends it to the main assistant. */
  fix_available?: boolean;
}

/** POST /api/v1/inbox/{id}/fix; GET takes the occurrence as a query parameter. */
export interface NoticeFixRequest {
  body: string;
  /** The occurrence the person was shown; a newer one is refused with 409 notice_changed. */
  occurrence: number;
}

export type SetupStep = 'models' | 'executor' | 'assistant' | 'starters' | 'chat';

export interface SetupState {
  version: 1;
  status: 'pending' | 'in_progress' | 'completed' | 'dismissed';
  run_id: string | null;
  current_step: SetupStep | null;
  agent_id: string | null;
  /** null until the person chose. */
  starters: string[] | null;
  timezone: string | null;
  language: string | null;
  kickoff_conversation_id: string | null;
  completed_at: string | null;
}

export interface SetupAction {
  action: 'start' | 'step' | 'update' | 'complete' | 'dismiss';
  step?: SetupStep | null;
  agent_id?: string | null;
  starters?: string[] | null;
  timezone?: string | null;
  language?: string | null;
}

export interface MainAssistant {
  agent_id: string;
  name: string;
}

export interface StarterPackage {
  package_id: string;
  name: string;
}

export interface StarterOption {
  starter_id: string;
  title: string;
  summary: string;
  apps: StarterPackage[];
  integrations: StarterPackage[];
  default: boolean;
}

export interface SetupView {
  state: SetupState;
  main_assistant: MainAssistant | null;
  starters: StarterOption[];
}

/** POST /api/v1/setup/chat */
export interface SetupChat {
  conversation_id: string;
}

export interface DoctorCheck {
  check_id: string;
  group: 'services' | 'executors' | 'models' | 'memory' | 'apps';
  label: string;
  status: 'passed' | 'failed' | 'skipped' | 'needs_update';
  /** A stable reason from a closed list (cognis/core/doctor.py DoctorCode). */
  code?: string | null;
  latency_ms?: number | null;
  /** An executor's browser check: its driver and the driver's installed version (dotted number). */
  driver?: 'playwright' | 'patchright' | null;
  driver_version?: string | null;
  /** The model that answered a grade's check. */
  model?: string | null;
  provider_id?: string | null;
  subject?: NoticeSubject;
  /** Only in GET /api/v1/doctor (checked against the reader's role); POST /doctor/run leaves it null. */
  notification_id?: string | null;
}

export interface DoctorReport {
  run_id: string;
  status: 'passed' | 'failed';
  started_at: string;
  finished_at: string | null;
  checks: DoctorCheck[];
}

export interface InboxPage {
  items: InboxItem[];
  unread_count: number;
  next_cursor: string | null;
}

// ---------------------------------------------------------------------------
// People and shares of other Cognis instances. Mirrors cognis/core/federation
// (docs/specs/08-federation.md, sections 8 and 13).
// ---------------------------------------------------------------------------

/** A person on another instance. Name and bio are their own words: show `instance` with them. */
export interface RemotePerson {
  /** Names the person in calls that share something. */
  target_ref: string;
  handle: string;
  display_name: string;
  instance: string;
  /** `@name@domain` on the person's own domain, which confirmed it. Never show it without `instance`. */
  short_handle: string | null;
  bio: string | null;
  avatar_url: string | null;
}

/** `lookup` is null when no instance was asked, because the query was not a complete handle. */
export interface RemotePeopleResult {
  people: RemotePerson[];
  lookup: 'found' | 'not_found' | 'unreachable' | null;
  /** The query is the short handle of this person here, who is no remote person. */
  local_username: string | null;
}

export type IncomingItemKind = 'document' | 'channel' | 'agent' | 'project';
export type IncomingItemStatus = 'pending' | 'accepted' | 'declined' | 'revoked' | 'ended';

/** Something that a person on another instance shared with, or started toward, this person. */
export interface IncomingItem {
  item_id: string;
  kind: IncomingItemKind;
  title: string;
  status: IncomingItemStatus;
  /** False while the owner's instance cannot be used. Access may come back. */
  available: boolean;
  owner: RemotePerson;
  capabilities: string[];
  local_conversation_id: string | null;
  /** This person's own bookmark. Its owner does not know about it. */
  starred: boolean;
  /** Whether this person let the document's custom views run where the browser cannot contain them. */
  custom_views_allowed: boolean;
  /** What a new chat with an accepted agent takes as its agent. */
  agent_id: string | null;
  created_at: string;
  updated_at: string;
}

export type SharedProjectPart = 'project' | 'documents' | 'chats' | 'tasks';

/** A project of another instance that the person takes part in, as far as this one knows it. */
export interface SharedProject {
  /** The ID of the share. Its page here is `/projects/{project_id}`, like that of a project here. */
  project_id: string;
  name: string;
  instance: string;
  owner: RemotePerson;
  role: 'member' | 'viewer';
  /** False while the other instance cannot be used from here. */
  available: boolean;
  updated_at: string;
}

export interface SharedProjectPerson {
  /** Empty for somebody without an account there. */
  handle: string;
  name: string;
  role: ProjectRole | null;
}

export interface SharedProjectAgent {
  /** What a new chat takes as its agent. */
  agent_id: string;
  name: string;
  description: string | null;
  avatar_url: string | null;
  owner: SharedProjectPerson;
}

export interface SharedProjectDetail extends SharedProject {
  description: string | null;
  avatar_url: string | null;
  people: SharedProjectPerson[];
  agents: SharedProjectAgent[];
}

export interface SharedProjectDocument {
  /** Opens it like a document that was shared alone. */
  item_id: string;
  content_ref: string;
  kind: 'deliverable' | 'file';
  title: string;
  format: string;
  size_bytes: number | null;
  revision: number;
  capabilities: string[];
  updated_at: string;
}

export interface SharedProjectChat {
  chat_id: string;
  title: string;
  author: SharedProjectPerson;
  agent_name: string;
  visibility: ResourceVisibility;
  is_mine: boolean;
  /** Set for the person's own chat: it is on this instance under this ID. */
  conversation_id: string | null;
  has_unread: boolean;
  created_at: string;
  last_message_at: string | null;
}

export interface SharedProjectMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  created_at: string | null;
  files: { item_id: string | null; title: string }[];
}

export interface SharedProjectChatView {
  chat: SharedProjectChat;
  messages: SharedProjectMessage[];
  older_cursor: string | null;
}

export interface SharedProjectTask {
  task_id: string;
  title: string;
  status: string;
  author: SharedProjectPerson;
  agent_name: string | null;
  summary: string | null;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export interface SharedProjectTaskView {
  task: SharedProjectTask;
  description: string | null;
  documents: SharedProjectDocument[];
}

export interface SharedProjectPage<T> {
  items: T[];
  next_cursor: string | null;
}

export interface IncomingItemPage {
  items: IncomingItem[];
  pending_count: number;
  next_cursor: string | null;
}

/** `person` is null when everybody on `instance` is blocked. */
export interface FederationBlock {
  block_id: string;
  person: RemotePerson | null;
  instance: string;
  created_at: string;
}

export interface WebSocketTtsSentenceReadyEvent {
  type: 'tts_sentence_ready';
  conversation_id: string;
  message_id: string;
  sentence_index: number;
  text: string;
}

// ---------------------------------------------------------------------------
// Packages and Apps. Mirrors cognis/api/package_models.py (docs/specs/packages.md).
// ---------------------------------------------------------------------------

export type PackageConfigurationStatus = 'active' | 'needs_attention' | 'removed';
export type PackageHealthStatus = 'ok' | 'warning' | 'error';
export type PackageHealthSeverity = 'warning' | 'error';
export type PackageHealthCode =
  | 'apply_failed' | 'resource_missing' | 'schedule_disabled' | 'task_failed' | 'task_waiting' | 'needs_owner_approval' | 'data_stale'
  | 'profile_missing' | 'hook_off' | 'grade_unavailable'
  | 'integration_check_failed' | 'integration_needs_authorization' | 'integration_unchecked'
  | 'requirement_missing' | 'requirement_unhealthy';
export type PackagePlanStatus =
  | 'pending' | 'applying' | 'applied' | 'failed' | 'stale' | 'interrupted' | 'discarded' | 'expired';
export type PackagePlanAction = 'configure' | 'adopt' | 'remove';
export type PackageOperationAction = 'create' | 'update' | 'delete' | 'adopt' | 'kept' | 'noop' | 'trash';
export type PackageOperationRisk = 'deletes' | 'runs_code' | 'grants_access';
export type PackageOperationStatus = 'running' | 'done' | 'failed';

export interface PackageAppInfo {
  /** An icon from the icon set (`name`) or a package asset (`asset`). */
  icon: { name?: string | null; asset?: string | null };
  accent: string;
  category: string;
  /** Resource key of the document the app opens. */
  entry: string;
}

export type PackageKind = 'integration' | 'app' | 'skill';

export interface PackageSummary {
  id: string;
  name: string;
  summary: string;
  version: string;
  /** What the package is: an integration (a connection), an app, else skills only. */
  kind: PackageKind;
  app: PackageAppInfo | null;
  skills: string[];
  /** The caller's configurations of the package. */
  configuration_count: number;
  /** An agent template: its setup makes one agent. */
  template: boolean;
}

export type PackageSchemaType = 'object' | 'array' | 'string' | 'integer' | 'number' | 'boolean' | 'null';

/** The config schema subset of the contract, with the Cognis `x-cognis*` extensions. */
export interface PackageConfigSchema {
  'x-cognis-readers'?: Record<string, {builtin?:string; requires?:string; mcp_tool?:string; server?:string; package?:string; urls?:string}>;
  type?: PackageSchemaType | PackageSchemaType[];
  title?: string;
  description?: string;
  default?: unknown;
  enum?: Array<string | number | boolean>;
  properties?: Record<string, PackageConfigSchema>;
  required?: string[];
  additionalProperties?: boolean;
  items?: PackageConfigSchema;
  minItems?: number;
  maxLength?: number;
  pattern?: string;
  'x-cognis'?: 'agent' | 'agent_profile' | 'executor' | 'artifact' | 'timezone' | 'project' | 'credential' | 'cron' | 'integration';
  /** For an integration field: the capability of the app's requirement it fills. */
  'x-cognis-capability'?: string;
  'x-cognis-filter'?: { mime_type?: string };
  'x-cognis-agent'?: boolean;
  'x-cognis-create-only'?: boolean;
  /** For an agent_profile field: the agent field next to it. */
  'x-cognis-profile-of'?: string;
}

export interface PackageAdoptInput {
  title: string;
  'x-cognis': NonNullable<PackageConfigSchema['x-cognis']>;
  'x-cognis-filter': { mime_type?: string } | null;
}

export interface PackageResourceOverview {
  key: string;
  kind: string;
  title: string;
  repeated: boolean;
  conditional: boolean;
}

export interface PackageDetail extends PackageSummary {
  /** README Markdown; empty when the package has none. */
  description: string;
  config_schema: PackageConfigSchema;
  /** The setup brief that seeds "Continue with agent". */
  agent_brief: string | null;
  /** Adopt inputs by name; null when the package cannot adopt. */
  adopt_inputs: Record<string, PackageAdoptInput> | null;
  resources: PackageResourceOverview[];
  /** Plain-language lines on what applying the package can do. */
  permissions: string[];
  configurations: PackageConfigurationSummary[];
  /** An integration: the OAuth client to create for this instance. */
  sign_in?: PackageSignIn | null;
  /** An app's requirements: the person's integrations that can serve each one. */
  integration_choices?: Record<string, PackageIntegrationChoice[]>;
}

/** One of the person's integration setups an app can use. */
export interface PackageIntegrationChoice {
  configuration_id: string;
  title: string;
}

/** How a person's own OAuth client returns to this instance after consent. */
export interface PackageSignIn {
  mode: 'controller_public' | 'loopback_manual';
  client_type: 'web' | 'desktop';
  /** The redirect URI to enter in the client (web clients). */
  redirect_uri: string;
}

/** The document an app tile opens. */
export interface PackageEntryRef {
  kind: 'deliverable';
  id: string;
  title: string | null;
}

/** The app a chat link names: what its chip shows. */
export interface AppLinkTarget {
  configuration_id: string;
  package_id: string;
  title: string;
  app: PackageAppInfo | null;
  icon_url: string | null;
  entry: PackageEntryRef | null;
}

/** The current revision of a linked document the reader may open. */
export interface LinkPreviewDocument {
  kind: 'deliverable' | 'artifact';
  id: string;
  lineage_id: string;
  title: string;
  format: string;
  icon: DeliverableIcon | null;
}

export type LinkPreviewObjectKind = 'conversation' | 'managed_conversation' | 'session' | 'task' | 'schedule'
  | 'project' | 'step_run' | 'workflow' | 'draft';

/** A linked conversation, task, schedule or other object the reader may open. */
export interface LinkPreviewObject {
  kind: LinkPreviewObjectKind;
  id: string;
  title: string;
  /** The object's own state word (`running`, `failed`, `paused`); null when it is unremarkable. */
  status: string | null;
  agent: { agent_id: string; name: string; avatar_url: string | null } | null;
  /** What a step run belongs to. */
  parent_title: string | null;
  next_run_at: string | null;
  timezone: string | null;
  /** A conversation's topic icon (`lucide:<name>`), if it has one. */
  icon: string | null;
  /** The conversation is an agent's main chat, which has no topic. */
  agent_main_chat: boolean;
}

/** What one Cognis link or bare ID in a message shows; unavailable for unknown, deleted and unreadable targets. */
export interface LinkPreviewItem {
  link: string;
  available: boolean;
  kind: 'app' | 'document' | LinkPreviewObjectKind | null;
  /** Null for an available target with no page of its own (an agent's private draft). */
  open_href: string | null;
  app: AppLinkTarget | null;
  document: LinkPreviewDocument | null;
  object?: LinkPreviewObject | null;
}

export interface PackageConfigurationSummary {
  id: string;
  package_id: string;
  package_name: string;
  package_version: string;
  title: string;
  status: PackageConfigurationStatus;
  status_detail: string | null;
  app: PackageAppInfo | null;
  /** The store icon of the pinned release; null when it has none. */
  icon_url: string | null;
  entry: PackageEntryRef | null;
  /** How many items need the owner; null when the package reports none. */
  badge: number | null;
  /** The app's own one-line status for the dashboard; none (or missing on older backends) when it has no fresh line. */
  status_line?: PackageStatusLine | null;
  updated_at: string;
  /** The worst severity of the configuration's health issues, or ok. */
  health_status: PackageHealthStatus;
  health_issue_count: number;
  needs_owner_approval: boolean;
  /** The project of a project app (null for a personal one), its owner, and whether the caller may change it. */
  project_id: string | null;
  owner_email: string;
  /** The owner's name as people know them; null for an account without one. */
  owner_name: string | null;
  can_manage: boolean;
}

/** An app the share sheet offers: its entry document opens with the intake action prefilled. */
export interface ShareTarget {
  configuration_id: string;
  title: string;
  icon_url: string | null;
  app: PackageAppInfo | null;
  /** The entry document's lineage. */
  entry_id: string;
  action: string;
  action_label: string;
}

export interface PackageStatusLine {
  text: string;
  tone: 'neutral' | 'attention';
  updated_at: string;
}

export type StoreCategoryId =
  | 'productivity' | 'home' | 'family' | 'money' | 'health' | 'work' | 'developer' | 'fun';

export interface StoreCategory {
  id: StoreCategoryId;
  label: string;
}

export interface StorePublisher {
  id: string;
  name: string;
  verified: boolean;
  avatar_url: string | null;
  github_url: string | null;
  bio: string | null;
}

export interface StoreListing {
  package_id: string;
  name: string;
  tagline: string;
  category: StoreCategoryId;
  keywords: string[];
  kind: PackageKind;
  publisher: StorePublisher;
  icon_url: string;
  banner_url: string | null;
  /** The app's accent name from its manifest; null for a skill and for a Cognis Store listing. */
  accent: string | null;
  source: 'bundled' | 'instance' | 'store' | 'federated';
  latest_version: string;
  installed_version: string | null;
  update_available: boolean;
  configuration_count: number;
  health_status: PackageHealthStatus | null;
  /** The projects the caller can see that the package was made available to (instance packages). */
  available_for: string[];
  /** Why the shown version cannot be installed on this Cognis. */
  install_blocked: StoreInstallBlocked | null;
  /** The Cognis version the shown Cognis Store version needs. */
  requires_cognis: string | null;
  /** For a package that ships with Cognis: the newer version a later Cognis brings. */
  comes_with: StoreComesWith | null;
  /** For a package from another Cognis instance: where it comes from. */
  remote: StoreRemoteSource | null;
}

/** The last two are for packages of other instances: it does not answer, or its release breaks a rule of this Cognis. */
export type StoreInstallBlocked = 'requires_cognis' | 'instance_unreachable' | 'not_usable';

export interface StoreRemoteSource {
  /** The other instance's host. */
  instance: string;
  /** `@username@host` on that instance. */
  publisher_handle: string;
  /** Whether the instance offers the package now, as far as this one knows. */
  offered: boolean;
}

/** A trusted Cognis instance whose offer the Store shows. */
export interface StoreInstance {
  instance: string;
  /** `unreachable`: its listings are what it offered before. `loading`: it is asked for the first time. */
  status: 'ok' | 'unreachable' | 'loading';
  /** It is being asked at this moment, so the catalog may change soon. */
  asking: boolean;
}

export interface StoreComesWith {
  version: string;
  /** The Cognis version that brings it, or null when the store does not say. */
  requires_cognis: string | null;
}

export interface StoreCatalog {
  categories: StoreCategory[];
  featured: StoreListing | null;
  listings: StoreListing[];
  /** Whether Cognis Store listings could be read; bundled and instance listings are there either way. */
  store_status: 'ok' | 'disabled' | 'unreachable';
  /** Package IDs of the New on Cognis Store row, newest first. */
  new_on_store: string[];
  /** Package IDs of the rotating New on Cognis Store hero, in order; never a package that comes with Cognis. */
  heroes: string[];
  /** The other instances whose offers are shown; empty while this one does not federate or trusts none. */
  instances: StoreInstance[];
}

export interface StoreScreenshot {
  url: string;
  caption: string;
}

export interface StoreVersion {
  version: string;
  released_at: string | null;
  notes_md: string;
  capabilities: StoreCapability[];
  /** This version declares a capability the next lower listed version does not: people who got that one must OK the update. */
  capabilities_grew: boolean;
  withdrawn: boolean;
  /** The release runs its own programs. Becoming executable needs the person's OK even when no capability row changes. */
  executable: boolean;
  /** The archive digest Get sends back to bind what was shown (null for bundled). */
  release_digest: string | null;
  install_blocked: 'requires_cognis' | null;
  requires_cognis: string | null;
}

export type StoreCapabilityCode =
  | 'creates_schedules' | 'runs_agents' | 'writes_data' | 'creates_documents'
  | 'grants_access' | 'runs_program_tools' | 'uses_tools' | 'network' | 'credentials'
  | 'creates_agents';

export interface StoreCapability {
  code: StoreCapabilityCode;
  label: string;
  /** Plain-language items for people. */
  detail: string[];
  /** Raw identifiers (tool IDs, hosts, credential names), shown only in a collapsed disclosure. */
  technical: string[];
}

export interface StoreInformation {
  size_bytes: number | null;
  license: string;
  requires_cognis: string | null;
  homepage: string | null;
  support: string | null;
  source_code: string | null;
  publisher_name: string;
  source_label: string;
  /** Language tags the package comes in, default first when known; empty when it does not say. */
  languages: string[];
}

export interface StoreResource {
  key: string;
  kind: string;
  title: string;
}

export type StoreAudienceType = 'user' | 'project' | 'instance';
export type StoreVisibility = 'private' | 'projects' | 'people' | 'everyone';

/** Who a package is installed for. `id` is the project ID for `project`, null otherwise. */
export interface StoreAudienceRef {
  type: StoreAudienceType;
  id: string | null;
}

/** One capability an update adds: a whole new one, or new plain-language items of one the audience already has. */
export interface StoreGrowthItem {
  code: StoreCapabilityCode;
  new_capability: boolean;
  /** Empty when only a technical detail changed that the words do not tell apart. */
  items: string[];
}

/** What moving an audience to its next release adds, by the rule that decides whether it needs the person's OK. */
export interface StoreUpdatePreview {
  to_version: string;
  needs_ok: boolean;
  becomes_executable: boolean;
  /** Empty when the release the audience has is not one the caller can see. */
  items: StoreGrowthItem[];
}

export interface StoreAudience {
  audience: StoreAudienceRef;
  label: string;
  version: string;
  pending_version: string | null;
  can_manage: boolean;
  /** For an audience the caller manages that has a release to move to: the waiting one, else the newest. */
  update: StoreUpdatePreview | null;
}

/** The caller's own record of getting an instance package. */
export interface StoreGot {
  version: string;
  pending_version: string | null;
}

export interface StorePublisherVisibility {
  visibility: StoreVisibility;
  targets: string[];
  /** For `people`: each target's username, by email. */
  target_usernames?: Record<string, string>;
}

export interface StoreProduct extends StoreListing {
  description_md: string;
  screenshots: StoreScreenshot[];
  versions: StoreVersion[];
  capabilities: StoreCapability[];
  information: StoreInformation;
  resources: StoreResource[];
  configurations: PackageConfigurationSummary[];
  /** The release's code can run (program tools): getting it is a trust decision. Always false for bundled packages. */
  executable: boolean;
  /** Instance packages: the caller's own got record. */
  got: StoreGot | null;
  /** The audiences the caller can see (their own, projects they can view, everyone). */
  audiences: StoreAudience[];
  /** The audiences the caller may install the shown version for; empty for viewers. */
  can_install: StoreAudienceRef[];
  publisher_can_manage: boolean;
  /** Set for the publisher only. */
  publisher_visibility: StorePublisherVisibility | null;
  /** For the publisher: whether the app is offered to trusted instances. Null when it is not theirs or Cognis does not federate. */
  offered_to_instances: boolean | null;
}

export interface ValidationIssue {
  path: string;
  message: string;
}

export interface ValidationReport {
  ok: boolean;
  errors: ValidationIssue[];
  warnings: ValidationIssue[];
  package_id: string | null;
  version: string | null;
  release_digest: string;
  executable: boolean;
  capabilities: StoreCapability[];
}

export interface StorePublishRequest {
  archive_artifact_id: string;
  visibility: StoreVisibility;
  targets?: string[];
  validate_only?: boolean;
}

/** `listing` is null when only validating. */
export interface StorePublishResult {
  report: ValidationReport;
  listing: StoreListing | null;
}

export interface StoreVisibilityRequest {
  visibility: StoreVisibility;
  targets?: string[];
  /** Omit to change every unwithdrawn release. */
  version?: string | null;
}

/** Requests: `id` is required for `project` and omitted otherwise. */
export type StoreAudienceRequest =
  | { type: 'user' | 'instance'; id?: null }
  | { type: 'project'; id: string };

export interface StoreInstallRequest {
  version: string;
  audience: StoreAudienceRequest;
  /** The release the person was shown; a different one is 409 pending_changed. */
  release_digest?: string | null;
}

/** An audience whose waiting update the person reviewed, and the release it started from. */
export interface StoreExpectedAudience {
  audience: StoreAudienceRef;
  from_version: string;
}

export interface StoreUpdateRequest {
  version: string;
  /** OK the update waiting for the caller's OK on exactly this version. */
  accept?: boolean;
  /** Required with `accept`: the audiences that were reviewed. The accept is refused unless they are exactly the ones waiting. */
  expected?: StoreExpectedAudience[];
}

export interface StoreRemoveRequest {
  audience: StoreAudienceRequest;
}

export interface StoreExportResult {
  artifact_id: string;
}

export interface StoreAudienceChange {
  audience: StoreAudienceRef;
  version: string;
  pending_version: string | null;
  outcome: 'updated' | 'pending' | 'accepted' | 'unchanged';
}

export interface StoreUpdateResult {
  package_id: string;
  version: string;
  changes: StoreAudienceChange[];
}

/** One thing wrong with a configuration, computed when it is read. */
export interface PackageHealthIssue {
  severity: PackageHealthSeverity;
  code: PackageHealthCode;
  /** The resource's live name (as in `resources`), or the configuration's title. */
  title: string;
  /** Fixed text, safe to show. */
  message: string;
  resource_key: string | null;
  schedule_id: string | null;
  task_id: string | null;
}

export interface PackageHealth {
  status: PackageHealthStatus;
  /** Errors first. */
  issues: PackageHealthIssue[];
}

export interface PackageLedgerResource {
  key: string;
  kind: string;
  resource_id: string;
  /** The live name (workflow, schedule, document), the agent of a grant, else the package's title, else the key. */
  title: string;
}

/** The result of one system check of an integration setup, just run. */
export interface PackageCheckOutcome {
  key: string;
  /** null: the checked account runs on another controller, which judges it. */
  status: 'ok' | 'failed' | 'needs_authorization' | null;
  /** A fixed code, never an upstream error message. */
  error_code: string | null;
  duration_ms: number;
}

export interface PackageConfigurationDetail extends PackageConfigurationSummary {
  config: Record<string, unknown>;
  resources: PackageLedgerResource[];
  created_at: string;
  health: PackageHealth;
}

export interface PackageDiffEntry {
  /** JSON pointer into the resource, for example `/cron_expr`. */
  path: string;
  from: unknown;
  to: unknown;
}

export interface PackagePlanOperation {
  index: number;
  resource_key: string;
  kind: string;
  action: PackageOperationAction;
  resource_id: string | null;
  title: string;
  summary: string;
  /** Typed values; `{"$new": …}` placeholders stand for IDs created at apply. */
  payload: Record<string, unknown>;
  diff: PackageDiffEntry[] | null;
  risk: PackageOperationRisk | null;
  /** A machine code: `unselected`, `changed_locally`, `detached`, `in_use`, `gone`, `repair_provenance`, `created`, `upgraded`, `observed`, `in_place` (an existing object adopted as it is). */
  detail: string | null;
}

export interface PackageOperationResult {
  index: number;
  status: PackageOperationStatus;
  resource_id: string | null;
  detail: string | null;
  /** A stable code (`sql_commit_failed`, `head_moved`, `changed_since_review`, …) for `error`, which the package wrote. */
  error_code: string | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface PackagePlan {
  plan_id: string;
  package_id: string;
  package_version: string;
  configuration_id: string | null;
  project_id: string | null;
  action: PackagePlanAction;
  config: Record<string, unknown>;
  operations: PackagePlanOperation[];
  plan_hash: string;
  status: PackagePlanStatus;
  created_by_agent_id: string | null;
  /** The agent that applied the plan; null when the person applied it. */
  applied_by_agent_id: string | null;
  created_at: string;
  expires_at: string;
  warnings: string[];
  /** What apply did, by operation index; empty until the plan is applied. */
  operation_results: PackageOperationResult[];
}

/** Applying answers 200 with the final status, also when an operation failed. */
export interface PackagePlanResult {
  plan_id: string;
  status: PackagePlanStatus;
  configuration_id: string | null;
  applied_by_agent_id: string | null;
  operation_results: PackageOperationResult[];
}

export type PackageAdoptedKind = 'rich_document' | 'data_artifact' | 'workflow' | 'schedule';

/** One of the person's objects an app made from a document adopts as it is, may adopt, or leaves out. */
export interface PackageAppObject {
  kind: PackageAdoptedKind;
  id: string;
  title: string;
  /** Why it belongs to the app, or why it stays out. */
  reason: string;
}

/** Make an app from one of the person's Rich documents; `include` adds offered writers, `exclude` drops found ones. */
export interface PackageMakeAppRequest {
  document_id: string;
  include?: string[];
  exclude?: string[];
  /** The app's icon instead of the document's: a picture (img_/art_) or a Lucide name. */
  icon?: string | null;
}

/** What making an app from a document adopts; nothing is written to preview it. */
export interface PackageMakeAppPreview {
  document_id: string;
  name: string;
  package_id: string;
  version: string;
  project_id: string | null;
  /** The app the document already is; making it again gives a new version. */
  configuration_id: string | null;
  summary: string;
  adopts: PackageAppObject[];
  /** Workflows and schedules that only mention the data: left out unless included. */
  optional: PackageAppObject[];
  left_out: PackageAppObject[];
}

export interface PackageMakeAppResult extends PackageMakeAppPreview {
  source_artifact_id: string;
  plan: PackagePlan;
}

/** Release the next version of one of the person's own apps: an archive, or files over its source. */
export interface PackageReleaseRequest {
  package_id: string;
  source_artifact_id?: string | null;
  files?: Record<string, string | null> | null;
  version?: string | null;
}

export interface PackageReleasePlan {
  configuration_id: string;
  plan: PackagePlan | null;
  error: string | null;
  message: string | null;
}

/** A released version and one plan per setup; none is applied. */
export interface PackageReleaseResult {
  package_id: string;
  version: string;
  release_digest: string;
  source_artifact_id: string;
  waiting_for_ok: boolean;
  plans: PackageReleasePlan[];
}

export interface PackagePlanRequest {
  package_id: string;
  configuration_id?: string;
  /** Create a new setup (configure or adopt) in this project; needs role member. */
  project_id?: string;
  action: PackagePlanAction;
  config?: Record<string, unknown>;
  /** Adopt inputs by name, plus `select` (slot to schedule id) after `adopt_ambiguous`. */
  adopt?: { select?: Record<string, string> } & Record<string, string | Record<string, string> | undefined>;
  /** Remove only: also move the app's documents, data and pictures to Trash. */
  trash_data?: boolean;
}

/** A schedule that could fill an adopt slot (`details.candidates` of `adopt_ambiguous`). */
export interface PackageAdoptCandidate {
  schedule_id: string;
  name: string;
  workflow_id: string | null;
  agent_id: string | null;
  schedule_type: string;
  cron_expr: string | null;
  timezone: string | null;
  enabled: boolean;
  created_at: string | null;
}
