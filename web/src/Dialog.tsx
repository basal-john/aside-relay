import type { ComponentProps, ReactNode } from 'react';
import { useContext, useEffectEvent, useLayoutEffect, useRef, useState } from 'react';
import { Dialog as BaseDialog } from '@base-ui/react/dialog';
import * as stylex from '@stylexjs/stylex';
import { ChevronLeft, X } from 'lucide-react';
import { animate, usePresence } from 'motion/react';
import { IconButton, ICON_STROKE, resolveDialogReturnFocus, styles as ui } from './ui';
import { tokens } from './tokens.stylex';
import { TabBar, TabContext, useIsPhone } from './TabBar';

export function Dialog({ title, description, back, headerMeta, closeLabel, children, onClose, initialFocus }: { title: string; description?: string; back?: { label: string; onClick: () => void }; headerMeta?: ReactNode; closeLabel?: string; children: ReactNode; onClose: () => void; initialFocus?: BaseDialog.Popup.Props['initialFocus'] }) {
  const [isPresent, safeToRemove] = usePresence();
  const [portalContainer, setPortalContainer] = useState<HTMLElement | undefined>(findPortalContainer);
  const [returnFocus] = useState(() => document.activeElement instanceof HTMLElement ? document.activeElement : null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const headerRef = useRef<HTMLDivElement>(null);
  const previousTitleRef = useRef(title);
  const [popup, setPopup] = useState<HTMLDivElement | null>(null);
  const tabs = useContext(TabContext);
  const isPhone = useIsPhone();
  const isPage = !!tabs && isPhone;
  const isSheet = !tabs && isPhone;
  const closeFromSwipe = useEffectEvent(onClose);
  useLayoutEffect(() => {
    if (previousTitleRef.current === title) return;
    previousTitleRef.current = title;
    const header = headerRef.current;
    const target = [...header?.querySelectorAll<HTMLElement>('button') ?? []].find(button => button.getClientRects().length > 0) ?? header?.querySelector<HTMLElement>('[data-dialog-title]');
    target?.focus({ preventScroll: true });
  }, [title]);
  useLayoutEffect(() => {
    setPortalContainer(findPortalContainer());
  }, []);
  useLayoutEffect(() => {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const resize = () => {
      viewportRef.current?.style.setProperty('--dialog-height', viewport.height + 'px');
      viewportRef.current?.style.setProperty('--dialog-top', viewport.offsetTop + 'px');
    };
    resize();
    viewport.addEventListener('resize', resize);
    viewport.addEventListener('scroll', resize);
    return () => { viewport.removeEventListener('resize', resize); viewport.removeEventListener('scroll', resize); };
  }, [portalContainer]);

  useLayoutEffect(() => {
    if (!isPresent || !isSheet || !popup) return;
    const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
    let gesture: { id: number; y: number; time: number; velocity: number } | undefined;
    let offset = 0;
    let returnAnimation: ReturnType<typeof animate> | undefined;
    const setOffset = (value: number) => {
      offset = Math.max(0, value);
      if (offset === 0) popup.style.removeProperty('translate');
      else popup.style.translate = `0 ${offset}px`;
    };
    const start = (event: PointerEvent) => {
      if (gesture || event.pointerType !== 'touch' || !(event.target instanceof Element) || !event.target.closest('[data-sheet-grip]')) return;
      if (returnAnimation) {
        const grabbedOffset = offset;
        returnAnimation.stop();
        returnAnimation = undefined;
        setOffset(grabbedOffset);
      }
      gesture = { id: event.pointerId, y: event.clientY - offset, time: event.timeStamp, velocity: 0 };
    };
    const move = (event: PointerEvent) => {
      if (!gesture || event.pointerId !== gesture.id) return;
      const nextOffset = Math.max(0, event.clientY - gesture.y);
      gesture.velocity = 1000 * (nextOffset - offset) / Math.max(1, event.timeStamp - gesture.time);
      gesture.time = event.timeStamp;
      setOffset(nextOffset);
    };
    const finish = (event: PointerEvent) => {
      if (!gesture || event.pointerId !== gesture.id) return;
      const released = event.type === 'pointerup';
      const releaseVelocity = released && event.timeStamp - gesture.time < 80 ? gesture.velocity : 0;
      gesture = undefined;
      if (released && offset > 96) {
        setOffset(0);
        closeFromSwipe();
      } else if (reducedMotion.matches || offset === 0) {
        setOffset(0);
      } else {
        const velocityLimit = offset * 12;
        const velocity = Math.max(-velocityLimit, Math.min(velocityLimit, releaseVelocity));
        returnAnimation = animate(offset, 0, {
          type: 'spring', stiffness: 480, damping: 44, velocity, restDelta: .5, restSpeed: 10,
          onUpdate: setOffset,
          onComplete: () => { setOffset(0); returnAnimation = undefined; },
        });
      }
    };
    popup.addEventListener('pointerdown', start);
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', finish);
    window.addEventListener('pointercancel', finish);
    return () => {
      popup.removeEventListener('pointerdown', start);
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', finish);
      window.removeEventListener('pointercancel', finish);
      returnAnimation?.stop();
      setOffset(0);
    };
  }, [isPresent, isSheet, popup]);

  if (!portalContainer) return undefined;
  return <BaseDialog.Root open={isPresent} onOpenChange={isOpen => { if (!isOpen && isPresent) onClose(); }} onOpenChangeComplete={isOpen => { if (!isOpen) safeToRemove?.(); }}>
    <BaseDialog.Portal container={portalContainer}>
      <BaseDialog.Backdrop data-app-dialog-backdrop="" {...stylex.props(styles.backdrop)} />
      <BaseDialog.Viewport ref={viewportRef} {...stylex.props(styles.viewport, isSheet && styles.sheetViewport, isPage && styles.pageViewport)}>
        <BaseDialog.Popup ref={setPopup} data-app-dialog="" data-dialog-variant={isPage ? 'page' : isSheet ? 'sheet' : 'card'} {...stylex.props(styles.popup, isSheet && styles.sheetPopup, isPage && styles.pagePopup)} initialFocus={initialFocus} onKeyDown={event => { if (event.key === 'Tab') event.stopPropagation(); }} finalFocus={() => {
          if (portalContainer instanceof HTMLDialogElement && portalContainer.open) return returnFocus?.isConnected && portalContainer.contains(returnFocus) ? returnFocus : portalContainer.querySelector<HTMLElement>('button:not([data-overlay-backdrop]):not(:disabled)');
          return resolveDialogReturnFocus(returnFocus, title);
        }}>
          {isSheet && <div data-sheet-grip="" aria-hidden="true" {...stylex.props(styles.grip)}><span {...stylex.props(styles.gripBar)} /></div>}
          <div ref={headerRef} data-app-dialog-header="" data-sheet-grip={isSheet ? '' : undefined} {...stylex.props(isPage ? ui.pageHeader : styles.header, isSheet && styles.sheetHeader)}>
            {back && <IconButton label={back.label} onClick={back.onClick}><ChevronLeft size={22} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton>}
            <div {...stylex.props(styles.heading)}>
              <BaseDialog.Title data-dialog-title="" tabIndex={-1} {...stylex.props(isPage ? ui.pageTitle : styles.title)}>{title}</BaseDialog.Title>
              {description && <BaseDialog.Description {...stylex.props(styles.subtitle)}>{description}</BaseDialog.Description>}
            </div>
            {isPage && headerMeta}
            {closeLabel
              ? <BaseDialog.Close render={<button type="button" {...stylex.props(styles.closePill)}>{closeLabel}</button>} />
              : <BaseDialog.Close render={<IconButton label="Close"><X size={22} strokeWidth={ICON_STROKE} aria-hidden="true" /></IconButton>} />}
          </div>
          <div key={title} data-app-dialog-body="" {...stylex.props(styles.body, isPage && styles.pageBody)}><TabContext.Provider value={undefined}>{children}</TabContext.Provider></div>
          {isPage && <TabBar />}
        </BaseDialog.Popup>
      </BaseDialog.Viewport>
    </BaseDialog.Portal>
  </BaseDialog.Root>;
}

function findPortalContainer() {
  return [...document.querySelectorAll<HTMLDialogElement>('dialog[open]')].filter(dialog => getComputedStyle(dialog).pointerEvents !== 'none').at(-1) ?? document.body;
}

export function DialogDescription({ className, ...props }: Omit<ComponentProps<typeof BaseDialog.Description>, 'className'> & { className?: string }) {
  return <BaseDialog.Description {...props} className={[stylex.props(styles.description).className, className].filter(Boolean).join(' ')} />;
}

export function DialogActions({ children }: { children: ReactNode }) {
  return <div {...stylex.props(styles.actions)}>{children}</div>;
}

const styles = stylex.create({
  backdrop: { position: 'fixed', inset: 0, zIndex: 20, backgroundColor: tokens.scrim },
  viewport: { position: 'fixed', top: 'var(--dialog-top, 0px)', left: 0, width: '100%', height: 'var(--dialog-height, 100dvh)', zIndex: 21, display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 'max(16px, var(--safe-top)) max(16px, var(--safe-right)) max(16px, var(--safe-bottom)) max(16px, var(--safe-left))', overflow: 'hidden', pointerEvents: 'none' },
  popup: { display: 'flex', flexDirection: 'column', width: '100%', maxWidth: 420, maxHeight: '100%', borderRadius: 24, backgroundColor: tokens.surface, color: tokens.text, borderWidth: 1, borderStyle: 'solid', borderColor: tokens.border, boxShadow: '0 20px 80px rgb(0 0 0 / .3)', overflow: 'hidden', pointerEvents: 'auto' },
  header: { display: 'flex', flexShrink: 0, alignItems: 'center', justifyContent: 'space-between', gap: 12, padding: '22px 22px 16px' },
  heading: { flex: 1, minWidth: 0 },
  subtitle: { margin: '4px 0 0', fontSize: '.8125rem', lineHeight: 1.5, color: tokens.muted, overflowWrap: 'anywhere' },
  body: { minHeight: 0, minWidth: 0, padding: '0 22px 22px', overflowY: 'auto', overscrollBehavior: 'contain' },
  title: { fontSize: '1.125rem', fontWeight: 650, lineHeight: 1.3, margin: 0, minWidth: 0 },
  description: { fontSize: '0.875rem', lineHeight: 1.6, color: tokens.muted, margin: '0 0 16px', overflowWrap: 'anywhere' },
  sheetViewport: { alignItems: 'flex-end', padding: '0 var(--safe-right) 0 var(--safe-left)' },
  sheetPopup: { maxWidth: 'none', maxHeight: 'calc(100% - max(24px, var(--safe-top)))', borderWidth: 0, borderBottomLeftRadius: 0, borderBottomRightRadius: 0, borderTopLeftRadius: 28, borderTopRightRadius: 28, backgroundColor: tokens.canvas, paddingBottom: 'var(--safe-bottom)', boxShadow: '0 -10px 40px rgb(0 0 0 / .18)' },
  grip: { display: 'flex', justifyContent: 'center', alignItems: 'center', height: 22, flexShrink: 0, touchAction: 'none', cursor: 'grab' },
  gripBar: { width: 36, height: 5, borderRadius: 999, backgroundColor: tokens.controlBorder },
  sheetHeader: { paddingTop: 4, touchAction: 'none' },
  pageViewport: { padding: 0, top: 0, height: '100dvh' },
  pagePopup: { position: 'relative', width: '100%', maxWidth: 'none', height: '100%', maxHeight: 'none', borderRadius: 0, borderWidth: 0, boxShadow: 'none', backgroundColor: tokens.canvas },
  pageBody: { flex: 1, padding: '0 max(14px, var(--safe-right)) 16px max(14px, var(--safe-left))' },
  actions: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', justifyContent: 'flex-end', gap: 8, marginTop: 20 },
  closePill: { flexShrink: 0, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', minWidth: 44, minHeight: 36, padding: '0 16px', borderWidth: 0, borderRadius: 999, backgroundColor: { default: tokens.accentSoft, ':hover': tokens.hover }, color: tokens.indicator, fontSize: '0.875rem', fontWeight: 600, lineHeight: 1 },
});
