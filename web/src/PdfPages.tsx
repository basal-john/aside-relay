import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { Minus, Plus } from 'lucide-react';
// The legacy build also runs on older iOS versions.
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from 'pdfjs-dist/legacy/build/pdf.min.mjs';
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url';
import { Notice } from './FileViewer';
import { ICON_STROKE, IconButton } from './ui';
import { tokens } from './tokens.stylex';

GlobalWorkerOptions.workerSrc = workerUrl;

const ZOOM_LEVELS = [1, 1.5, 2, 3, 4];
/** iOS drops canvases that grow too large, so sharpness stops here instead. */
const MAX_CANVAS_PIXELS = 8_000_000;
const PAGE_GAP = 8;
const dataFiles = import.meta.glob<string>([
  '/../node_modules/pdfjs-dist/standard_fonts/*.{pfb,ttf}',
  '/../node_modules/pdfjs-dist/wasm/{jbig2,openjpeg}.wasm',
], { query: '?url', import: 'default', eager: true });

/** Loads the fonts and image decoders some PDFs need from this app's own assets. */
class BundledData {
  async fetch({ filename }: { kind: string; filename: string }) {
    const key = Object.keys(dataFiles).find(path => path.endsWith('/' + filename));
    if (!key) throw new Error(`No bundled PDF data: ${filename}`);
    const response = await fetch(dataFiles[key]);
    if (!response.ok) throw new Error(`Could not load PDF data: ${filename}`);
    return new Uint8Array(await response.arrayBuffer());
  }
}

/** Draws every page itself, because iOS shows only the first page of a PDF inside a frame. */
export default function PdfPages({ blob }: { blob: Blob }) {
  const scrollerRef = useRef<HTMLDivElement>(null);
  const [document, setDocument] = useState<PDFDocumentProxy>();
  const [ratio, setRatio] = useState(Math.SQRT2);
  const [hasFailed, setFailed] = useState(false);
  const [zoomIndex, setZoomIndex] = useState(0);
  const [width, setWidth] = useState(0);
  const zoom = ZOOM_LEVELS[zoomIndex];
  const previousZoomRef = useRef(zoom);

  useEffect(() => {
    let isCurrent = true;
    let task: ReturnType<typeof getDocument> | undefined;
    void (async () => {
      const data = await blob.arrayBuffer();
      if (!isCurrent) return;
      task = getDocument({ data, useWorkerFetch: false, BinaryDataFactory: BundledData, wasmUrl: 'bundled/', standardFontDataUrl: 'bundled/' });
      const loaded = await task.promise;
      const { width, height } = (await loaded.getPage(1)).getViewport({ scale: 1 });
      if (!isCurrent) return;
      setRatio(height / width);
      setDocument(loaded);
    })().catch(() => { if (isCurrent) setFailed(true); });
    return () => { isCurrent = false; void task?.destroy(); };
  }, [blob]);

  useLayoutEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller) return;
    const measure = () => setWidth(scroller.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(scroller);
    return () => observer.disconnect();
  }, [hasFailed]);

  useLayoutEffect(() => {
    const scroller = scrollerRef.current;
    const change = zoom / previousZoomRef.current;
    previousZoomRef.current = zoom;
    if (!scroller || change === 1) return;
    scroller.scrollTop = (scroller.scrollTop + scroller.clientHeight / 2) * change - scroller.clientHeight / 2;
    scroller.scrollLeft = (scroller.scrollLeft + scroller.clientWidth / 2) * change - scroller.clientWidth / 2;
  }, [zoom]);

  if (hasFailed) return <Notice isError text="This PDF could not be displayed. Save or share it to open it in another app." />;
  return <>
    <div ref={scrollerRef} tabIndex={0} role="region" aria-label="PDF pages" {...stylex.props(styles.scroller)}>
      {!document ? <p role="status" {...stylex.props(styles.status)}>Loading…</p>
        : width > 0 && Array.from({ length: document.numPages }, (_, index) => <PdfPage key={index} document={document} number={index + 1} width={width * zoom} ratio={ratio} scrollerRef={scrollerRef} />)}
    </div>
    <footer {...stylex.props(styles.controls)}>
      <IconButton label="Zoom out" disabled={zoomIndex === 0} onClick={() => setZoomIndex(value => value - 1)}><Minus size={22} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton>
      <span role="status" aria-label={`Zoom ${zoom * 100}%`} {...stylex.props(styles.zoom)}>{zoom * 100}%</span>
      <IconButton label="Zoom in" disabled={zoomIndex === ZOOM_LEVELS.length - 1} onClick={() => setZoomIndex(value => value + 1)}><Plus size={22} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton>
    </footer>
  </>;
}

function PdfPage({ document, number, width, ratio: initialRatio, scrollerRef }: { document: PDFDocumentProxy; number: number; width: number; ratio: number; scrollerRef: React.RefObject<HTMLDivElement | null> }) {
  const pageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [isNear, setNear] = useState(false);
  const [ratio, setRatio] = useState(initialRatio);
  const [hasFailed, setFailed] = useState(false);

  useEffect(() => {
    const page = pageRef.current;
    if (!page) return;
    const observer = new IntersectionObserver(entries => setNear(entries.at(-1)!.isIntersecting), { root: scrollerRef.current, rootMargin: '100% 0px' });
    observer.observe(page);
    return () => observer.disconnect();
  }, [scrollerRef]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!isNear || !canvas) return;
    let isCurrent = true;
    let cancel: (() => void) | undefined;
    void (async () => {
      const page = await document.getPage(number);
      if (!isCurrent) return;
      const natural = page.getViewport({ scale: 1 });
      setRatio(natural.height / natural.width);
      const sharpness = Math.min(window.devicePixelRatio, 3, Math.sqrt(MAX_CANVAS_PIXELS / (width * width * natural.height / natural.width)));
      const viewport = page.getViewport({ scale: width * sharpness / natural.width });
      canvas.width = Math.floor(viewport.width);
      canvas.height = Math.floor(viewport.height);
      const task = page.render({ canvas, viewport });
      cancel = () => task.cancel();
      await task.promise;
      if (isCurrent) setFailed(false);
    })().catch(() => { if (isCurrent) setFailed(true); });
    return () => {
      isCurrent = false;
      cancel?.();
      // An empty canvas gives its memory back while the page is far away.
      canvas.width = 0; canvas.height = 0;
    };
  }, [document, isNear, number, width]);

  return <div ref={pageRef} data-pdf-page={number} {...stylex.props(styles.page)} style={{ width, height: width * ratio }}>
    <canvas ref={canvasRef} role="img" aria-label={`Page ${number} of ${document.numPages}`} {...stylex.props(styles.canvas)} />
    {hasFailed && <p role="alert" {...stylex.props(styles.pageError)}>Page {number} could not be displayed.</p>}
  </div>;
}

const styles = stylex.create({
  scroller: { flex: 1, minHeight: 0, overflow: 'auto', overscrollBehavior: 'contain', display: 'flex', flexDirection: 'column', gap: PAGE_GAP, backgroundColor: tokens.surface },
  status: { margin: 'auto', color: tokens.muted, fontSize: '0.875rem' },
  page: { position: 'relative', flexShrink: 0, backgroundColor: '#fff' },
  canvas: { display: 'block', width: '100%', height: '100%' },
  pageError: { position: 'absolute', inset: 0, margin: 0, display: 'grid', placeItems: 'center', color: '#555', fontSize: '0.875rem' },
  controls: { display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 12, flexShrink: 0, padding: '8px 12px max(12px, var(--safe-bottom))' },
  zoom: { minWidth: 64, textAlign: 'center', fontSize: '0.8125rem', fontVariantNumeric: 'tabular-nums' },
});
