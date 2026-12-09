/** Maps an Aside session file on the Mac to its relay download URL. */
export function sessionFileUrl(filePath: string | undefined): string | undefined {
  const fileMatch = filePath?.match(/^\/Users\/[^/]+\/\.aside\/u\/\d+\/sessions\/[^/_]+_([^/]+)\/(.+)$/);
  return fileMatch ? `/api/sessions/${encodeURIComponent(fileMatch[1])}/file/${fileMatch[2].split('/').map(encodeURIComponent).join('/')}` : undefined;
}
