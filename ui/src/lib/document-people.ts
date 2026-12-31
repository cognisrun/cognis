import type { RemotePerson } from '$lib/types/api';

/** Human document access and public links both follow the document's newest revision. */
export interface DocumentPersonGrant {
  principal_email: string;
  principal_username?: string | null;
  allow_comments: boolean;
  allow_actions: boolean;
  version: number;
  revoked: boolean;
  principal_disabled?: boolean;
}
/** Access of a person on another Cognis instance. One who declined stays listed until shared with again. */
export interface RemotePersonGrant {
  grant_id: string;
  person: RemotePerson;
  capabilities: ('comment' | 'act')[];
  version: number;
  status: 'active' | 'declined';
}
export interface DocumentPeople {
  kind: 'artifact' | 'deliverable';
  lineage_id: string;
  items: DocumentPersonGrant[];
  remote: RemotePersonGrant[];
}
export interface DocumentPersonRequest {
  allow_actions?: boolean;
  /** Email or username here; the exact handle or `target_ref` of a person on another instance. */
  principal_email: string;
  expected_version: number;
  /** Whose grant has `expected_version`; the change is refused if `principal_email` names someone else by now. */
  reviewed_email?: string;
  allow_comments: boolean;
  revoked: boolean;
}
