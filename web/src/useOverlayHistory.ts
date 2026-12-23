import { useEffectEvent, useLayoutEffect } from 'react';

/**
 * Gives an open overlay its own history entry, so going back closes it and leaves the chat untouched.
 * Returns the close action for the overlay's own button.
 */
export function useOverlayHistory(isOpen: boolean, onClose: () => void) {
  const close = useEffectEvent(onClose);
  useLayoutEffect(() => {
    if (!isOpen) return;
    const url = location.href;
    if (!history.state?.overlay) history.pushState({ ...history.state, overlay: true }, '');
    const onPop = (event: PopStateEvent) => {
      // Leaving the overlay is not a chat navigation. The other listeners would scroll the chat to its end.
      if (location.href === url) event.stopImmediatePropagation();
      close();
    };
    window.addEventListener('popstate', onPop, true);
    return () => window.removeEventListener('popstate', onPop, true);
  }, [isOpen]);
  return () => { if (history.state?.overlay) history.back(); else onClose(); };
}
