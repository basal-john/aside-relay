import { useState } from 'react';
import * as stylex from '@stylexjs/stylex';
import { tokens } from './tokens.stylex';

/** A decorative portrait beside the visible sender name. */
export function Avatar({ name, photo }: { name: string; photo?: string }) {
  const [failedPhoto, setFailedPhoto] = useState<string>();
  return <span aria-hidden="true" {...stylex.props(styles.circle)}>
    {photo && photo !== failedPhoto
      ? <img alt="" src={photo} {...stylex.props(styles.photo)} onError={() => setFailedPhoto(photo)} />
      : name.slice(0, 1)}
  </span>;
}

const styles = stylex.create({
  circle: { width: 32, height: 32, flexShrink: 0, overflow: 'hidden', borderRadius: '50%', display: 'grid', placeItems: 'center', backgroundColor: tokens.bubble, color: tokens.text, fontSize: '.8125rem', fontWeight: 650 },
  photo: { width: '100%', height: '100%', objectFit: 'cover' },
});
