import type { RankedVariant } from "@/api/client";

interface VariantBarsProps {
  variants: RankedVariant[];
}

const DIRECTION_STYLES: Record<RankedVariant["direction"], string> = {
  support: "border-[#C6F135]/40 bg-[#C6F135]/15 text-[#C6F135]",
  neutral: "border-[#F5B83D]/40 bg-[#F5B83D]/15 text-[#F5B83D]",
  oppose: "border-[#F45B69]/40 bg-[#F45B69]/15 text-[#F45B69]",
};

const BAR_STYLES: Record<RankedVariant["direction"], string> = {
  support: "bg-[#C6F135]",
  neutral: "bg-[#F5B83D]",
  oppose: "bg-[#F45B69]",
};

export function VariantBars({ variants }: VariantBarsProps) {
  if (variants.length === 0) {
    return null;
  }

  return (
    <div className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
      <h2 className="font-serif text-lg font-semibold text-[#E6EDF3]">
        Ranked Decision Variants
      </h2>
      <div className="mt-4 space-y-4">
        {variants.map((variant, idx) => {
          const hasSupport =
            variant.support !== null &&
            variant.support !== undefined &&
            Number.isFinite(variant.support);
          const supportPct = hasSupport
            ? Math.max(0, Math.min(100, Math.round((variant.support as number) * 100)))
            : null;

          return (
            <div
              key={variant.variant_id}
              className="rounded border border-[#1F2A36] bg-[#0B0F14] p-4"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <span className="font-mono text-xs text-[#8B98A5]">
                    #{idx + 1}
                  </span>
                  <span className="font-medium text-[#E6EDF3]">
                    {variant.label}
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  {supportPct !== null && (
                    <span className="font-mono text-xs text-[#E6EDF3]">
                      {supportPct}% support
                    </span>
                  )}
                  <span
                    className={`rounded border px-2 py-0.5 font-mono text-xs uppercase ${
                      DIRECTION_STYLES[variant.direction]
                    }`}
                  >
                    {variant.direction}
                  </span>
                </div>
              </div>

              {supportPct !== null ? (
                <div className="mt-3 h-2 w-full overflow-hidden rounded-full bg-[#121822]">
                  <div
                    className={`h-full ${BAR_STYLES[variant.direction]}`}
                    style={{ width: `${supportPct}%` }}
                  />
                </div>
              ) : (
                <p className="mt-2 font-mono text-xs text-[#8B98A5]">
                  Direction-only result (runs did not report support magnitude).
                </p>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
