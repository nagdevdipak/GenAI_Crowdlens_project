import { FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  ApiClientError,
  createProject,
  createWorkspace,
  launchGrounding,
  listWorkspaces,
  uploadSeed,
} from "@/api/client";

const AVAILABLE_SOURCES = ["reddit", "youtube"] as const;

export function NewProjectWizard() {
  const navigate = useNavigate();

  const [step, setStep] = useState<1 | 2 | 3>(1);

  // Step 1: project & seed
  const [name, setName] = useState("");
  const [question, setQuestion] = useState("");
  const [spendCapUsd, setSpendCapUsd] = useState("25");
  const [seedFile, setSeedFile] = useState<File | null>(null);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [uploadedFileKey, setUploadedFileKey] = useState<string | null>(null);
  const [seedPreview, setSeedPreview] = useState<string | null>(null);

  // Step 2: grounding config
  const [selectedSources, setSelectedSources] = useState<string[]>([
    "reddit",
    "youtube",
  ]);
  const [keywordsInput, setKeywordsInput] = useState("");
  const [timeWindowDays, setTimeWindowDays] = useState(30);

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const formatError = (err: unknown, fallback: string): string => {
    if (err instanceof ApiClientError) {
      return `[${err.code}] ${err.message}`;
    }
    return err instanceof Error ? err.message : fallback;
  };

  const toggleSource = (src: string) => {
    setSelectedSources((prev) =>
      prev.includes(src) ? prev.filter((s) => s !== src) : [...prev, src],
    );
  };

  const handleStep1Submit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    const trimmedName = name.trim();
    const trimmedQuestion = question.trim();
    const parsedCap = Number(spendCapUsd);

    if (!trimmedName || !trimmedQuestion) {
      setError("Project name and decision question are required.");
      return;
    }
    if (!Number.isFinite(parsedCap) || parsedCap <= 0) {
      setError("Budget cap must be a positive USD amount.");
      return;
    }

    setBusy(true);
    try {
      let pid = projectId;
      if (!pid) {
        const workspaces = await listWorkspaces();
        const ws =
          workspaces[0] ?? (await createWorkspace("Default Workspace"));
        const created = await createProject(ws.id, {
          name: trimmedName,
          question: trimmedQuestion,
          spend_cap_usd: parsedCap,
        });
        pid = created.id;
        setProjectId(pid);
      }

      if (seedFile) {
        const fileKey = `${seedFile.name}:${seedFile.size}:${seedFile.lastModified}`;
        if (uploadedFileKey !== fileKey) {
          const seedRes = await uploadSeed(pid, seedFile);
          setUploadedFileKey(fileKey);
          setSeedPreview(seedRes.preview_text);
        }
      }

      setStep(2);
    } catch (err) {
      setError(formatError(err, "Failed to initialize project"));
    } finally {
      setBusy(false);
    }
  };

  const handleStep2Next = (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    const keywords = keywordsInput
      .split(/[\n,]+/)
      .map((k) => k.trim())
      .filter(Boolean);

    if (selectedSources.length === 0) {
      setError("Select at least one data source.");
      return;
    }
    if (keywords.length === 0) {
      setError("Enter at least one search keyword.");
      return;
    }
    if (timeWindowDays < 1 || timeWindowDays > 365) {
      setError("Time window must be between 1 and 365 days.");
      return;
    }
    setStep(3);
  };

  const handleLaunch = async () => {
    if (!projectId) return;
    setError(null);
    setBusy(true);

    const keywords = keywordsInput
      .split(/[\n,]+/)
      .map((k) => k.trim())
      .filter(Boolean);

    try {
      const res = await launchGrounding(projectId, {
        keywords,
        sources: selectedSources,
        region: "global",
        languages: ["en"],
        time_window_days: timeWindowDays,
      });
      navigate(`/projects/${projectId}/grounding?job_id=${res.job_id}`);
    } catch (err) {
      setError(formatError(err, "Failed to launch grounding"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="min-h-screen bg-[#0B0F14] text-[#E6EDF3]">
      <div className="mx-auto max-w-3xl px-6 py-10">
        <header className="mb-8 flex items-center justify-between border-b border-[#1F2A36] pb-5">
          <div>
            <p className="font-mono text-xs uppercase tracking-widest text-[#22D3EE]">
              CrowdLens // New Decision Project
            </p>
            <h1 className="mt-1 font-serif text-3xl font-semibold text-[#E6EDF3]">
              Project Setup Wizard
            </h1>
          </div>
          <Link
            to="/"
            className="rounded border border-[#1F2A36] px-3 py-1.5 font-mono text-xs text-[#8B98A5] hover:border-[#22D3EE] hover:text-[#E6EDF3]"
          >
            Back Home
          </Link>
        </header>

        <div className="mb-6 grid grid-cols-3 gap-2 font-mono text-xs">
          {[
            { num: 1, label: "1. Question & Cap" },
            { num: 2, label: "2. Sources & Keywords" },
            { num: 3, label: "3. Review & Launch" },
          ].map((item) => {
            const active = step === item.num;
            const done = step > item.num;
            return (
              <div
                key={item.num}
                className={`rounded border px-3 py-2 text-center ${
                  active
                    ? "border-[#C6F135] bg-[#C6F135]/10 text-[#C6F135]"
                    : done
                      ? "border-[#22D3EE]/50 bg-[#121822] text-[#22D3EE]"
                      : "border-[#1F2A36] bg-[#121822] text-[#8B98A5]"
                }`}
              >
                {item.label}
              </div>
            );
          })}
        </div>

        {error && (
          <div className="mb-6 rounded border border-[#F45B69]/50 bg-[#F45B69]/10 p-3 font-mono text-xs text-[#F45B69]">
            {error}
          </div>
        )}

        {step === 1 && (
          <form
            onSubmit={handleStep1Submit}
            className="space-y-5 rounded-lg border border-[#1F2A36] bg-[#121822] p-6"
          >
            <div>
              <label className="mb-1.5 block font-mono text-xs text-[#8B98A5]">
                Project Name
              </label>
              <input
                type="text"
                value={name}
                disabled={Boolean(projectId)}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g. Nothing Phone 3 Launch"
                className="w-full rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 text-sm text-[#E6EDF3] placeholder-[#8B98A5]/60 focus:border-[#22D3EE] focus:outline-none disabled:opacity-60"
              />
            </div>

            <div>
              <label className="mb-1.5 block font-mono text-xs text-[#8B98A5]">
                Decision Question
              </label>
              <textarea
                rows={3}
                value={question}
                disabled={Boolean(projectId)}
                onChange={(e) => setQuestion(e.target.value)}
                placeholder="Should we launch Phone 3 at ₹34,999 in India?"
                className="w-full rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 text-sm text-[#E6EDF3] placeholder-[#8B98A5]/60 focus:border-[#22D3EE] focus:outline-none disabled:opacity-60"
              />
            </div>

            <div>
              <label className="mb-1.5 block font-mono text-xs text-[#8B98A5]">
                Spend Cap (USD)
              </label>
              <input
                type="number"
                step="0.01"
                min="0.01"
                value={spendCapUsd}
                disabled={Boolean(projectId)}
                onChange={(e) => setSpendCapUsd(e.target.value)}
                className="w-40 rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 font-mono text-sm text-[#E6EDF3] focus:border-[#22D3EE] focus:outline-none disabled:opacity-60"
              />
            </div>

            <div>
              <label className="mb-1.5 block font-mono text-xs text-[#8B98A5]">
                Optional Seed Document (PDF / MD / TXT, ≤ 10 MB)
              </label>
              <input
                type="file"
                accept=".pdf,.md,.txt,text/markdown,text/plain,application/pdf"
                onChange={(e) => {
                  const f = e.target.files?.[0] ?? null;
                  setSeedFile(f);
                  setError(null);
                }}
                className="block w-full font-mono text-xs text-[#8B98A5] file:mr-4 file:rounded file:border file:border-[#1F2A36] file:bg-[#0B0F14] file:px-3 file:py-1.5 file:font-mono file:text-xs file:text-[#E6EDF3] hover:file:border-[#22D3EE]"
              />
              {seedPreview && (
                <p className="mt-2 rounded border border-[#1F2A36] bg-[#0B0F14] p-2 font-mono text-xs text-[#8B98A5]">
                  Uploaded preview: {seedPreview}
                </p>
              )}
            </div>

            <div className="flex justify-end pt-2">
              <button
                type="submit"
                disabled={busy}
                className="rounded bg-[#C6F135] px-5 py-2 font-mono text-xs font-semibold uppercase tracking-wider text-[#0B0F14] hover:opacity-90 disabled:opacity-50"
              >
                {busy ? "Creating..." : "Next: Sources →"}
              </button>
            </div>
          </form>
        )}

        {step === 2 && (
          <form
            onSubmit={handleStep2Next}
            className="space-y-5 rounded-lg border border-[#1F2A36] bg-[#121822] p-6"
          >
            <div>
              <span className="mb-2 block font-mono text-xs text-[#8B98A5]">
                Data Sources
              </span>
              <div className="flex flex-wrap gap-3">
                {AVAILABLE_SOURCES.map((src) => {
                  const checked = selectedSources.includes(src);
                  return (
                    <button
                      key={src}
                      type="button"
                      onClick={() => toggleSource(src)}
                      className={`rounded border px-4 py-2 font-mono text-xs uppercase ${
                        checked
                          ? "border-[#22D3EE] bg-[#22D3EE]/15 text-[#22D3EE]"
                          : "border-[#1F2A36] bg-[#0B0F14] text-[#8B98A5]"
                      }`}
                    >
                      {src}
                    </button>
                  );
                })}
              </div>
            </div>

            <div>
              <label className="mb-1.5 block font-mono text-xs text-[#8B98A5]">
                Keywords (comma-separated)
              </label>
              <input
                type="text"
                value={keywordsInput}
                onChange={(e) => setKeywordsInput(e.target.value)}
                placeholder="Nothing Phone 3, Nothing Phone 3 price"
                className="w-full rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 text-sm text-[#E6EDF3] placeholder-[#8B98A5]/60 focus:border-[#22D3EE] focus:outline-none"
              />
            </div>

            <div>
              <label className="mb-1.5 block font-mono text-xs text-[#8B98A5]">
                Time Window (days)
              </label>
              <input
                type="number"
                min={1}
                max={365}
                value={timeWindowDays}
                onChange={(e) => setTimeWindowDays(Number(e.target.value))}
                className="w-32 rounded border border-[#1F2A36] bg-[#0B0F14] px-3 py-2 font-mono text-sm text-[#E6EDF3] focus:border-[#22D3EE] focus:outline-none"
              />
            </div>

            <div className="flex items-center justify-between pt-2">
              <button
                type="button"
                onClick={() => setStep(1)}
                className="rounded border border-[#1F2A36] px-4 py-2 font-mono text-xs text-[#8B98A5] hover:text-[#E6EDF3]"
              >
                ← Back
              </button>
              <button
                type="submit"
                className="rounded bg-[#C6F135] px-5 py-2 font-mono text-xs font-semibold uppercase tracking-wider text-[#0B0F14] hover:opacity-90"
              >
                Next: Review →
              </button>
            </div>
          </form>
        )}

        {step === 3 && (
          <div className="space-y-5 rounded-lg border border-[#1F2A36] bg-[#121822] p-6">
            <h2 className="font-serif text-xl font-semibold text-[#E6EDF3]">
              Review &amp; Launch Grounding
            </h2>

            <dl className="grid gap-3 rounded border border-[#1F2A36] bg-[#0B0F14] p-4 text-sm">
              <div>
                <dt className="font-mono text-xs text-[#8B98A5]">Project</dt>
                <dd className="mt-0.5 text-[#E6EDF3]">{name}</dd>
              </div>
              <div>
                <dt className="font-mono text-xs text-[#8B98A5]">Question</dt>
                <dd className="mt-0.5 text-[#E6EDF3]">{question}</dd>
              </div>
              <div className="grid grid-cols-2 gap-4">
                <div>
                  <dt className="font-mono text-xs text-[#8B98A5]">
                    Budget Cap
                  </dt>
                  <dd className="mt-0.5 font-mono text-[#C6F135]">
                    ${Number(spendCapUsd).toFixed(2)}
                  </dd>
                </div>
                <div>
                  <dt className="font-mono text-xs text-[#8B98A5]">
                    Time Window
                  </dt>
                  <dd className="mt-0.5 font-mono text-[#E6EDF3]">
                    {timeWindowDays} days
                  </dd>
                </div>
              </div>
              <div>
                <dt className="font-mono text-xs text-[#8B98A5]">Sources</dt>
                <dd className="mt-0.5 font-mono text-xs uppercase text-[#22D3EE]">
                  {selectedSources.join(", ")}
                </dd>
              </div>
              <div>
                <dt className="font-mono text-xs text-[#8B98A5]">Keywords</dt>
                <dd className="mt-0.5 text-[#E6EDF3]">{keywordsInput}</dd>
              </div>
              {seedFile && (
                <div>
                  <dt className="font-mono text-xs text-[#8B98A5]">
                    Seed File
                  </dt>
                  <dd className="mt-0.5 font-mono text-xs text-[#E6EDF3]">
                    {seedFile.name}
                  </dd>
                </div>
              )}
            </dl>

            <div className="flex items-center justify-between pt-2">
              <button
                type="button"
                onClick={() => setStep(2)}
                disabled={busy}
                className="rounded border border-[#1F2A36] px-4 py-2 font-mono text-xs text-[#8B98A5] hover:text-[#E6EDF3]"
              >
                ← Back
              </button>
              <button
                type="button"
                onClick={() => void handleLaunch()}
                disabled={busy}
                className="rounded bg-[#C6F135] px-5 py-2 font-mono text-xs font-semibold uppercase tracking-wider text-[#0B0F14] hover:opacity-90 disabled:opacity-50"
              >
                {busy ? "Launching..." : "Launch Grounding"}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
