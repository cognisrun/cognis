import { describe, expect, it } from 'vitest';
import { identityLabel } from './model-grades';

describe('identityLabel', () => {
  it('names families and versions people recognise', () => {
    expect(identityLabel('anthropic/claude-opus@5.6')).toBe('Claude Opus 5.6');
    expect(identityLabel('openai/gpt-oss-120b')).toBe('GPT OSS 120b');
    expect(identityLabel(null)).toBe('Not available');
  });
});
