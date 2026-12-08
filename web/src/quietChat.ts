import type { ChatMessage, LiveAssistant, LiveTodo, LiveToolStep } from './types';

const categories = {
  read: ['Reading', 'Read', 'read', 'reads'],
  search: ['Searching', 'Searched', 'search', 'searches'],
  shell: ['Running', 'Ran', 'command', 'commands'],
  fetch: ['Browsing', 'Browsed', 'fetch', 'fetches'],
  edit: ['Editing', 'Edited', 'edit', 'edits'],
  agent: ['Working with', 'Used', 'subagent', 'subagents'],
  tool: ['Running', 'Ran', 'tool', 'tools'],
} as const;

type Category = keyof typeof categories;
type Diff = NonNullable<LiveToolStep['diff']>;
const reasoningHeading = /^\*\*([^*\r\n]+)\*\*[ \t]*\r?$/gm;
const sessionRoot = /^(?:(?:\/Users|\/home)\/[^/]+|~)\/\.aside\/u\/\d+\/sessions\/[^/]+[/]/;
const homeRoot = /^\/(?:Users|home)\/[^/]+[/]/;

function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function string(value: unknown) {
  return typeof value === 'string' ? value : undefined;
}

function plain(text: string) {
  return text.replace(/\*\*|`+/g, '').replace(/\s+/g, ' ').trim();
}

function sentenceEnd(text: string) {
  const match = /[.!?](?=\s|$)/.exec(text);
  return match ? match.index + 1 : text.length;
}

function clip(text: string, limit: number) {
  if (text.length <= limit) return text;
  const prefix = text.slice(0, limit - 1);
  const space = prefix.lastIndexOf(' ');
  return prefix.slice(0, space > limit / 2 ? space : limit - 1) + '…';
}

/** Uses the latest bold section while reasoning streams and the first once settled. */
export function parseReasoningHeadline(raw: string, live: boolean) {
  const text = raw.trim();
  const sections = [...text.matchAll(reasoningHeading)];
  if (sections[0]?.index === 0) {
    const index = live ? sections.length - 1 : 0;
    const section = sections[index];
    const title = clip(plain(section[1]), 80);
    const body = plain(text.slice(section.index + section[0].length, sections[index + 1]?.index));
    if (title) return { title, excerpt: clip(body.slice(0, sentenceEnd(body)), 160), detail: raw };
  }
  const prose = plain(text);
  if (!prose) return undefined;
  const end = sentenceEnd(prose);
  const title = clip(prose.slice(0, end), 80);
  const remainder = prose.slice(title.endsWith('…') && end > 80 ? title.length - 1 : end).trim();
  return { title, excerpt: clip(remainder.slice(0, sentenceEnd(remainder)), 160), detail: raw };
}

/** Keeps line breaks in the drawer and exposes standalone bold headings. */
export function splitReasoningSections(raw: string) {
  const text = raw.trim();
  const headings = [...text.matchAll(reasoningHeading)];
  const intro = text.slice(0, headings[0]?.index).trimEnd();
  return [
    ...(intro ? [{ heading: undefined, body: intro }] : []),
    ...headings.map((heading, index) => ({
      heading: heading[1].trim(),
      body: text.slice(heading.index + heading[0].length, headings[index + 1]?.index).trim(),
    })),
  ];
}

function displayPath(path: string) {
  return path.replace(sessionRoot, '').replace(homeRoot, '~/');
}

/** Shows the last two parent folders without exposing the Aside session prefix. */
export function shortDiffDir(path: string) {
  return displayPath(path).split('/').filter(Boolean).slice(0, -1).slice(-2).join('/');
}

/** Shortens local paths for display while preserving the original tool target. */
export function formatToolTarget(category: Category | undefined, target: string) {
  if (category === 'read' || category === 'edit') {
    return displayPath(target).split('/').filter(Boolean).slice(-2).join('/') || target;
  }
  if (category !== 'shell') return target;
  const shellPrefix = /^(?:\/usr\/bin\/env\s+)?\/(?:usr\/)?bin\/(?:bash|sh)\s+-l?c\s+/;
  const command = shellPrefix.test(target)
    ? target.replace(shellPrefix, '').replace(/^(['"])([\s\S]*)\1$/, '$2')
    : target;
  return command
    .replace(/^\/usr\/bin\/env\s+/, '')
    .replace(/^(?:\/usr\/bin\/)?python3\s+/, '')
    .replace(/^(?:"(\/[^"]+)"|'(\/[^']+)'|(\/[^\s'";|&]+))/, (match, double, single, unquoted) => {
      const path = double ?? single ?? unquoted;
      return path.includes('/', 1) ? match.replace(path, () => path.split('/').at(-1)!) : match;
    })
    .replace(/(^|[\s'"=])(?:(?:\/Users|\/home)\/[^/\s'"]+|~)\/\.aside\/u\/\d+\/sessions\/[^/\s'"]+[/]/g, '$1');
}

/** Formats the hidden steps in a stable category order. */
export function summarizeEarlierSteps(steps: readonly { category?: Category }[]) {
  const counts = new Map<Category, number>();
  for (const { category = 'tool' } of steps) counts.set(category, (counts.get(category) ?? 0) + 1);
  const parts = [steps.length + (steps.length === 1 ? ' earlier step' : ' earlier steps')];
  for (const category of Object.keys(categories) as Category[]) {
    const count = counts.get(category);
    if (count) parts.push(count + ' ' + categories[category][count === 1 ? 2 : 3]);
  }
  return parts.join(' · ');
}

/** Favors active steps and fills the remaining slots with the most recent steps. */
export function splitTail<T extends { status?: string }>(steps: readonly T[], tailSize = 3) {
  const priority = steps.map((step, index) => ({ index, running: step.status === 'running' }));
  const visible = new Set(priority.filter(item => item.running).reverse()
    .concat(priority.filter(item => !item.running).reverse())
    .slice(0, Math.max(0, tailSize)).map(item => item.index));
  return { earlier: steps.filter((_, index) => !visible.has(index)), tail: steps.filter((_, index) => visible.has(index)) };
}

/** Gives tools readable labels and chooses the input most useful in the feed. */
export function classifyTool(name: string, args: unknown, status: LiveToolStep['status'] = 'running') {
  const input = record(args);
  const normalized = name.toLowerCase();
  const category: Category = /subagent|message_agent/.test(normalized) ? 'agent'
    : /read_file|^read$/.test(normalized) ? 'read'
    : /search|grep/.test(normalized) ? 'search'
    : /bash|shell|terminal|exec_command/.test(normalized) ? 'shell'
    : /web_?fetch|browser/.test(normalized) ? 'fetch'
    : /edit_file|write_file|apply_patch/.test(normalized) ? 'edit'
    : 'tool';
  const [running, completed] = categories[category];
  const queries = Array.isArray(input.queries) ? input.queries.filter(value => typeof value === 'string').join(' · ') : '';
  const fallback = category === 'tool' ? name.replace(/[_-]/g, ' ') : undefined;
  const target = [
    category === 'shell' ? input.command : undefined,
    input.path, input.file_path, input.query, queries, input.url,
    input.title, input.description, input.action, input.session_id, fallback,
  ].find((value): value is string => typeof value === 'string' && !!value.trim());
  return { verb: status === 'running' ? running : completed, target: target?.trim(), mono: category === 'shell', category };
}

/** Accepts only known todo fields from either source. */
export function parseLiveTodos(value: unknown): LiveTodo[] | undefined {
  if (!Array.isArray(value)) return undefined;
  return value.flatMap(item => {
    const { content, status } = record(item);
    return typeof content === 'string' && typeof status === 'string' ? [{ content, status }] : [];
  });
}

/** Computes progress from the last committed tool call or the live snapshot. */
export function extractTodos(source: readonly ChatMessage[] | Pick<LiveAssistant, 'todos'>) {
  let todos: LiveTodo[] | undefined;
  if (Array.isArray(source)) {
    for (const message of source as readonly ChatMessage[]) {
      for (const block of message.blocks) {
        if (block.type === 'toolCall' && block.name === 'write_todos') {
          todos = parseLiveTodos(record(block.args).todos) ?? todos;
        }
      }
    }
  } else {
    todos = (source as Pick<LiveAssistant, 'todos'>).todos;
  }
  if (!todos?.length) return undefined;
  const done = todos.filter(todo => /^(done|complete|completed)$/.test(todo.status)).length;
  const current = todos.find(todo => /^(in[_-]progress|active|running)$/.test(todo.status))?.content;
  return { done, total: todos.length, current };
}

/** Counts changed lines and shows a bounded unified preview for a file edit. */
export function extractFileDiff(args: unknown): Diff | undefined {
  const input = record(args);
  const path = string(input.path) ?? string(input.file_path);
  const old = string(input.old_string) ?? '';
  const next = string(input.new_string) ?? string(input.content);
  if (!path || next === undefined) return undefined;
  const lineCount = (value: string) => {
    let count = Number(value.length > 0 && !value.endsWith('\n'));
    for (let index = value.indexOf('\n'); index >= 0; index = value.indexOf('\n', index + 1)) count++;
    return count;
  };
  const removed = lineCount(old);
  const added = lineCount(next);
  const previewLines = (value: string, prefix: string) =>
    value.slice(0, 1000).split(/\r?\n/).slice(0, 12).slice(0, lineCount(value.slice(0, 1000))).map(line => prefix + line);
  const preview = [
    '--- ' + path.slice(0, 300),
    '+++ ' + path.slice(0, 300),
    `@@ -${Number(removed > 0)},${removed} +${Number(added > 0)},${added} @@`,
    ...previewLines(old, '-'),
    ...previewLines(next, '+'),
    ...(Math.max(removed, added) > 12 || old.length > 1000 || next.length > 1000 ? ['…'] : []),
  ].join('\n');
  return { path, added, removed, preview };
}

/** Normalizes a streamed tool without exposing unknown inputs to rendering. */
export function parseLiveTools(value: unknown): LiveToolStep[] | undefined {
  if (!Array.isArray(value)) return undefined;
  const tools = new Map<string, LiveToolStep>();
  for (const item of value) {
    const { id, name, status, args, title, target, mono, category, diff, errorText } = record(item);
    if (typeof id !== 'string' || !id || typeof name !== 'string' ||
      (status !== 'running' && status !== 'done' && status !== 'error')) continue;
    const classified = classifyTool(name, args, status);
    const rawTarget = string(target) ?? classified.target;
    const file = record(diff);
    const validDiff = typeof file.path === 'string' && typeof file.added === 'number' && typeof file.removed === 'number' &&
      Number.isSafeInteger(file.added) && file.added >= 0 && Number.isSafeInteger(file.removed) && file.removed >= 0;
    tools.set(id, {
      id, name, status,
      title: string(title) ?? classified.verb,
      target: rawTarget === undefined ? undefined : clip(rawTarget, 500),
      mono: typeof mono === 'boolean' ? mono : classified.mono,
      category: typeof category === 'string' && Object.hasOwn(categories, category) ? category as Category : classified.category,
      errorText: typeof errorText === 'string' ? clip(errorText.replace(/\s+/g, ' ').trim(), 160) || undefined : undefined,
      diff: validDiff
        ? { path: file.path as string, added: file.added as number, removed: file.removed as number, preview: string(file.preview) }
        : classified.category === 'edit' ? extractFileDiff(args) : undefined,
    });
  }
  return [...tools.values()];
}

/** Projects canonical activity with the same labels and chips as the live stream. */
export function committedQuietFeed(messages: readonly ChatMessage[], results: ReadonlyMap<string, ChatMessage>, running: boolean) {
  const thinkingPhases: string[] = [];
  const tools: unknown[] = [];
  const singleCall = messages.flatMap(message => message.blocks.filter(block => block.type === 'toolCall')).length === 1;
  function step(id: string, name: string, args: unknown, result?: ChatMessage) {
    const errorText = result?.isError ? result.blocks.flatMap(block => block.type === 'text' ? block.text.split(/\r?\n/) : [])
      .find(line => line.trim())?.trim() : undefined;
    tools.push({ id, name, args, status: result?.isError ? 'error' : result || !running ? 'done' : 'running', errorText });
  }
  for (const message of messages) {
    for (const [index, block] of message.blocks.entries()) {
      if (block.type === 'thinking' && block.text.trim()) thinkingPhases.push(block.text);
      if (block.type === 'toolCall') {
        const { title: _summaryTitle, ...distinctArgs } = record(block.args);
        step(block.id ?? `${message.seq}-${index}`, block.name ?? '', singleCall ? distinctArgs : block.args, block.id ? results.get(block.id) : undefined);
      }
    }
    if (message.role === 'toolResult' || message.isError) {
      step(message.toolCallId ?? String(message.seq), message.toolName ?? 'tool', undefined, message);
    }
  }
  return { thinkingPhases, tools: parseLiveTools(tools) ?? [], progress: extractTodos(messages) };
}

/** Identifies the stop reasons emitted by Aside. */
export function isStoppedReason(reason?: string) {
  return /^(aborted|stopped|error[: ]+.*\b(?:aborted|stopped)\b)$/i.test(reason ?? '');
}

/** Checks whether a received frame has something the feed can display. */
export function hasLiveActivity(value?: Partial<LiveAssistant>) {
  return !!(value?.thinking || value?.thinkingPhases?.length || value?.tools?.length || value?.todos?.length || isStoppedReason(value?.stopReason));
}
