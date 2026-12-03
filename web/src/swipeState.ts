/** A closed tray stays invisible even where the rounded foreground leaves gaps. */
export function swipeVisibility(isOpen: boolean, isDragging: boolean, isClosing: boolean) {
  return isOpen || isDragging || isClosing ? 'visible' : 'hidden';
}
