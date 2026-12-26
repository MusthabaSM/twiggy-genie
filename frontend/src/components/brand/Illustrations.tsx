/** Original editorial line-art illustration for empty cart & welcome states. */
export function EmptyCartIllustration({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 180 140" fill="none" aria-hidden="true" className={className}>
      <ellipse cx="90" cy="116" rx="56" ry="8" fill="#ECE8DF" />
      <path
        d="M68 48c0-6 5-8 5-14 0-4-2-6-4-8"
        stroke="#F4511E"
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeOpacity="0.65"
      />
      <path
        d="M90 44c0-7 6-9 6-16 0-5-2.5-7-4.5-9"
        stroke="#F4511E"
        strokeWidth="2.4"
        strokeLinecap="round"
      />
      <path
        d="M112 49c0-5 4.5-7 4.5-12 0-3.5-2-5.5-3.5-7"
        stroke="#F4511E"
        strokeWidth="2"
        strokeLinecap="round"
        strokeOpacity="0.55"
      />
      <path
        d="M118 65c8-11 22-11 27-8-2 10-12 18-24 17l-3-9Z"
        fill="#EEF8F1"
        stroke="#15803D"
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
      <path d="M121 71c6-5 13-9 20-11" stroke="#15803D" strokeWidth="1.4" strokeLinecap="round" />
      <path
        d="M36 66h108c0 27-19.5 46-54 46S36 93 36 66Z"
        fill="#FFFFFF"
        stroke="#1C1917"
        strokeWidth="2"
        strokeLinejoin="round"
      />
      <path d="M40 73h100" stroke="#FFE4D6" strokeWidth="4" strokeLinecap="round" />
      <rect
        x="32"
        y="61"
        width="116"
        height="9"
        rx="4.5"
        fill="#FAF9F6"
        stroke="#1C1917"
        strokeWidth="2"
      />
      <path
        d="M72 112h36l-3 5H75l-3-5Z"
        fill="#F4F1EB"
        stroke="#1C1917"
        strokeWidth="1.8"
        strokeLinejoin="round"
      />
      <path
        d="M42 36c.6 2.8 1.6 3.8 4.4 4.4-2.8.6-3.8 1.6-4.4 4.4-.6-2.8-1.6-3.8-4.4-4.4 2.8-.6 3.8-1.6 4.4-4.4Z"
        fill="#F4511E"
        fillOpacity="0.8"
      />
      <circle cx="144" cy="36" r="2.5" fill="#F97343" fillOpacity="0.65" />
    </svg>
  );
}

/**
 * Original editorial split-panel artwork with a short illustrative ordering chat.
 * Clearly labeled as an example preview — zero third-party photography or fake live activity.
 */
export function AuthHeroArtwork() {
  return (
    <div className="relative overflow-hidden rounded-[24px] border border-brand-200 bg-brand-50/85 p-5 sm:p-6">
      <div className="relative mx-auto max-w-[440px] rounded-[20px] border border-[#ECC7B1] bg-[#FFF9F2] p-4 shadow-[var(--shadow-soft)]">
        <div className="mb-3 flex items-center justify-between gap-2">
          <span className="text-[11px] font-semibold uppercase tracking-[0.06em] text-ink-muted">
            Example conversation
          </span>
          <span className="inline-flex items-center gap-1 rounded-full bg-success-soft px-2 py-0.5 text-[11px] font-semibold text-success">
            Veg · No peanuts listed
          </span>
        </div>

        {/* Sample user message */}
        <div className="mb-3 flex justify-end">
          <div className="max-w-[82%] rounded-[14px] rounded-tr-[4px] bg-ink px-3.5 py-2 text-[13px] leading-snug text-white">
            Spicy veg dinner under ₹300, arriving within 30 min.
          </div>
        </div>

        {/* Sample Genie response */}
        <div className="space-y-2.5">
          <div className="max-w-[92%] rounded-[14px] rounded-tl-[4px] border border-border bg-white px-3.5 py-2.5 text-[12.5px] leading-snug text-ink-secondary">
            <span className="font-semibold text-ink">Here are matching dishes</span> within your
            budget and 30-minute window — no peanuts listed in menu tags.
          </div>

          {/* Original compact food motif */}
          <div className="flex items-center gap-3 rounded-[14px] border border-[#ECC7B1] bg-white px-3 py-2.5">
            <svg viewBox="0 0 64 64" fill="none" aria-hidden="true" className="h-12 w-12 shrink-0">
              <rect width="64" height="64" rx="12" fill="#FFF4E8" />
              <ellipse
                cx="32"
                cy="40"
                rx="21"
                ry="11"
                fill="#FFFFFF"
                stroke="#F4CEAD"
                strokeWidth="2"
              />
              <path
                d="M16 40 44 21c3-2 7 2 5 5L24 46c-4 2-10-3-8-6Z"
                fill="#E8A95A"
                stroke="#9A3412"
                strokeWidth="1.6"
              />
              <circle cx="19" cy="31" r="4" fill="#FFFFFF" stroke="#15803D" strokeWidth="1.4" />
              <circle cx="43" cy="42" r="3.5" fill="#FFE4D6" stroke="#C2360C" strokeWidth="1.4" />
            </svg>
            <div className="min-w-0 flex-1">
              <p className="truncate text-[13px] font-semibold text-ink">
                Crispy Mysore-style dosa
              </p>
              <p className="text-[11.5px] text-ink-muted">
                Representative illustration · All-inclusive price
              </p>
            </div>
            <span className="shrink-0 rounded-full bg-brand-50 px-2.5 py-1 text-[12px] font-bold text-brand-800 tabular-nums">
              Under ₹300
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}
