/** QRM SEO Platform mark: a "Q" drawn as a magnifying glass. Used in the sidebar and on the sign-in screen. */
export default function Logo({ className = "h-5 w-5" }: { className?: string }) {
  return (
    <svg viewBox="0 0 32 32" className={className} fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" aria-hidden="true">
      <circle cx="15" cy="15" r="7" />
      <path d="M19.5 19.5L25 25" />
    </svg>
  );
}
