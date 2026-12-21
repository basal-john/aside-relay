import './trail.css';

/** Decorative paper airplane and flight path. */
export function PlaneArt() {
  return (
    <svg className="trail-plane" focusable="false" aria-hidden="true" viewBox="0 0 390 130" preserveAspectRatio="none">
      <g fill="var(--trail-cloud)" opacity=".8">
        <path d="M220 98q4-15 19-12a22 22 0 0 1 43 0q14-3 19 12Z" />
        <path d="M319 36q2-9 13-8a17 17 0 0 1 33-2q12 0 13 10Z" />
      </g>
      <path stroke="var(--trail-flight-path)" strokeWidth="1.6" fill="none" strokeDasharray="4 5" d="M195 122C356 146 354 69 293 95S260 148 306 63" />
      <g transform="translate(255 16) rotate(-10 50 34)">
        <path fill="#4777da" d="M0 31L97 8L55 79L40 46Z" />
        <path fill="#1649a6" d="M40 46L35 70L97 8Z" />
        <path fill="var(--trail-plane-light)" d="M0 31L97 8L40 46Z" />
        <path fill="#86aaf9" d="M40 46L35 70L50 62Z" />
      </g>
    </svg>
  );
}

/** Decorative trail map for the inspiration pass. */
export function PassArt() {
  return (
    <svg className="trail-map" focusable="false" aria-hidden="true" viewBox="0 0 120 125">
      <g fill="none" stroke="var(--trail-contours)">
        <ellipse cx="56" cy="61" rx="9" ry="11.25" transform="rotate(33 56 61)" />
        <ellipse cx="56" cy="61" rx="16" ry="20.0" transform="rotate(33 56 61)" />
        <ellipse cx="56" cy="61" rx="23" ry="28.75" transform="rotate(33 56 61)" />
        <ellipse cx="56" cy="61" rx="30" ry="37.5" transform="rotate(33 56 61)" />
        <ellipse cx="56" cy="61" rx="37" ry="46.25" transform="rotate(33 56 61)" />
        <ellipse cx="56" cy="61" rx="44" ry="55.0" transform="rotate(33 56 61)" />
        <ellipse cx="56" cy="61" rx="51" ry="63.75" transform="rotate(33 56 61)" />
      </g>
      <path d="M25 98C-6 50 114 91 80 32" stroke="var(--trail-map-path)" strokeWidth="3" strokeDasharray="5 4" fill="none" />
      <circle cx="25" cy="98" r="6" fill="#fff" stroke="var(--trail-map-path)" strokeWidth="3" />
      <path d="M80 41Q53 10 80 6Q107 10 80 41" fill="var(--trail-pin)" />
      <circle cx="80" cy="19" r="5" fill="#fff" />
    </svg>
  );
}
