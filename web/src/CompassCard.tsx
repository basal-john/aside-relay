import { useId, useState } from 'react';
import { ChevronDown, Mic } from 'lucide-react';
import { readCompassOpen, saveCompassOpen, type HomeCompass } from './compass';

export type CompassCardProps = {
  compass: HomeCompass;
  onCheckIn: (prompt: string, skill?: string) => void;
};

/** "Tonight" card on the Personal home: one sentence, more on request. Open state kept per calendar day. */
export function CompassCard({ compass, onCheckIn }: CompassCardProps) {
  const [open, setOpen] = useState(() => readCompassOpen());
  const moreId = useId();

  function toggle(next = !open) {
    setOpen(next);
    saveCompassOpen(next);
  }

  return <section className="v6-compass" data-open={open || undefined} aria-label={compass.title}>
    <div className="v6-compass-head">
      <h2 className="v6-compass-title">{compass.title}</h2>
      <button
        type="button"
        className="v6-compass-checkin"
        onClick={() => onCheckIn(compass.checkIn.prompt, compass.checkIn.skill)}
      >
        <Mic size={14} strokeWidth={1.8} aria-hidden="true" />
        <span>{compass.checkIn.label}</span>
      </button>
      <button
        type="button"
        className="v6-compass-toggle"
        aria-expanded={open}
        aria-controls={moreId}
        aria-label={`${compass.title}, show ${open ? 'less' : 'more'}`}
        onClick={() => toggle()}
      >
        <ChevronDown size={16} strokeWidth={1.8} aria-hidden="true" />
      </button>
    </div>
    <p className="v6-compass-move" onClick={() => { if (!open) toggle(true); }}>{compass.move}</p>
    <div className="v6-compass-more" id={moreId} hidden={!open}>
      {open && <>
        {compass.lines.map(line => <p key={line}>{line}</p>)}
        {compass.week && <p className="v6-compass-week">{compass.week}</p>}
        <button type="button" className="v6-compass-hide" onClick={() => toggle(false)}>Hide</button>
      </>}
    </div>
  </section>;
}
