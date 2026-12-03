import { useEffect, useState } from "react";
import {
  ApiClientError,
  GroundingStatusResponse,
  getGroundingStatus,
} from "@/api/client";

interface ProgressPerSourceProps {
  jobId: string;
  onStatusChange?: (status: GroundingStatusResponse) => void;
}

export function ProgressPerSource({
  jobId,
  onStatusChange,
}: ProgressPerSourceProps) {
  const [data, setData] = useState<GroundingStatusResponse | null>(null);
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
        const res = await getGroundingStatus(jobId);
        if (cancelled) return;
        setData(res);
        setError(null);
        onStatusChange?.(res);
        if (res.status === "done" || res.status === "failed") {
          stopPolling();
        }
      } catch (err) {
        if (cancelled) return;
        const msg =
          err instanceof ApiClientError
            ? `[${err.code}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "Failed to fetch grounding status";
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
  }, [jobId, onStatusChange]);

  const statusBadgeColor =
    data?.status === "done"
      ? "bg-emerald-950/60 text-emerald-300 border-emerald-700/60"
      : data?.status === "failed" || error
        ? "bg-rose-950/60 text-[#F45B69] border-rose-700/60"
        : "bg-cyan-950/60 text-[#22D3EE] border-cyan-700/60";

  return (
    <section className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-[#E6EDF3]">
            Collector Progress
          </h2>
          <p className="font-mono text-xs text-[#8B98A5]">Job ID: {jobId}</p>
        </div>
        <span
          className={`rounded border px-2.5 py-1 font-mono text-xs uppercase ${statusBadgeColor}`}
        >
          {error ? "error" : (data?.status ?? "loading")}
        </span>
      </div>

      {error && (
        <div className="mt-4 rounded border border-[#F45B69]/50 bg-rose-950/40 p-3 font-mono text-sm text-[#F45B69]">
          {error}
        </div>
      )}

      {data?.status === "failed" && data.error && (
        <div className="mt-4 rounded border border-[#F45B69]/50 bg-rose-950/40 p-3 font-mono text-sm text-[#F45B69]">
          [{data.error.code}] {data.error.message}
        </div>
      )}

      {data?.progress ? (
        <div className="mt-4 space-y-3">
          {Object.entries(data.progress).map(([source, counts]) => {
            const target = counts.target > 0 ? counts.target : 0;
            const pct =
              target > 0
                ? Math.min(100, Math.round((counts.collected / target) * 100))
                : 0;
            return (
              <div key={source} className="space-y-1">
                <div className="flex items-center justify-between text-sm">
                  <span className="font-mono uppercase text-[#E6EDF3]">
                    {source}
                  </span>
                  <span className="font-mono text-xs text-[#8B98A5]">
                    {counts.collected} / {counts.target}
                  </span>
                </div>
                <div className="h-2 w-full overflow-hidden rounded bg-[#0B0F14]">
                  <div
                    className="h-full bg-[#22D3EE] transition-all duration-300"
                    style={{ width: `${pct}%` }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        !error && (
          <p className="mt-4 text-sm text-[#8B98A5]">
            Waiting for collector progress counters...
          </p>
        )
      )}
    </section>
  );
}
