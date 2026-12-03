export const USER_NAME = 'Basal';
export const ASSISTANT_NAME = 'Aside';

/** Names the backend that produced a reply, including older provider/model identifiers. */
export function providerLabel(provider?: string, model?: string) {
  const prefix = model?.includes('/') ? model.slice(0, model.indexOf('/')) : undefined;
  const source = provider || prefix;
  switch (source?.toLowerCase()) {
    case 'claude-code': return 'Claude';
    case 'google':
    case 'vertex-ai': return 'Gemini';
    case 'openai-codex': return 'ChatGPT';
    case 'aside': return 'Aside';
    case 'openrouter': return prefix?.toLowerCase() === 'openrouter' ? model?.slice(prefix.length + 1) : model || source;
    default: return source || model;
  }
}
