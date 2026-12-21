export const VISUAL_MESSAGE_PREFIX = 'aside.visual.';
/**
 * Same-origin host page for visuals. Never use srcdoc: WKWebView hosts such as the
 * native iPhone app only allow relay URLs and about:blank, so they cancel the
 * about:srcdoc navigation and the visual stays blank. The page is sandboxed
 * (opaque origin) by its own CSP header and by the iframe sandbox attribute.
 */
export const VISUAL_FRAME_URL = '/visual-frame.html';
export const VISUAL_MIN_HEIGHT = 96;
export const VISUAL_MAX_HEIGHT = 1600;

/** Clamps a height reported by a visual; returns undefined for anything that is not a finite number. */
export function visualFrameHeight(value: unknown) {
  if (typeof value !== 'number' || !Number.isFinite(value)) return undefined;
  return Math.min(VISUAL_MAX_HEIGHT, Math.max(VISUAL_MIN_HEIGHT, Math.ceil(value)));
}

export function visualTheme() {
  const root = document.documentElement;
  const style = getComputedStyle(root);
  const color = (name: string) => style.getPropertyValue(name).trim();
  const isDark = root.dataset.theme === 'dark';
  const success = isDark ? '#a7d6a7' : '#36713b';
  return {
    scheme: isDark ? 'dark' : 'light',
    fontStylesheets: fontStylesheets(root.dataset.fontStylesheets),
    variables: {
      '--background': color('--canvas'), '--foreground': color('--text'),
      '--muted-foreground': color('--muted'), '--border': color('--border'),
      '--surface-primary': color('--surface'), '--surface-secondary': color('--bubble'),
      '--primary': color('--primary'), '--primary-foreground': color('--primary-foreground'),
      '--destructive': color('--danger'), '--ring': color('--primary'),
      '--chart-1': isDark ? '#9ec4ff' : '#205cc9', '--chart-2': success,
      '--chart-3': isDark ? '#e5c07b' : '#855b00', '--chart-4': isDark ? '#dda5df' : '#a626a4',
      '--chart-5': color('--danger'), '--success': success,
      '--font-sans': color('--font-content') || '"Wanted Sans Variable", "Wanted Sans", sans-serif', '--radius': '12px',
    },
  };
}

function fontStylesheets(value?: string) {
  const fallback = ['/api/font/css/wanted-sans'];
  if (!value) return fallback;
  try {
    const parsed: unknown = JSON.parse(value);
    return Array.isArray(parsed)
      ? parsed.filter((path): path is string => typeof path === 'string' && /^\/api\/font\/css\/[a-z-]+$/.test(path))
      : fallback;
  } catch {
    return fallback;
  }
}

export function visualDocument(source: string, id: string) {
  const doc = new DOMParser().parseFromString(source, 'text/html');
  doc.querySelectorAll('base, meta[http-equiv]').forEach(node => node.remove());
  doc.querySelectorAll('style').forEach(node => {
    node.textContent = node.textContent?.replace(/minmax\(\s*(\d*\.?\d+(?:px|rem|em))\s*,\s*1fr\s*\)/gi, 'minmax(min($1, 100%), 1fr)') ?? '';
  });
  const policy = doc.createElement('meta');
  policy.httpEquiv = 'Content-Security-Policy';
  policy.content = `default-src 'none'; script-src 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; style-src 'unsafe-inline' ${location.origin}/api/font/css/; font-src ${location.origin}/api/font/file/; img-src data: blob: https:; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'`;
  const viewport = doc.createElement('meta');
  viewport.name = 'viewport'; viewport.content = 'width=device-width, initial-scale=1';
  const style = doc.createElement('style');
  const theme = visualTheme();
  style.textContent = `:root{${Object.entries(theme.variables).map(([name, value]) => `${name}:${value}`).join(';')};color-scheme:${theme.scheme}}html{margin:0;width:100%;min-width:0;overflow-x:hidden;-webkit-text-size-adjust:100%;background:var(--background);color:var(--foreground)}body{margin:0;padding:16px;min-width:0;max-width:100%;font:14px/1.6 var(--font-sans);overflow-wrap:anywhere}*{box-sizing:border-box;font-family:var(--font-sans)!important;touch-action:pan-x pan-y pinch-zoom}img,svg,video,canvas{max-width:100%}pre{max-width:100%;overflow:auto}button,input,textarea,select{font:inherit}:focus:not(:focus-visible){outline:none}:focus-visible{outline:2px solid currentColor;outline-offset:2px}@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}`;
  const fonts = theme.fontStylesheets.map(path => {
    const link = doc.createElement('link');
    link.rel = 'stylesheet'; link.href = location.origin + path;
    return link;
  });
  doc.head.prepend(policy, viewport, ...fonts, style);
  const script = doc.createElement('script');
  script.textContent = `(() => {
    const id = ${JSON.stringify(id)};
    const prefix = ${JSON.stringify(VISUAL_MESSAGE_PREFIX)};
    addEventListener('message', event => {
      const data = event.data;
      if (event.source !== parent || data?.type !== prefix + 'theme' || data.id !== id) return;
      for (const [name, value] of Object.entries(data.variables)) document.documentElement.style.setProperty(name, value);
      document.documentElement.style.colorScheme = data.scheme;
      for (const path of data.fontStylesheets ?? []) {
        if (typeof path !== 'string' || !/^\\/api\\/font\\/css\\/[a-z-]+$/.test(path)) continue;
        const href = ${JSON.stringify(location.origin)} + path;
        if ([...document.querySelectorAll('link[rel="stylesheet"]')].some(link => link.href === href)) continue;
        const link = document.createElement('link'); link.rel = 'stylesheet'; link.href = href; document.head.append(link);
      }
    });
    let reported = 0;
    const reportSize = () => {
      const body = document.body;
      const height = Math.ceil(Math.max(document.documentElement.getBoundingClientRect().height, body ? body.scrollHeight : 0));
      if (!height || height === reported) return;
      reported = height;
      parent.postMessage({ type: prefix + 'size', id, height }, '*');
    };
    addEventListener('DOMContentLoaded', () => {
      parent.postMessage({ type: prefix + 'ready', id }, '*');
      reportSize();
      if (typeof ResizeObserver === 'function') {
        const observer = new ResizeObserver(reportSize);
        observer.observe(document.documentElement);
        if (document.body) observer.observe(document.body);
      }
    }, { once: true });
    addEventListener('load', reportSize, { once: true });
  })();`;
  doc.body.append(script);
  return '<!doctype html>\n' + doc.documentElement.outerHTML;
}
