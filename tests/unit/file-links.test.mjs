import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import test from 'node:test'

const hook = registerHooks({
  resolve: (specifier, context, next) => next(context.parentURL?.includes('/web/src/') && /^\.\//.test(specifier) ? specifier + '.ts' : specifier, context),
})
const { fileFromLink, fileKind, isFilePath } = await import('../../web/src/fileLinks.ts')
hook.deregister()

const response = (type, disposition) => new Response('', { headers: { ...(type && { 'content-type': type }), ...(disposition && { 'content-disposition': disposition }) } })

test('files on the Mac are told apart from app screens', () => {
  for (const path of ['/api/sessions/a/file/report.pdf', '/api/upload/id', '/api/media/id', '/Users/me/notes', '/c/page.html']) assert.equal(isFilePath(path), true, path)
  for (const path of ['/', '/c/session', '/files', '/settings', '/ota/install']) assert.equal(isFilePath(path), false, path)
})

test('a link becomes a file only on the relay origin and keeps a readable name', () => {
  globalThis.location = new URL('https://relay.test/c/a')
  const link = (href, textContent = 'Open', download = '') => ({ href: new URL(href, location).href, textContent, download })
  assert.deepEqual(fileFromLink(link('/api/sessions/a/file/My%20report.pdf')), { url: '/api/sessions/a/file/My%20report.pdf', name: 'My report.pdf' })
  assert.deepEqual(fileFromLink(link('/api/upload/x1.pdf', 'Invoice.pdf')), { url: '/api/upload/x1.pdf', name: 'Invoice.pdf' })
  assert.deepEqual(fileFromLink(link('/api/x?download=true', 'Download', '100%.txt')), { url: '/api/x?download=true', name: '100%.txt' })
  assert.equal(fileFromLink(link('https://example.com/report.pdf')), undefined)
  assert.equal(fileFromLink(link('/c/other')), undefined)
  delete globalThis.location
})

test('the preview follows the file name when the server guesses a wrong type', () => {
  assert.equal(fileKind('activity.ts', response('video/mp2t')), 'text')
  assert.equal(fileKind('report.pdf', response('application/octet-stream')), 'pdf')
  assert.equal(fileKind('page.html', response('text/html; charset=utf-8')), 'html')
  assert.equal(fileKind('page.html', response('text/html', 'attachment; filename="page.html"')), 'text')
  assert.equal(fileKind('notes.md', response('text/markdown')), 'text')
  assert.equal(fileKind('clip', response('video/mp4')), 'video')
  assert.equal(fileKind('LICENSE', response('text/plain')), 'text')
  assert.equal(fileKind('report.zip', response('application/zip')), 'binary')
})
