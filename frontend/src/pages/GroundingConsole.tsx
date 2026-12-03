import { FormEvent, useCallback, useEffect, useState } from "react";
import { useParams, useSearchParams } from "react-router-dom";
import {
  ApiClientError,
  CollectedItem,
  GroundingStatusResponse,
  getGroundingItems,
  launchGrounding,
  startAnalysis,
} from "@/api/client";
import { BaselineReport } from "@/components/BaselineReport";
import { ItemsTable } from "@/components/ItemsTable";
import { ProgressPerSource } from "@/components/ProgressPerSource";

const AVAILABLE_SOURCES = ["reddit", "youtube"] as const;

export function GroundingConsole() {
  const { id: projectId } = useParams<{ id: string }>();
  const [searchParams, setSearchParams] = useSearchParams();

  const jobId = searchParams.get("job_id");
  const reportId = searchParams.get("report_id");

  const [keywordsInput, setKeywordsInput] = useState<string>("");
  const [selectedSources, setSelectedSources] = useState<string[]>([
    "reddit",
    "youtube",
  ]);
  const [timeWindowDays, setTimeWindowDays] = useState<number>(30);

  const [launching, setLaunching] = useState<boolean>(false);
  const [analyzing, setAnalyzing] = useState<boolean>(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [jobStatus, setJobStatus] = useState<GroundingStatusResponse | null>(
    null,
  );
  const [itemsById, setItemsById] = useState<Record<string, CollectedItem>>({});

  const handleStatusChange = useCallback((status: GroundingStatusResponse) => {
    setJobStatus(status);
  }, []);

  // Index collected items by item_id once grounding completes so report citations resolve reliably.
  useEffect(() => {
    if (!jobId || jobStatus?.status !== "done") return;

    let cancelled = false;
    const loadAllItems = async () => {
      const map: Record<string, CollectedItem> = {};
      let offset = 0;
      const limit = 200;

      while (!cancelled) {
        const page = await getGroundingItems(jobId, { offset, limit });
        for (const item of page.items) {
          map[item.item_id] = item;
        }
        offset += page.items.length;
        if (offset >= page.total || page.items.length === 0) {
          break;
        }
      }

      if (!cancelled) {
        setItemsById(map);
      }
    };

    void loadAllItems().catch(() => {
      // ItemsTable surfaces fetch errors directly; keep console resilient here.
    });

    return () => {
      cancelled = true;
    };
  }, [jobId, jobStatus?.status]);

  const toggleSource = (source: string) => {
    setSelectedSources((prev) =>
      prev.includes(source)
        ? prev.filter((s) => s !== source)
        : [...prev, source],
    );
  };

  const handleLaunch = async (e: FormEvent) => {
    e.preventDefault();
    if (!projectId) {
      setFormError("Missing project id in URL.");
      return;
    }

    const keywords = keywordsInput
      .split(",")
      .map((k) => k.trim())
      .filter(Boolean);

    if (keywords.length === 0) {
      setFormError("Enter at least one keyword.");
      return;
    }
    if (selectedSources.length === 0) {
      setFormError("Select at least one source.");
      return;
    }

    setLaunching(true);
    setFormError(null);
    setJobStatus(null);
    setItemsById({});

    try {
      const res = await launchGrounding(projectId, {
        keywords,
        sources: selectedSources,
        region: "global",
        languages: ["en"],
        time_window_days: timeWindowDays,
      });
      setSearchParams({ job_id: res.job_id });
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `[${err.code}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to launch grounding";
      setFormError(msg);
    } finally {
      setLaunching(false);
    }
  };

  const handleRunAnalysis = async () => {
    if (!jobId) return;
    setAnalyzing(true);
    setFormError(null);

    try {
      const res = await startAnalysis(jobId);
      setSearchParams({ job_id: jobId, report_id: res.report_id });
    } catch (err) {
      const msg =
        err instanceof ApiClientError
          ? `[${err.code}] ${err.message}`
          : err instanceof Error
            ? err.message
            : "Failed to start analysis";
      setFormError(msg);
    } finally {
      setAnalyzing(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#0B0F14] px-4 py-8 text-[#E6EDF3]">
      <div className="mx-auto max-w-5xl space-y-6">
        <header className="border-b border-[#1F2A36] pb-4">
          <div className="font-mono text-xs uppercase tracking-wider text-[#C6F135]">
            CrowdLens · Grounding Console
          </div>
          <h1 className="mt-1 text-2xl font-bold text-[#E6EDF3]">
            Real-Data Grounding
          </h1>
          <p className="mt-1 font-mono text-xs text-[#8B98A5]">
            Project ID: {projectId ?? "unknown"}
          </p>
        </header>

        <form
          onSubmit={handleLaunch}
          className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5 space-y-4"
        >
          <h2 className="text-lg font-semibold text-[#E6EDF3]">
            Launch Collection Job
          </h2>

          <div>
            <label
              htmlFor="keywords"
              className="block font-mono text-xs uppercase text-[#8B98A5]"
            >
              Keywords (comma-separated)
            </label>
            <input
              id="keywords"
              type="text"
              value={keywordsInput}
              onChange={(e) => setKeywordsInput(e.target.value)}
              placeholder="Nothing Phone 3, Nothing Phone 3 India"
              className="mt-1.5 w-full rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 text-sm text-[#E6EDF3] placeholder-[#8B98A5]/60 focus:border-[#22D3EE] focus:outline-none"
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <div>
              <span className="block font-mono text-xs uppercase text-[#8B98A5]">
                Sources
              </span>
              <div className="mt-2 flex gap-4">
                {AVAILABLE_SOURCES.map((source) => (
                  <label
                    key={source}
                    className="inline-flex items-center gap-2 text-sm text-[#E6EDF3]"
                  >
                    <input
                      type="checkbox"
                      checked={selectedSources.includes(source)}
                      onChange={() => toggleSource(source)}
                      className="h-4 w-4 rounded border-[#1F2A36] bg-[#0B0F14] accent-[#C6F135]"
                    />
                    <span className="font-mono uppercase">{source}</span>
                  </label>
                ))}
              </div>
            </div>

            <div>
              <label
                htmlFor="time-window"
                className="block font-mono text-xs uppercase text-[#8B98A5]"
              >
                Time Window (days)
              </label>
              <input
                id="time-window"
                type="number"
                min={1}
                max={365}
                value={timeWindowDays}
                onChange={(e) => setTimeWindowDays(Number(e.target.value) || 30)}
                className="mt-1.5 w-32 rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 font-mono text-sm text-[#E6EDF3] focus:border-[#22D3EE] focus:outline-none"
              />
            </div>
          </div>

          {formError && (
            <div className="rounded border border-[#F45B69]/50 bg-rose-950/40 p-3 font-mono text-sm text-[#F45B69]">
              {formError}
            </div>
          )}

          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              disabled={launching}
              className="rounded bg-[#C6F135] px-4 py-2 font-mono text-xs font-semibold uppercase text-[#0B0F14] transition hover:brightness-95 disabled:opacity-50"
            >
              {launching ? "Launching..." : "Launch Grounding"}
            </button>

            {jobId && jobStatus?.status === "done" && (
              <button
                type="button"
                onClick={handleRunAnalysis}
                disabled={analyzing}
                className="rounded border border-[#22D3EE] px-4 py-2 font-mono text-xs font-semibold uppercase text-[#22D3EE] transition hover:bg-[#22D3EE]/10 disabled:opacity-50"
              >
                {analyzing ? "Starting Analysis..." : "Run Baseline Analysis"}
              </button>
            )}
          </div>
        </form>

        {jobId && (
          <>
            <ProgressPerSource
              jobId={jobId}
              onStatusChange={handleStatusChange}
            />
            <ItemsTable jobId={jobId} refreshKey={jobStatus?.status} />
          </>
        )}

        {reportId && (
          <BaselineReport reportId={reportId} itemsById={itemsById} />
        )}
      </div>
    </div>
  );
}
