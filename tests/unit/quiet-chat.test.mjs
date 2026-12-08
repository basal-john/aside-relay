import assert from 'node:assert/strict';
import test from 'node:test';
import {
  classifyTool, committedQuietFeed, extractFileDiff, extractTodos, hasLiveActivity,
  formatToolTarget, isStoppedReason, parseLiveTools, parseReasoningHeadline, shortDiffDir,
  splitReasoningSections, splitTail, summarizeEarlierSteps,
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

test('the reasoning drawer keeps prose and multiline bodies under their headings', () => {
  assert.deepEqual(splitReasoningSections('Initial note.\n\n**Planning**\nFirst line.\nSecond line.\n\n**Checking**\nFinal line.'), [
    { heading: undefined, body: 'Initial note.' },
    { heading: 'Planning', body: 'First line.\nSecond line.' },
    { heading: 'Checking', body: 'Final line.' },
  ]);
  assert.deepEqual(splitReasoningSections(' \n '), []);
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

const sessionRoot = '/Users/basalona/.aside/u/0/sessions/2026-12-08_LkfL';

test('diff cards omit session roots and keep at most two parent folders', () => {
  assert.equal(shortDiffDir(sessionRoot + '/qe-5043-opsteam-request.txt'), '');
  assert.equal(shortDiffDir('/home/test/.aside/u/2/sessions/fixture/a/memory/people/person.md'), 'memory/people');
  assert.equal(shortDiffDir('/Users/test/projects/aside-relay/web/src/QuietFeed.tsx'), 'web/src');
  assert.equal(shortDiffDir('/Users/test/projects/package.json'), '~/projects');
  assert.equal(shortDiffDir('README.md'), '');
});

test('tool targets shorten local paths and shell wrappers while keeping the raw command', () => {
  const command = '/usr/bin/env python3 /Users/basalona/.claude/skills/slack-reply/scripts/draft-check.py --dm U04EXAMPLE --instruction ' + sessionRoot + '/qe-5043-opsteam-request.txt';
  assert.equal(classifyTool('bash', { command }).target, command);
  assert.equal(formatToolTarget('shell', command), 'draft-check.py --dm U04EXAMPLE --instruction qe-5043-opsteam-request.txt');
  assert.equal(formatToolTarget('shell', '/bin/bash -lc \'/usr/bin/python3 "/home/test/long folder/script.py" --file=~/.aside/u/2/sessions/fixture/inputs/notes.txt\''), '"script.py" --file=inputs/notes.txt');
  assert.equal(formatToolTarget('shell', '/bin/sh -c "printf ready"'), 'printf ready');
  assert.equal(formatToolTarget('shell', "/usr/bin/python3 '/home/test/$&.py'"), "'$&.py'");
  assert.equal(formatToolTarget('shell', 'git diff -- web/src/QuietFeed.tsx'), 'git diff -- web/src/QuietFeed.tsx');
  assert.equal(formatToolTarget('read', sessionRoot + '/nested/inputs/notes.txt'), 'inputs/notes.txt');
  assert.equal(formatToolTarget('edit', '/home/test/readme.md'), '~/readme.md');
  assert.equal(formatToolTarget('fetch', 'https://example.test/a/b'), 'https://example.test/a/b');
});

test('quiet previews bound large commands while keeping normal targets intact', () => {
  const command = 'python3 /home/test/scripts/check.py << EOF\n' + 'example data\n'.repeat(1_000) + 'EOF';
  const first = { id: 'large', name: 'bash', status: 'done', args: { command } };
  const second = { id: 'normal', name: 'bash', status: 'done', target: 'python3 /home/test/scripts/check.py' };
  const [large, normal] = parseLiveTools([first, second]);
  assert.equal(classifyTool('bash', first.args).target, command);
  assert.ok(large.target.length <= 500 && large.target.endsWith('…'));
  assert.ok(formatToolTarget('shell', large.target).startsWith('check.py << EOF'));
  assert.equal(normal.target, second.target);
});

test('live and committed failures normalize spacing and clip before the next word', () => {
  const prefix = 'completed '.repeat(15).trimEnd();
  const output = '  ' + prefix.replaceAll(' ', '\t  ') + ' unsuccessful upload';
  const call = { seq: 1, role: 'assistant', blocks: [{ type: 'toolCall', id: 'shell', name: 'bash' }] };
  const failed = { role: 'toolResult', isError: true, blocks: [{ type: 'text', text: '\n' + output + '\nStack trace' }] };
  const [live] = parseLiveTools([{ id: 'shell', name: 'bash', status: 'error', errorText: '\n' + output }]);
  const [committed] = committedQuietFeed([call], new Map([['shell', failed]]), false).tools;
  assert.equal(live.errorText, prefix + '…');
  assert.equal(committed.errorText, live.errorText);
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
