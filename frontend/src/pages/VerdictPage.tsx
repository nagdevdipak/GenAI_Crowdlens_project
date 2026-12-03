import { useEffect, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import {
  ApiClientError,
  ProjectCostsResponse,
  ProjectDetail,
  SimulationStatusResponse,
  VerdictResponse,
  getProject,
  getProjectCosts,
  getProjectVerdict,
  getSimulationStatus,
} from "@/api/client";
import { ConfidenceMeter } from "@/components/ConfidenceMeter";
import { ObjectionList } from "@/components/ObjectionList";
import { VariantBars } from "@/components/VariantBars";

export function VerdictPage() {
  const { id: projectId } = useParams<{ id: string }>();
  const [searchParams] = useSearchParams();
  const simIdParam = searchParams.get("simulation_id");

  const [project, setProject] = useState<ProjectDetail | null>(null);
  const [simStatus, setSimStatus] = useState<SimulationStatusResponse | null>(
    null,
  );
  const [verdict, setVerdict] = useState<VerdictResponse | null>(null);
  const [costs, setCosts] = useState<ProjectCostsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    if (!projectId) return;

    let cancelled = false;
    let timerId: ReturnType<typeof setInterval> | null = null;

    const stopPolling = () => {
      if (timerId !== null) {
        clearInterval(timerId);
        timerId = null;
      }
    };

    const loadAll = async () => {
      try {
        const proj = await getProject(projectId);
        if (cancelled) return;
        setProject(proj);

        if (simIdParam && proj.status === "simulating") {
          try {
            const sim = await getSimulationStatus(simIdParam);
            if (!cancelled) setSimStatus(sim);
          } catch {
            // Non-fatal while polling
          }
        }

        const isTerminal =
          proj.status === "verdict_ready" || proj.status === "no_consensus";

        if (isTerminal) {
          const [vRes, cRes] = await Promise.all([
            getProjectVerdict(projectId),
            getProjectCosts(projectId).catch(() => null),
          ]);
          if (cancelled) return;
          setVerdict(vRes);
          setCosts(cRes);
          setError(null);
          setLoading(false);
          stopPolling();
          return;
        }

        if (proj.status === "halted_budget" || proj.status === "failed") {
          const cRes = await getProjectCosts(projectId).catch(() => null);
          if (cancelled) return;
          setCosts(cRes);
          setLoading(false);
          stopPolling();
          return;
        }

        // Check if a verdict already exists even if status hasn't refreshed
        try {
          const vRes = await getProjectVerdict(projectId);
          if (!cancelled) {
            setVerdict(vRes);
            setLoading(false);
            stopPolling();
            return;
          }
        } catch (err) {
          if (
            !(err instanceof ApiClientError && err.code === "NOT_FOUND") &&
            !cancelled
          ) {
            setError(
              err instanceof ApiClientError
                ? `[${err.code}] ${err.message}`
                : "Failed to load verdict",
            );
            setLoading(false);
            stopPolling();
            return;
          }
        }

        if (!cancelled) {
          setLoading(false);
        }
      } catch (err) {
        if (cancelled) return;
        const msg =
          err instanceof ApiClientError
            ? `[${err.code}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "Failed to load project";
        setError(msg);
        setLoading(false);
        stopPolling();
      }
    };

    void loadAll();
    timerId = setInterval(() => {
      void loadAll();
    }, 3000);

    return () => {
      cancelled = true;
      stopPolling();
    };
  }, [projectId, simIdParam]);

  return (
    <div className="min-h-screen bg-[#0B0F14] text-[#E6EDF3]">
      <div className="mx-auto max-w-4xl px-6 py-10">
        <header className="mb-8 flex flex-wrap items-center justify-between gap-4 border-b border-[#1F2A36] pb-5">
          <div>
            <p className="font-mono text-xs uppercase tracking-widest text-[#22D3EE]">
              CrowdLens // Decision Verdict
            </p>
            <h1 className="mt-1 font-serif text-3xl font-semibold text-[#E6EDF3]">
              {project ? project.name : "Verdict"}
            </h1>
            {project && (
              <p className="mt-1 text-sm text-[#8B98A5]">{project.question}</p>
            )}
          </div>
          <div className="flex items-center gap-2">
            {projectId && (
              <Link
                to={`/projects/${projectId}/grounding`}
                className="rounded border border-[#1F2A36] px-3 py-1.5 font-mono text-xs text-[#8B98A5] hover:border-[#22D3EE] hover:text-[#E6EDF3]"
              >
                Grounding
              </Link>
            )}
            <Link
              to="/"
              className="rounded border border-[#1F2A36] px-3 py-1.5 font-mono text-xs text-[#8B98A5] hover:border-[#22D3EE] hover:text-[#E6EDF3]"
            >
              Home
            </Link>
          </div>
        </header>

        {error && (
          <div className="mb-6 rounded border border-[#F45B69]/50 bg-[#F45B69]/10 p-4 font-mono text-xs text-[#F45B69]">
            {error}
          </div>
        )}

        {loading && !project && (
          <div className="rounded-lg border border-[#1F2A36] bg-[#121822] p-6 font-mono text-sm text-[#8B98A5]">
            Loading project status...
          </div>
        )}

        {project && project.status === "simulating" && !verdict && (
          <div className="space-y-4 rounded-lg border border-[#22D3EE]/40 bg-[#121822] p-6">
            <div className="flex items-center justify-between">
              <span className="font-mono text-sm font-semibold text-[#22D3EE]">
                Simulation Ensemble Running...
              </span>
              {simStatus && (
                <span className="font-mono text-xs text-[#8B98A5]">
                  Cost to date: ${simStatus.cost_to_date.toFixed(2)}
                </span>
              )}
            </div>
            {simStatus && simStatus.runs.length > 0 ? (
              <div className="space-y-2">
                {simStatus.runs.map((run) => (
                  <div
                    key={run.run_id}
                    className="flex items-center justify-between rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 font-mono text-xs"
                  >
                    <span className="text-[#E6EDF3]">
                      {run.variant_label} · run #{run.ensemble_index + 1}
                    </span>
                    <span className="text-[#8B98A5]">
                      {run.status} · round {run.current_round}/{run.total_rounds}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="font-mono text-xs text-[#8B98A5]">
                Polling adaptive 3→7 run ensemble every 3s...
              </p>
            )}
          </div>
        )}

        {project &&
          (project.status === "halted_budget" || project.status === "failed") &&
          !verdict && (
            <div className="rounded-lg border border-[#F45B69]/50 bg-[#F45B69]/10 p-6">
              <h2 className="font-mono text-sm font-semibold uppercase text-[#F45B69]">
                Project {project.status.replace("_", " ")}
              </h2>
              <p className="mt-2 text-sm text-[#E6EDF3]">
                {project.status === "halted_budget"
                  ? "Simulation stopped because project spend reached its configured cap."
                  : "Simulation failed upstream. Check server logs and grounding state."}
              </p>
            </div>
          )}

        {verdict && (
          <div className="space-y-6">
            <ConfidenceMeter
              outcome={verdict.outcome}
              confidence={verdict.confidence}
              agreementScore={verdict.agreement_score}
            />

            {verdict.outcome === "no_consensus" ? (
              <div className="rounded-lg border border-[#F5B83D]/50 bg-[#F5B83D]/10 p-5">
                <h2 className="font-serif text-xl font-semibold text-[#F5B83D]">
                  No Consensus Reached
                </h2>
                <p className="mt-2 text-sm text-[#E6EDF3]">
                  The ensemble reached 7 runs without achieving ≥80% agreement.
                  Per CrowdLens policy, no variant winner is presented.
                </p>
              </div>
            ) : (
              <>
                {verdict.ranked_variants &&
                  verdict.ranked_variants.length > 0 && (
                    <VariantBars variants={verdict.ranked_variants} />
                  )}

                {verdict.objections && verdict.objections.length > 0 && (
                  <ObjectionList objections={verdict.objections} />
                )}
              </>
            )}

            {verdict.risk_flags && verdict.risk_flags.length > 0 && (
              <div className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
                <h2 className="font-serif text-lg font-semibold text-[#E6EDF3]">
                  Risk Flags &amp; Caveats
                </h2>
                <ul className="mt-3 list-disc space-y-1.5 pl-5 text-sm text-[#F5B83D]">
                  {verdict.risk_flags.map((flag, idx) => (
                    <li key={idx}>{flag}</li>
                  ))}
                </ul>
              </div>
            )}

            {verdict.report_markdown && (
              <div className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
                <h2 className="font-serif text-lg font-semibold text-[#E6EDF3]">
                  Verdict Summary
                </h2>
                <pre className="mt-3 whitespace-pre-wrap font-sans text-sm leading-relaxed text-[#E6EDF3]">
                  {verdict.report_markdown}
                </pre>
              </div>
            )}

            {costs && (
              <div className="rounded-lg border border-[#1F2A36] bg-[#121822] p-4 font-mono text-xs text-[#8B98A5]">
                Spend: ${costs.total.toFixed(4)} / ${costs.cap.toFixed(2)} cap ·
                Remaining: ${costs.remaining.toFixed(4)}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
