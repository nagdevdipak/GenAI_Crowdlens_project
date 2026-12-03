import { BrowserRouter, Route, Routes } from "react-router-dom";
import { GroundingConsole } from "@/pages/GroundingConsole";

function HomePlaceholder() {
  return (
    <div className="min-h-screen bg-[#0B0F14] text-[#E6EDF3] flex flex-col items-center justify-center px-4 text-center">
      <h1 className="text-4xl font-bold tracking-tight">CrowdLens</h1>
      <p className="mt-2 font-mono text-sm text-[#8B98A5]">
        Open <span className="text-[#22D3EE]">/projects/&lt;project-id&gt;/grounding</span> to launch grounding.
      </p>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<HomePlaceholder />} />
        <Route path="/projects/:id/grounding" element={<GroundingConsole />} />
      </Routes>
    </BrowserRouter>
  );
}
