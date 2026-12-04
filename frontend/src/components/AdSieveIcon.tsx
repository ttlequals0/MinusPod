// The AdSieve mark reduced to bars in, a funnel and bars out; one color so it follows the theme and the disabled state.
export function AdSieveIcon({ className = 'h-4 w-5' }: { className?: string }) {
  return (
    <svg viewBox="0 0 200 160" className={`shrink-0 ${className}`} fill="currentColor" aria-hidden="true" focusable="false">
      <rect x="40" y="24" width="12" height="26" rx="6" />
      <rect x="66" y="12" width="12" height="38" rx="6" />
      <rect x="94" y="18" width="12" height="32" rx="6" />
      <rect x="122" y="10" width="12" height="40" rx="6" />
      <rect x="148" y="26" width="12" height="24" rx="6" />
      <path d="M22 62 H178 L122 108 V126 H78 V108 Z" stroke="currentColor" strokeWidth="8" strokeLinejoin="round" />
      <rect x="82" y="134" width="12" height="22" rx="6" />
      <rect x="106" y="134" width="12" height="16" rx="6" />
    </svg>
  );
}

// The icon and word both Share buttons show.
export function ShareButtonContent({ label = 'Share' }: { label?: string }) {
  return <><AdSieveIcon />{label}</>;
}
