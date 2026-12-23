import type { UseChat } from './types';
import { isInstalled, isIOS } from './install';

export type RelayFile = { url: string; name: string };

const FILE_EXTENSION = /\.(?:zip|pdf|docx?|xlsx?|pptx?|csv|tsv|txt|md|markdown|html?|json|log|xml|ya?ml|toml|css|jsx?|mjs|tsx?|py|sh|sql|swift|png|jpe?g|gif|webp|avif|svg|mp4|mov|m4v|webm|mp3|m4a|wav)$/i;
const IMAGE_EXTENSION = /\.(?:png|jpe?g|gif|webp|avif|svg)$/i;
const TEXT_EXTENSION = /\.(?:csv|tsv|txt|md|markdown|json|log|xml|ya?ml|toml|css|jsx?|mjs|tsx?|py|sh|sql|swift)$/i;

export const isImageFile = (path: string) => IMAGE_EXTENSION.test(path);

/** True for relay paths that serve a file from the Mac rather than an app screen. */
export function isFilePath(pathname: string) {
  return /^\/(?:api|Users)\//.test(pathname) || FILE_EXTENSION.test(pathname);
}

/**
 * The iPhone app and the Home Screen app load every relay link over the chat itself, without a back button.
 * A regular browser tab has its own controls and keeps the normal link behaviour.
 */
export function replacesChatWithLinks() {
  return !!window.__ASIDE_NATIVE_IOS__ || (isIOS() && isInstalled());
}

/** Resolves a clicked link to the file it opens, or undefined when the link leads elsewhere. */
export function fileFromLink(link: HTMLAnchorElement): RelayFile | undefined {
  let url: URL;
  try { url = new URL(link.href); } catch { return undefined; }
  if (url.origin !== location.origin || !isFilePath(url.pathname)) return undefined;
  const label = link.textContent?.trim();
  let name = link.download || (url.pathname.startsWith('/api/upload/') && label) || url.pathname.split('/').at(-1) || 'File';
  if (!link.download) try { name = decodeURIComponent(name); } catch { }
  return { url: url.pathname + url.search, name };
}

export type FileKind = 'pdf' | 'html' | 'text' | 'image' | 'video' | 'audio' | 'binary';

/** Chooses how to show a file from its name first, because servers guess some source types wrongly. */
export function fileKind(name: string, response: Response): FileKind {
  const mime = (response.headers.get('content-type') ?? '').split(';')[0].trim().toLowerCase();
  // The bridge sends uploaded pages as attachments, which a frame cannot show.
  const isAttachment = /^attachment/i.test(response.headers.get('content-disposition') ?? '');
  if (mime === 'application/pdf' || /\.pdf$/i.test(name)) return 'pdf';
  if (mime === 'text/html' || /\.html?$/i.test(name)) return isAttachment ? 'text' : 'html';
  if (TEXT_EXTENSION.test(name)) return 'text';
  if (mime.startsWith('image/')) return 'image';
  if (mime.startsWith('video/')) return 'video';
  if (mime.startsWith('audio/')) return 'audio';
  if (mime.startsWith('text/') || mime === 'application/json') return 'text';
  return 'binary';
}

let readyFile: { url: string; file: File } | undefined;

/** Hands a file to the iOS share sheet, which offers Save to Files. Throws when the file cannot be shared. */
export async function shareFile({ url, name }: RelayFile, request: UseChat['request']): Promise<'shared' | 'cancelled' | 'tap-again'> {
  if (readyFile?.url !== url) {
    const blob = await (await request(url)).blob();
    readyFile = { url, file: new File([blob], name, { type: blob.type }) };
  }
  const { file } = readyFile;
  if (!navigator.canShare?.({ files: [file] })) { readyFile = undefined; throw new Error('This device cannot save this file.'); }
  try {
    await navigator.share({ files: [file] });
  } catch (error) {
    const reason = error instanceof DOMException ? error.name : '';
    // A long download outlives the tap that iOS requires, so the finished file waits for the next tap.
    if (reason === 'NotAllowedError') return 'tap-again';
    readyFile = undefined;
    if (reason === 'AbortError') return 'cancelled';
    throw error;
  }
  readyFile = undefined;
  return 'shared';
}
