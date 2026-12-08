import assert from 'node:assert/strict';
import test from 'node:test';
import {
  classifyTool, committedQuietFeed, extractFileDiff, extractTodos, hasLiveActivity,
  isStoppedReason, parseLiveTools, parseReasoningHeadline, splitTail, summarizeEarlierSteps,
} from '../../web/src/quietChat.ts';

test('live reasoning shows the last heading and settled reasoning shows the first', () => {
  const text = '**Planning**\nFirst step. More detail.\n\n**Checking**\nLast step. More detail.';
  assert.deepEqual(parseReasoningHeadline(text, true), { title: 'Checking', excerpt: 'Last step.', detail: text });
  assert.deepEqual(parseReasoningHeadline(text, false), { title: 'Planning', excerpt: 'First step.', detail: text });
});

test('plain reasoning keeps identifiers intact and clips long text to headline and excerpt limits', () => {
  const parsed = parseReasoningHeadline('Inspect `chat.ts` first. Compare the output.', true);
  assert.equal(parsed.title, 'Inspect chat.ts first.');
  assert.equal(parsed.excerpt, 'Compare the output.');
  const long = parseReasoningHeadline('Repeated words '.repeat(60), true);
  assert.ok(long.title.endsWith('…') && long.title.length <= 80);
  assert.ok(long.excerpt.endsWith('…') && long.excerpt.length <= 160);
  assert.equal(parseReasoningHeadline(' \n ', false), undefined);
});

test('the tail holds three steps and preserves running steps ahead of finished work', () => {
  const steps = [
    { id: 'shell', category: 'shell', status: 'running' },
    { id: 'read', category: 'read', status: 'done' },
    { id: 'search', category: 'search', status: 'done' },
    { id: 'edit', category: 'edit', status: 'error' },
    { id: 'read-2', category: 'read', status: 'done' },
  ];
  assert.deepEqual(splitTail(steps.slice(0, 3)), { earlier: [], tail: steps.slice(0, 3) });
  const result = splitTail(steps);
  assert.deepEqual(result.tail.map(step => step.id), ['shell', 'edit', 'read-2']);
  assert.equal(summarizeEarlierSteps(result.earlier), '2 earlier steps · 1 read · 1 search');
  assert.equal(summarizeEarlierSteps([steps[1]]), '1 earlier step · 1 read');
  assert.equal(summarizeEarlierSteps([steps[1], steps[4], steps[0], steps[2], steps[2]]), '5 earlier steps · 2 reads · 2 searches · 1 command');
});

test('tool display uses the tool target, state and shell monospace', () => {
  assert.deepEqual(classifyTool('bash', { title: 'A title', command: 'npm test' }), {
    verb: 'Running', target: 'npm test', mono: true, category: 'shell',
  });
  assert.equal(classifyTool('bash', {}, 'done').verb, 'Ran');
  assert.equal(classifyTool('read_file', { path: 'a' }, 'done').verb, 'Read');
  assert.equal(classifyTool('web_search', { queries: ['one', 'two'] }).target, 'one · two');
  assert.equal(classifyTool('edit_file', { file_path: 'a' }).category, 'edit');
  assert.equal(classifyTool('web_fetch', { url: 'https://example.test' }, 'done').verb, 'Browsed');

  const [tool] = parseLiveTools([
    { id: 'shell', name: 'bash', status: 'running' },
    { id: 'shell', name: 'bash', status: 'error', args: { command: 'npm test' }, errorText: 'Build failed' },
    { id: 'other', name: 'read_file', status: 'unknown' },
  ]);
  assert.equal(tool.status, 'error');
  assert.equal(tool.title, 'Ran');
  assert.equal(tool.errorText, 'Build failed');
  assert.equal(tool.target, 'npm test');
  assert.equal(tool.mono, true);
});

test('progress follows the latest todo list including a cleared list', () => {
  const todos = [
    { content: 'Inspect file', status: 'completed' },
    { content: 'Edit file', status: 'in_progress' },
    { content: 'Check output', status: 'pending' },
  ];
  const message = (seq, items) => ({ seq, role: 'assistant', blocks: [{ type: 'toolCall', name: 'write_todos', args: { todos: items } }] });
  const progress = { done: 1, total: 3, current: 'Edit file' };
  assert.deepEqual(extractTodos({ todos }), progress);
  assert.deepEqual(extractTodos([message(0, []), message(1, todos)]), progress);
  assert.equal(extractTodos([message(0, todos), message(1, [])]), undefined);
  assert.equal(extractTodos({}), undefined);
});

test('file diff chips count changed lines and bound the unified preview', () => {
  const diff = extractFileDiff({ path: 'src/chat.ts', old_string: 'old\n', new_string: 'new\nmore' });
  assert.deepEqual(diff, {
    path: 'src/chat.ts', added: 2, removed: 1,
    preview: '--- src/chat.ts\n+++ src/chat.ts\n@@ -1,1 +1,2 @@\n-old\n+new\n+more',
  });
  const write = extractFileDiff({ file_path: 'new.txt', content: 'hello\r\n'.repeat(10000) });
  assert.equal(write.added, 10000);
  assert.equal(write.removed, 0);
  assert.ok(write.preview.length < 1100 && write.preview.endsWith('…'));
  assert.equal(extractFileDiff({ path: 'file' }), undefined);
});

test('canonical activity reconciles tool results and distinguishes stops from failures', () => {
  const call = { seq: 1, role: 'assistant', blocks: [
    { type: 'thinking', text: 'I will inspect the input.' },
    { type: 'toolCall', id: 'edit', name: 'edit_file', args: { path: 'a', old_string: 'old', new_string: 'new' } },
    { type: 'toolCall', id: 'shell', name: 'bash', args: { command: 'npm test' } },
  ] };
  const failed = { role: 'toolResult', isError: true, blocks: [{ type: 'text', text: '\nMissing file\nStack trace' }] };
  const feed = committedQuietFeed([call], new Map([['edit', failed]]), true);
  assert.deepEqual(feed.thinkingPhases, ['I will inspect the input.']);
  assert.deepEqual(feed.tools.map(tool => [tool.id, tool.status, tool.errorText]), [
    ['edit', 'error', 'Missing file'], ['shell', 'running', undefined],
  ]);
  assert.equal(feed.tools[0].diff.added, 1);
  assert.equal(isStoppedReason('aborted'), true);
  assert.equal(isStoppedReason('error: run stopped'), true);
  assert.equal(isStoppedReason('error'), false);
  assert.equal(hasLiveActivity({ text: '', tools: feed.tools }), true);
  assert.equal(hasLiveActivity({ text: '' }), false);
});

test('a single canonical tool leaves its title in Activity and keeps the concrete target in the tail', () => {
  const tool = { type: 'toolCall', id: 'tool', name: 'read_file', args: { title: 'Inspect the input', path: 'input.txt' } };
  const message = blocks => ({ seq: 1, role: 'assistant', blocks });
  assert.equal(committedQuietFeed([message([tool])], new Map(), true).tools[0].target, 'input.txt');

  const titledOnly = { ...tool, args: { title: 'Inspect the input' } };
  assert.equal(committedQuietFeed([message([titledOnly])], new Map(), true).tools[0].target, undefined);
  assert.equal(committedQuietFeed([message([titledOnly, { ...tool, id: 'other' }])], new Map(), true).tools[0].target, 'Inspect the input');
});
