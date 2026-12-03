import { useState } from "react";
import type { VerdictObjection } from "@/api/client";

interface ObjectionListProps {
  objections: VerdictObjection[];
}

function formatDate(raw: string | null | undefined): string {
  if (!raw) return "unknown";
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return "unknown";
  return parsed.toISOString().slice(0, 10);
}

export function ObjectionList({ objections }: ObjectionListProps) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  if (objections.length === 0) {
    return null;
  }

  const toggle = (theme: string) => {
    setExpanded((prev) => ({ ...prev, [theme]: !prev[theme] }));
  };

  return (
    <div className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
      <h2 className="font-serif text-lg font-semibold text-[#E6EDF3]">
        Top Objections &amp; Evidence
      </h2>
      <div className="mt-4 space-y-3">
        {objections.map((obj) => {
          const isOpen = Boolean(expanded[obj.theme]);
          const realCount = obj.quotes.filter((q) => q.origin === "real").length;
          const simCount = obj.quotes.filter((q) => q.origin === "sim").length;

          return (
            <div
              key={obj.theme}
              className="rounded border border-[#1F2A36] bg-[#0B0F14]"
            >
              <button
                type="button"
                onClick={() => toggle(obj.theme)}
                className="flex w-full items-center justify-between px-4 py-3 text-left transition hover:bg-[#121822]/60"
              >
                <span className="font-medium text-[#E6EDF3]">{obj.theme}</span>
                <span className="flex items-center gap-2 font-mono text-xs text-[#8B98A5]">
                  {realCount > 0 && (
                    <span className="text-[#22D3EE]">{realCount} real</span>
                  )}
                  {simCount > 0 && (
                    <span className="text-[#A78BFA]">{simCount} sim</span>
                  )}
                  <span>{isOpen ? "Hide ▲" : "Quotes ▼"}</span>
                </span>
              </button>

              {isOpen && (
                <div className="space-y-2.5 border-t border-[#1F2A36] px-4 py-3">
                  {obj.quotes.map((quote, idx) => {
                    const isSim = quote.origin === "sim";
                    return (
                      <div
                        key={`${quote.origin}-${quote.ref}-${idx}`}
                        className="rounded border border-[#1F2A36] bg-[#121822] p-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          {isSim ? (
                            <span className="rounded border border-[#A78BFA]/50 bg-[#A78BFA]/15 px-2 py-0.5 font-mono text-[11px] font-semibold uppercase tracking-wider text-[#A78BFA]">
                              SIMULATED
                            </span>
                          ) : (
                            <div className="flex flex-wrap items-center gap-2 font-mono text-xs text-[#8B98A5]">
                              <span className="rounded border border-[#22D3EE]/40 bg-[#22D3EE]/10 px-2 py-0.5 uppercase text-[#22D3EE]">
                                {quote.source || "unknown"}
                              </span>
                              <span>{formatDate(quote.published_at)}</span>
                            </div>
                          )}

                          {!isSim && quote.url ? (
                            <a
                              href={quote.url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="font-mono text-xs text-[#22D3EE] underline hover:text-[#C6F135]"
                            >
                              Source link ↗
                            </a>
                          ) : (
                            <span className="font-mono text-[11px] text-[#8B98A5]">
                              ref: {quote.ref}
                            </span>
                          )}
                        </div>
                        <p className="mt-2 text-sm text-[#E6EDF3]">
                          “{quote.text}”
                        </p>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}
