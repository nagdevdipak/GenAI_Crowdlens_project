import { useEffect, useState } from "react";
import {
  ApiClientError,
  CollectedItem,
  getGroundingItems,
} from "@/api/client";

interface ItemsTableProps {
  jobId: string;
  refreshKey?: string | number;
}

function formatDate(iso: string | null): string {
  if (!iso) return "unknown date";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "unknown date";
  return d.toLocaleString();
}

function truncateText(text: string, maxLen = 200): string {
  if (text.length <= maxLen) return text;
  return `${text.slice(0, maxLen)}…`;
}

export function ItemsTable({ jobId, refreshKey }: ItemsTableProps) {
  const [items, setItems] = useState<CollectedItem[]>([]);
  const [total, setTotal] = useState<number>(0);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);

    getGroundingItems(jobId, { limit: 20 })
      .then((res) => {
        if (cancelled) return;
        setItems(res.items);
        setTotal(res.total);
        setError(null);
      })
      .catch((err) => {
        if (cancelled) return;
        const msg =
          err instanceof ApiClientError
            ? `[${err.code}] ${err.message}`
            : err instanceof Error
              ? err.message
              : "Failed to load collected items";
        setError(msg);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [jobId, refreshKey]);

  return (
    <section className="rounded-lg border border-[#1F2A36] bg-[#121822] p-5">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-lg font-semibold text-[#E6EDF3]">
          Sample Collected Items
        </h2>
        <span className="font-mono text-xs text-[#8B98A5]">
          Showing {items.length} of {total}
        </span>
      </div>

      {error && (
        <div className="mt-4 rounded border border-[#F45B69]/50 bg-rose-950/40 p-3 font-mono text-sm text-[#F45B69]">
          {error}
        </div>
      )}

      {loading && items.length === 0 ? (
        <p className="mt-4 text-sm text-[#8B98A5]">Loading items...</p>
      ) : items.length === 0 ? (
        <p className="mt-4 text-sm text-[#8B98A5]">
          No items persisted yet for this job.
        </p>
      ) : (
        <div className="mt-4 overflow-x-auto">
          <table className="w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-[#1F2A36] font-mono text-xs uppercase text-[#8B98A5]">
                <th className="py-2 pr-4">Source</th>
                <th className="py-2 pr-4">Date</th>
                <th className="py-2 pr-4">Excerpt</th>
                <th className="py-2">Link</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1F2A36]">
              {items.map((item) => (
                <tr key={item.item_id} className="align-top">
                  <td className="py-3 pr-4 font-mono text-xs uppercase text-[#22D3EE]">
                    {item.source}
                  </td>
                  <td className="whitespace-nowrap py-3 pr-4 font-mono text-xs text-[#8B98A5]">
                    {formatDate(item.published_at)}
                  </td>
                  <td className="py-3 pr-4 text-[#E6EDF3]">
                    {truncateText(item.text, 200)}
                  </td>
                  <td className="whitespace-nowrap py-3">
                    <a
                      href={item.url}
                      target="_blank"
                      rel="noreferrer"
                      className="font-mono text-xs text-[#22D3EE] underline hover:text-[#C6F135]"
                    >
                      Open
                    </a>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
