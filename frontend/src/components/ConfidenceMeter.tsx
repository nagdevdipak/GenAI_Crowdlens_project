interface ConfidenceMeterProps {
  outcome: "verdict" | "no_consensus";
  confidence: "low" | "medium" | "high" | null;
  agreementScore: number | null;
}

const CONFIDENCE_STYLES: Record<string, string> = {
  high: "border-[#C6F135]/40 bg-[#C6F135]/15 text-[#C6F135]",
  medium: "border-[#22D3EE]/40 bg-[#22D3EE]/15 text-[#22D3EE]",
  low: "border-[#F5B83D]/40 bg-[#F5B83D]/15 text-[#F5B83D]",
};

export function ConfidenceMeter({
  outcome,
  confidence,
  agreementScore,
}: ConfidenceMeterProps) {
  const pct =
    agreementScore !== null && Number.isFinite(agreementScore)
      ? Math.max(0, Math.min(100, Math.round(agreementScore * 100)))
      : null;

  const badgeClass =
    outcome === "no_consensus"
      ? "border-[#F45B69]/40 bg-[#F45B69]/15 text-[#F45B69]"
      : confidence
        ? CONFIDENCE_STYLES[confidence] ?? CONFIDENCE_STYLES.medium
        : "border-[#1F2A36] bg-[#0B0F14] text-[#8B98A5]";

  const label =
    outcome === "no_consensus"
      ? "NO CONSENSUS"
      : confidence
        ? `${confidence.toUpperCase()} CONFIDENCE`
        : "UNAVAILABLE";

  return (
    <div className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <p className="font-mono text-xs uppercase tracking-wider text-[#8B98A5]">
            Ensemble Convergence
          </p>
          <div className="mt-2 flex items-baseline gap-3">
            <span className="font-mono text-3xl font-bold text-[#E6EDF3]">
              {agreementScore !== null ? agreementScore.toFixed(3) : "—"}
            </span>
            {pct !== null && (
              <span className="font-mono text-sm text-[#8B98A5]">
                ({pct}% agreement)
              </span>
            )}
          </div>
        </div>
        <span
          className={`rounded border px-3 py-1 font-mono text-xs font-semibold tracking-wider ${badgeClass}`}
        >
          {label}
        </span>
      </div>

      <div className="mt-4 h-2 w-full overflow-hidden rounded-full bg-[#0B0F14]">
        <div
          className={`h-full transition-all ${
            outcome === "no_consensus"
              ? "bg-[#F45B69]"
              : confidence === "high"
                ? "bg-[#C6F135]"
                : "bg-[#22D3EE]"
          }`}
          style={{ width: `${pct ?? 0}%` }}
        />
      </div>
      <div className="mt-1.5 flex justify-between font-mono text-[11px] text-[#8B98A5]">
        <span>0.000</span>
        <span>0.800 threshold</span>
        <span>1.000</span>
      </div>
    </div>
  );
}
