import type { Conversation, MessageMetadata } from '$lib/types/api';

export interface ManagedChannelIdentity {
  channelType: string;
  channelLabel: string;
  /** What the conversation is, before the participant's name. */
  description: string;
  participant: string;
}

/** A reader's chat about a document: the owner's audit, read-only in the chat app. */
export function isDocumentChat(
  conversation: Partial<Pick<Conversation, 'context'>> | null | undefined,
): boolean {
  return conversation?.context?.platform_data?.kind === 'document_chat';
}

/** A person on another Cognis instance talks to the owner's agent: read-only for the owner. */
export function isRemotePersonChat(
  conversation: Partial<Pick<Conversation, 'context'>> | null | undefined,
): boolean {
  return conversation?.context?.type === 'a2a';
}

/** A program outside Cognis that uses the agent with an access key. It is no person. */
function isProgramChat(metadata: Record<string, unknown> | undefined): boolean {
  const caller = metadata?.a2a as { principal_id?: unknown } | undefined;
  return typeof caller?.principal_id === 'string' && caller.principal_id.startsWith('fak_');
}

/**
 * The other side of a conversation the agent holds on the owner's behalf: a managed
 * channel's participant, a document chat's reader or a person on another instance (same
 * identity fields).
 */
export function managedChannelIdentity(
  conversation: Pick<Conversation, 'context' | 'managed_agent'> | null | undefined,
): ManagedChannelIdentity | null {
  const metadata = conversation?.context?.platform_data;
  const remotePerson = isRemotePersonChat(conversation);
  if (conversation?.managed_agent?.kind !== 'channel' && !isDocumentChat(conversation) && !remotePerson &&
      metadata?.managed_conversation_kind !== 'channel') return null;
  const channelType = typeof metadata?.channel_type === 'string' ? metadata.channel_type : '';
  const participant = typeof metadata?.participant === 'string' ? metadata.participant : '';
  const label = channelType === 'federated' ? 'another Cognis' : channelType.replace(/[-_]/g, ' ');
  const channelLabel = remotePerson
    ? isProgramChat(metadata) ? 'External program' : 'Remote person'
    : label ? label[0].toUpperCase() + label.slice(1) : 'Channel';
  return {
    channelType,
    channelLabel,
    description: remotePerson ? channelLabel : `${channelLabel} channel`,
    participant: participant.trim() || 'Remote participant',
  };
}

export function remoteMessageSender(metadata?: MessageMetadata | null): string | null {
  if (!metadata?.untrusted || metadata.channel === 'agent_work') return null;
  return metadata.sender?.trim() || null;
}

export function isPrivateInstruction(metadata?: MessageMetadata | null): boolean {
  return metadata?.private_controller_instruction === true ||
    (metadata?.channel === 'agent_work' && !metadata.untrusted);
}
