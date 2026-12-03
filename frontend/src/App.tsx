import { BrowserRouter, Link, Route, Routes } from "react-router-dom";
import { GroundingConsole } from "@/pages/GroundingConsole";
import { NewProjectWizard } from "@/pages/NewProjectWizard";
import { VerdictPage } from "@/pages/VerdictPage";

function HomePlaceholder() {
  return (
    <div className="min-h-screen bg-[#0B0F14] text-[#E6EDF3] flex flex-col items-center justify-center px-4 text-center">
      <h1 className="font-serif text-4xl font-bold tracking-tight">CrowdLens</h1>
      <p className="mt-2 font-mono text-sm text-[#8B98A5]">
        Grounded multi-agent simulation &amp; decision verdicts.
      </p>
      <div className="mt-6 flex flex-wrap items-center justify-center gap-3">
        <Link
          to="/projects/new"
          className="rounded bg-[#C6F135] px-4 py-2 font-mono text-xs font-semibold uppercase tracking-wider text-[#0B0F14] hover:opacity-90"
        >
          New Project Wizard
        </Link>
      </div>
      <p className="mt-4 font-mono text-xs text-[#8B98A5]">
        Existing projects: <span className="text-[#22D3EE]">/projects/&lt;id&gt;/grounding</span> ·{" "}
        <span className="text-[#22D3EE]">/projects/&lt;id&gt;/verdict</span>
      </p>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<HomePlaceholder />} />
        <Route path="/projects/new" element={<NewProjectWizard />} />
        <Route path="/projects/:id/grounding" element={<GroundingConsole />} />
        <Route path="/projects/:id/verdict" element={<VerdictPage />} />
      </Routes>
    </BrowserRouter>
  );
}
