import { useEffect, useState } from "react";
import {
  ApiClientError,
  BaselineReportResponse,
  CollectedItem,
  getBaselineReport,
} from "@/api/client";

interface BaselineReportProps {
  reportId: string;
  itemsById: Record<string, CollectedItem>;
  onDone?: () => void;
}

export function BaselineReport({
  reportId,
  itemsById,
  onDone,
}: BaselineReportProps) {
  const [report, setReport] = useState<BaselineReportResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timerId: ReturnType<typeof setInterval> | null = null;

    const stopPolling = () => {
      if (timerId !== null) {
        clearInterval(timerId);
        timerId = null;
      }
    };

    const poll = async () => {
      try {
        const res = await getBaselineReport(reportId);
        if (cancelled) return;
        setReport(res);
        setError(null);
        if (res.status === "done") {
          stopPolling();
          onDone?.();
        }
      } catch (err) {
        if (cancelled) return;
        const msg =
          err instanceof ApiClientError
            ? `[${err.code}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "Failed to fetch baseline report";
        setError(msg);
        stopPolling();
      }
    };

    void poll();
    timerId = setInterval(() => {
      void poll();
    }, 5000);

    return () => {
      cancelled = true;
      stopPolling();
    };
  }, [reportId, onDone]);

  return (
    <section className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-[#E6EDF3]">
            Baseline Grounding Report
          </h2>
          <p className="font-mono text-xs text-[#8B98A5]">
            Report ID: {reportId}
          </p>
        </div>
        {report?.verified && (
          <span className="rounded border border-emerald-700/60 bg-emerald-950/60 px-2.5 py-1 font-mono text-xs uppercase text-emerald-300">
            citation verified
          </span>
        )}
      </div>

      {error && (
        <div className="mt-4 rounded border border-[#F45B69]/50 bg-rose-950/40 p-3 font-mono text-sm text-[#F45B69]">
          {error}
        </div>
      )}

      {!error && (!report || report.status === "running") && (
        <p className="mt-4 font-mono text-sm text-[#22D3EE]">
          Analysis running — verifying citations...
        </p>
      )}

      {report?.status === "done" && report.summary && (
        <div className="mt-5 space-y-6">
          <div>
            <h3 className="font-mono text-xs uppercase tracking-wider text-[#8B98A5]">
              Sentiment Summary
            </h3>
            <div className="mt-2 grid grid-cols-3 gap-3">
              {(
                [
                  ["Positive", report.summary.sentiment.positive, "text-emerald-300"],
                  ["Neutral", report.summary.sentiment.neutral, "text-[#8B98A5]"],
                  ["Negative", report.summary.sentiment.negative, "text-[#F45B69]"],
                ] as const
              ).map(([label, val, color]) => (
                <div
                  key={label}
                  className="rounded border border-[#1F2A36] bg-[#0B0F14] p-3"
                >
                  <div className="font-mono text-xs text-[#8B98A5]">
                    {label}
                  </div>
                  <div className={`mt-1 font-mono text-xl font-semibold ${color}`}>
                    {Math.round(val * 100)}%
                  </div>
                </div>
              ))}
            </div>
          </div>

          {report.summary.key_entities.length > 0 && (
            <div>
              <h3 className="font-mono text-xs uppercase tracking-wider text-[#8B98A5]">
                Key Entities
              </h3>
              <div className="mt-2 flex flex-wrap gap-2">
                {report.summary.key_entities.map((entity) => (
                  <span
                    key={entity}
                    className="rounded border border-[#1F2A36] bg-[#0B0F14] px-2.5 py-1 font-mono text-xs text-[#E6EDF3]"
                  >
                    {entity}
                  </span>
                ))}
              </div>
            </div>
          )}

          <div>
            <h3 className="font-mono text-xs uppercase tracking-wider text-[#8B98A5]">
              Grounded Themes ({report.summary.themes.length})
            </h3>
            {report.summary.themes.length === 0 ? (
              <p className="mt-2 text-sm text-[#8B98A5]">
                No recurring themes identified.
              </p>
            ) : (
              <div className="mt-3 space-y-4">
                {report.summary.themes.map((theme) => (
                  <div
                    key={theme.label}
                    className="rounded border border-[#1F2A36] bg-[#0B0F14] p-4"
                  >
                    <div className="font-mono text-xs uppercase text-[#C6F135]">
                      {theme.label}
                    </div>
                    <p className="mt-1 text-sm text-[#E6EDF3]">{theme.claim}</p>
                    <div className="mt-3 space-y-1.5">
                      <div className="font-mono text-xs text-[#8B98A5]">
                        Citations:
                      </div>
                      <ul className="space-y-1.5">
                        {theme.citation_item_ids.map((cid) => {
                          const item = itemsById[cid];
                          return (
                            <li
                              key={cid}
                              className="flex flex-wrap items-baseline gap-2 text-xs"
                            >
                              {item ? (
                                <>
                                  <a
                                    href={item.url}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="font-mono text-[#22D3EE] underline hover:text-[#C6F135]"
                                  >
                                    [{item.source}] {item.url}
                                  </a>
                                  <span className="text-[#8B98A5]">
                                    “{item.text.slice(0, 120)}
                                    {item.text.length > 120 ? "…" : ""}”
                                  </span>
                                </>
                              ) : (
                                <span className="font-mono text-[#8B98A5]">
                                  item_id: {cid}
                                </span>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
