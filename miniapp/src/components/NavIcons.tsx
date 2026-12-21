import { OmnitrixLogo } from './OmnitrixLogo';

export function NavFeedIcon({ active }: { active: boolean }) {
  if (active) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path
          d="M4.5 6.5C4.5 4.84315 5.84315 3.5 7.5 3.5H16.5C18.1569 3.5 19.5 4.84315 19.5 6.5V14.5C19.5 16.1569 18.1569 17.5 16.5 17.5H10.8L6.6 20.5C6.1 20.85 5.4 20.49 5.4 19.87V17.4C4.85 16.85 4.5 16.05 4.5 15.1V6.5Z"
          fill="#111111"
        />
        <line x1="8.5" y1="8.75" x2="15.5" y2="8.75" stroke="#FFFFFF" strokeWidth="1.9" strokeLinecap="round" />
        <line x1="8.5" y1="12.5" x2="13.2" y2="12.5" stroke="#FFFFFF" strokeWidth="1.9" strokeLinecap="round" />
      </svg>
    );
  }
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M5 6.8C5 5.25 6.25 4 7.8 4H16.2C17.75 4 19 5.25 19 6.8V14.2C19 15.75 17.75 17 16.2 17H10.7L6.5 20V17C5.65 16.75 5 15.95 5 15V6.8Z"
        stroke="#9CA3AF"
        strokeWidth="1.85"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <line x1="8.8" y1="9" x2="15.2" y2="9" stroke="#9CA3AF" strokeWidth="1.85" strokeLinecap="round" />
      <line x1="8.8" y1="12.5" x2="13" y2="12.5" stroke="#9CA3AF" strokeWidth="1.85" strokeLinecap="round" />
    </svg>
  );
}

export function NavCampusIcon({ active }: { active: boolean }) {
  if (active) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path
          d="M3.5 6.4C3.5 5.1 4.55 4.1 5.85 4.2C8.1 4.35 10.35 5.05 12 6.25C13.65 5.05 15.9 4.35 18.15 4.2C19.45 4.1 20.5 5.1 20.5 6.4V17.4C20.5 18.55 19.6 19.45 18.45 19.55C16.15 19.75 13.8 20.35 12 21.35C10.2 20.35 7.85 19.75 5.55 19.55C4.4 19.45 3.5 18.55 3.5 17.4V6.4Z"
          fill="#111111"
        />
        <line x1="12" y1="6.6" x2="12" y2="20.6" stroke="#FFFFFF" strokeWidth="1.9" strokeLinecap="round" />
        <line x1="6.7" y1="9.6" x2="9.6" y2="10.2" stroke="#FFFFFF" strokeWidth="1.7" strokeLinecap="round" />
        <line x1="17.3" y1="9.6" x2="14.4" y2="10.2" stroke="#FFFFFF" strokeWidth="1.7" strokeLinecap="round" />
      </svg>
    );
  }
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path
        d="M4 6.5C4 5.45 4.85 4.65 5.9 4.7C8.1 4.85 10.3 5.5 12 6.7C13.7 5.5 15.9 4.85 18.1 4.7C19.15 4.65 20 5.45 20 6.5V17.2C20 18.2 19.2 18.95 18.2 19.05C16.05 19.25 13.8 19.85 12 20.8C10.2 19.85 7.95 19.25 5.8 19.05C4.8 18.95 4 18.2 4 17.2V6.5Z"
        stroke="#9CA3AF"
        strokeWidth="1.85"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <line x1="12" y1="6.8" x2="12" y2="20.5" stroke="#9CA3AF" strokeWidth="1.85" strokeLinecap="round" />
    </svg>
  );
}

export function NavFundsIcon({ active }: { active: boolean }) {
  if (active) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <rect x="3.5" y="5.5" width="17" height="13.5" rx="3.8" fill="#111111" />
        <line x1="6.8" y1="9.2" x2="14.2" y2="9.2" stroke="#FFFFFF" strokeWidth="1.8" strokeLinecap="round" />
        <rect x="14.8" y="11.4" width="5.7" height="3.8" rx="1.9" fill="#FFFFFF" />
        <circle cx="16.9" cy="13.3" r="1.05" fill="#111111" />
      </svg>
    );
  }
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect
        x="4"
        y="6"
        width="16"
        height="12.5"
        rx="3.4"
        stroke="#9CA3AF"
        strokeWidth="1.85"
        strokeLinejoin="round"
      />
      <path
        d="M20 10.5H15.8C14.7 10.5 13.8 11.4 13.8 12.5C13.8 13.6 14.7 14.5 15.8 14.5H20"
        stroke="#9CA3AF"
        strokeWidth="1.85"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="16.2" cy="12.5" r="0.85" fill="#9CA3AF" />
    </svg>
  );
}

/** EC Tab Icon — uses exact user-provided OmnitrixLogo SVG unchanged. */
export function NavPlumberIcon({ active }: { active: boolean }) {
  return (
    <span
      className={`relative inline-flex items-center justify-center rounded-full transition-all duration-150 ${
        active
          ? 'ring-2 ring-[#22C55E] ring-offset-2 ring-offset-[#F5F5F7] opacity-100 scale-105'
          : 'opacity-55 grayscale-[35%]'
      }`}
    >
      <OmnitrixLogo size={24} />
    </span>
  );
}

/** Owner Tab Icon — exact user-provided OmnitrixLogo SVG inside external red accent ring. */
export function NavOwnerIcon({ active }: { active: boolean }) {
  return (
    <span
      className={`relative inline-flex items-center justify-center rounded-full transition-all duration-150 ${
        active
          ? 'ring-2 ring-[#EF4444] ring-offset-2 ring-offset-[#F5F5F7] opacity-100 scale-105'
          : 'ring-1 ring-[#EF4444]/40 ring-offset-1 ring-offset-[#F5F5F7] opacity-60'
      }`}
    >
      <OmnitrixLogo size={22} />
      <span
        aria-hidden="true"
        className="absolute -top-0.5 -right-0.5 h-2 w-2 rounded-full bg-[#EF4444] ring-1 ring-[#F5F5F7]"
      />
    </span>
  );
}

export function NavProfileIcon({ active }: { active: boolean }) {
  if (active) {
    return (
      <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <circle cx="12" cy="12" r="9.5" fill="#111111" />
        <circle cx="12" cy="9.2" r="3" fill="#FFFFFF" />
        <path
          d="M7.1 17.6C8.1 15.2 9.9 14.1 12 14.1C14.1 14.1 15.9 15.2 16.9 17.6"
          stroke="#FFFFFF"
          strokeWidth="2.2"
          strokeLinecap="round"
        />
      </svg>
    );
  }
  return (
    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="9" stroke="#9CA3AF" strokeWidth="1.85" />
      <circle cx="12" cy="9.3" r="2.7" stroke="#9CA3AF" strokeWidth="1.85" />
      <path
        d="M7.6 17.4C8.6 15.4 10.1 14.5 12 14.5C13.9 14.5 15.4 15.4 16.4 17.4"
        stroke="#9CA3AF"
        strokeWidth="1.85"
        strokeLinecap="round"
      />
    </svg>
  );
}
