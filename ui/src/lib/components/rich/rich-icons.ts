// The named icons a Rich block may show: the UI's vendored Lucide set, never arbitrary markup.
// Mirrors RICH_ICON_SYMBOLS in packages/common/src/cognis/rendering/rich_visuals.py.
import {
  Activity, AlertTriangle, ArrowUpRight, Calendar, Check, Clock, ExternalLink, Image, Info, MapPin, Network, TrendingDown,
  TrendingUp, Users,
} from 'lucide-svelte';
import Flower2 from 'lucide-svelte/icons/flower-2';
import Scale from 'lucide-svelte/icons/scale';
import Handshake from 'lucide-svelte/icons/handshake';
import Hourglass from 'lucide-svelte/icons/hourglass';
import Bell from 'lucide-svelte/icons/bell';
import Flag from 'lucide-svelte/icons/flag';
import Eye from 'lucide-svelte/icons/eye';
import GitPullRequest from 'lucide-svelte/icons/git-pull-request';
import GitPullRequestDraft from 'lucide-svelte/icons/git-pull-request-draft';
import GitPullRequestClosed from 'lucide-svelte/icons/git-pull-request-closed';
import GitMerge from 'lucide-svelte/icons/git-merge';
import CircleDot from 'lucide-svelte/icons/circle-dot';
import CircleCheck from 'lucide-svelte/icons/circle-check';
import Rocket from 'lucide-svelte/icons/rocket';
import MessageCircle from 'lucide-svelte/icons/message-circle';
import Mail from 'lucide-svelte/icons/mail';
import FileText from 'lucide-svelte/icons/file-text';

export const namedIcons: Record<string, typeof Activity> = {
  activity: Activity,
  alert: AlertTriangle,
  calendar: Calendar,
  check: Check,
  clock: Clock,
  external: ExternalLink,
  info: Info,
  trend_down: TrendingDown,
  trend_up: TrendingUp,
  arrow_up_right: ArrowUpRight,
  people: Users,
  image: Image,
  place: MapPin,
  tree: Network,
  flower: Flower2,
  scale: Scale,
  handshake: Handshake,
  hourglass: Hourglass,
  bell: Bell,
  flag: Flag,
  eye: Eye,
  pull_request: GitPullRequest,
  pull_request_draft: GitPullRequestDraft,
  pull_request_closed: GitPullRequestClosed,
  merge: GitMerge,
  issue: CircleDot,
  issue_closed: CircleCheck,
  deploy: Rocket,
  message: MessageCircle,
  mail: Mail,
  note: FileText,
};

/** The icon for an authored name (case, hyphens and spaces do not matter), or undefined. */
export const namedIcon = (value: unknown) => {
  if (typeof value !== 'string') return undefined;
  const name = value.trim().toLowerCase().replace(/[-\s]+/g, '_');
  return Object.hasOwn(namedIcons, name) ? namedIcons[name] : undefined;
};
