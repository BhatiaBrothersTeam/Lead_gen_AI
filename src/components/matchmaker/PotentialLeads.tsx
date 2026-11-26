import * as React from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import {
  ChevronLeft, ChevronRight, Download, EyeOff, Globe, Loader2, Mail, MapPin, Phone, RefreshCw, RotateCcw, Search,
  Telescope, UserPlus, ArrowUpRight,
} from "lucide-react";
import { useCan } from "../../auth/permissions";
import { download, formatDate, mm } from "./api";
import { ConfidenceBadge, Empty, Panel, Warning, inputCls, primaryBtn, secondaryBtn } from "./ui";

/**
 * Potential leads: other businesses like an enquirer, in the same area, that
 * are likely to need the same products. Shown on an enquiry's page and as a
 * list of every potential lead (backend: matchmaker/potential.py).
 */

const SOURCE_HINT: Record<string, string> = {
  website: "from their website",
  "search listing": "from the map listing",
  "search result": "from the search result",
};

function hostOf(url: string): string {
  return url.replace(/^https?:\/\//, "").replace(/^www\./, "").replace(/\/$/, "");
}

function StatusChip({ status }: { status: string }) {
  if (status === "added") return <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-green-50 text-green-700">Prospect</span>;
  if (status === "dismissed") return <span className="px-2 py-0.5 rounded-full text-[11px] font-semibold bg-slate-100 text-slate-500">Dismissed</span>;
  return null;
}

// `key` is listed because this project has no @types/react (JSX props are checked as written).
function PotentialCard({ item, showSource, onOpen, onChange }: {
  key?: string; item: any; showSource: boolean; onOpen: (id: string) => void; onChange: (item: any) => void;
}) {
  const can = useCan();
  const [busy, setBusy] = useState(false);
  const dismissed = item.status === "dismissed";

  const addProspect = async () => {
    setBusy(true);
    try {
      const res = await mm(`/potential-leads/${item.id}/prospect`, { method: "POST" });
      toast.success(res.message);
      onChange({ ...item, status: "added", prospect_lead_id: res.lead_id });
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setBusy(false);
    }
  };
  const setStatus = async (status: string) => {
    setBusy(true);
    try {
      await mm(`/potential-leads/${item.id}`, { method: "PATCH", json: { status } });
      onChange({ ...item, status });
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`rounded-xl border border-[#EDEDF4] p-4 flex flex-col gap-2.5 ${dismissed ? "opacity-60" : ""}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-[14px] text-[#111118]">{item.company_name}</span>
            <span title="How well this business matches the enquiry"><ConfidenceBadge value={`${item.fit} fit`} /></span>
            <StatusChip status={item.status} />
          </div>
          {item.business_type && <div className="text-[12px] text-[#7A7A8F] mt-0.5">{item.business_type}</div>}
        </div>
        <div className="flex flex-wrap gap-1.5">
          {item.status === "added" && item.prospect_lead_id ? (
            <button className={secondaryBtn} onClick={() => onOpen(item.prospect_lead_id)}>
              <ArrowUpRight className="w-4 h-4" /> Open prospect
            </button>
          ) : (
            <>
              {can("leads.generate") && !dismissed && (
                <button className={primaryBtn} onClick={addProspect} disabled={busy}>
                  {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <UserPlus className="w-4 h-4" />} Add as prospect
                </button>
              )}
              {can("leads.save") && (
                <button className={secondaryBtn} onClick={() => setStatus(dismissed ? "new" : "dismissed")} disabled={busy} title={dismissed ? "Restore" : "Not relevant"}>
                  {dismissed ? <RotateCcw className="w-4 h-4" /> : <EyeOff className="w-4 h-4" />} {dismissed ? "Restore" : "Dismiss"}
                </button>
              )}
            </>
          )}
        </div>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-4 gap-y-1.5 text-[12.5px] text-[#3A3A4A]">
        <a href={item.website} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1.5 text-[#6B2BFF] hover:underline min-w-0">
          <Globe className="w-3.5 h-3.5 shrink-0" /> <span className="truncate">{hostOf(item.website)}</span>
        </a>
        <span className="inline-flex items-center gap-1.5 min-w-0">
          <MapPin className="w-3.5 h-3.5 shrink-0 text-[#9A9AAD]" /> <span className="truncate">{item.location || "Location not stated"}</span>
        </span>
        <span className="inline-flex items-center gap-1.5 min-w-0">
          <Mail className="w-3.5 h-3.5 shrink-0 text-[#9A9AAD]" />
          {item.email ? (
            <a href={`mailto:${item.email}`} className="hover:underline truncate" title={SOURCE_HINT[item.email_source] || undefined}>{item.email}</a>
          ) : <span className="text-[#A0A0B2]">No email found</span>}
        </span>
        <span className="inline-flex items-center gap-1.5 min-w-0">
          <Phone className="w-3.5 h-3.5 shrink-0 text-[#9A9AAD]" />
          {item.phone ? (
            <a href={`tel:${item.phone.replace(/[^\d+]/g, "")}`} className="hover:underline truncate" title={SOURCE_HINT[item.phone_source] || undefined}>{item.phone}</a>
          ) : <span className="text-[#A0A0B2]">No phone found</span>}
        </span>
      </div>

      {item.match_reason && <p className="text-[12.5px] text-[#1A1A24] leading-relaxed">{item.match_reason}</p>}

      <div className="flex flex-wrap items-center gap-1.5 text-[11.5px] text-[#9A9AAD]">
        {item.matched_products.map((p: string) => (
          <span key={p} className="px-2 py-0.5 rounded-lg bg-[#F5F3FF] text-[#4B2AA8] font-semibold">{p}</span>
        ))}
        {showSource && item.source_lead_id && (
          <button onClick={() => onOpen(item.source_lead_id)} className="hover:underline text-[#6B2BFF]">
            From enquiry: {item.source_company_name || item.source_lead_id}
          </button>
        )}
        {item.other_enquiries > 0 && (
          <span>Also found for {item.other_enquiries} other {item.other_enquiries === 1 ? "enquiry" : "enquiries"}</span>
        )}
      </div>
    </div>
  );
}

/** On an enquiry's page: similar companies near the enquirer, found after the analysis. */
export function PotentialLeadsPanel({ leadId, leadState, onOpen }: { leadId: string; leadState: string; onOpen: (id: string) => void }) {
  const can = useCan();
  const [data, setData] = useState<any | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [showDismissed, setShowDismissed] = useState(false);
  const timer = useRef<number | undefined>(undefined);

  const load = useCallback(async () => {
    try {
      setData(await mm(`/leads/${encodeURIComponent(leadId)}/potential-leads`));
      setError(null);
    } catch (e: any) {
      setError(e.message);
    }
  }, [leadId]);

  // Reload when the enquiry's analysis finishes, so the search button becomes available.
  useEffect(() => {
    load();
  }, [load, leadState]);

  const running = !!data && (data.running || ["pending", "running"].includes(data.run?.status));
  useEffect(() => {
    window.clearTimeout(timer.current);
    if (running) timer.current = window.setTimeout(load, 3000);
    return () => window.clearTimeout(timer.current);
  }, [data, running, load]);

  const search = async () => {
    setStarting(true);
    try {
      const res = await mm(`/leads/${leadId}/potential-leads`, { method: "POST" });
      toast.success(res.message);
      await load();
    } catch (e: any) {
      toast.error(e.message);
    } finally {
      setStarting(false);
    }
  };

  const analysing = leadState.startsWith("pending") || leadState.startsWith("researching") || leadState.endsWith("queued");
  const run = data?.run;
  const items: any[] = data?.items || [];
  const visible = items.filter((i) => showDismissed || i.status !== "dismissed");
  const dismissedCount = items.length - items.filter((i) => i.status !== "dismissed").length;

  return (
    <Panel
      title={
        <span className="flex items-center gap-2">
          <Telescope className="w-4 h-4 text-[#6B2BFF]" /> Potential leads: similar companies{run?.location ? ` near ${run.location}` : ""}
        </span>
      }
      action={
        <div className="flex items-center gap-2">
          {can("leads.export") && items.length > 0 && (
            <button className={secondaryBtn} onClick={() => download(`/export/potential-leads.csv?lead_id=${leadId}`, `potential_leads_${leadId}.csv`).catch((e) => toast.error(e.message))}>
              <Download className="w-4 h-4" /> CSV
            </button>
          )}
          {can("leads.generate") && data?.search_configured && (
            <button className={primaryBtn} onClick={search} disabled={starting || running || analysing}>
              {starting || running ? <Loader2 className="w-4 h-4 animate-spin" /> : run ? <RefreshCw className="w-4 h-4" /> : <Search className="w-4 h-4" />}
              {run ? "Search again" : "Find similar companies"}
            </button>
          )}
        </div>
      }
    >
      {error && <p className="text-[13px] text-red-600">{error}</p>}
      {!data && !error && <div className="py-6 flex justify-center"><Loader2 className="w-5 h-5 animate-spin text-[#6B2BFF]" /></div>}
      {data && (
        <div className="flex flex-col gap-3">
          {!data.search_configured && (
            <Warning>Web search is not configured on this server (SERPER_API_KEY), so similar companies can't be looked up.</Warning>
          )}
          {running && (
            <div className="rounded-xl border border-[#E4DAFF] bg-[#FBFAFF] px-4 py-3 text-[13px] text-[#4B2AA8] flex items-center gap-2">
              <Loader2 className="w-4 h-4 animate-spin" /> Searching for businesses like this one{run?.location ? ` in ${run.location}` : ""} that may need the same products. This takes about a minute.
            </div>
          )}
          {run?.status === "failed" && !running && (
            <div className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-[13px] text-red-700">
              <strong>The last search failed.</strong> {run.error_message}
            </div>
          )}
          {run?.status === "completed" && (
            <div className="text-[12.5px] text-[#5A5A6D] flex flex-col gap-1">
              {run.buyer_profile && <span><span className="font-semibold text-[#3A3A4A]">Looked for:</span> {run.buyer_profile}</span>}
              <span>
                {run.new} new, {run.already_suggested} found before
                {run.skipped.length > 0 && `, ${run.skipped.length} left out as existing leads`} · {run.method === "ai" ? "AI-qualified" : "Rule-based"} · {formatDate(run.finished_at)}
                {run.created_by ? ` · by ${run.created_by}` : ""}
              </span>
              <details className="text-[12px] text-[#7A7A8F]">
                <summary className="cursor-pointer select-none">Search details</summary>
                <div className="mt-1.5 flex flex-col gap-1">
                  <span>Products: {run.products.join(", ") || "none"}</span>
                  <span>Searches: {run.queries.map((q: string) => `“${q}”`).join(", ")}</span>
                  {run.skipped.length > 0 && (
                    <span>Left out (already leads): {run.skipped.map((s: any) => `${s.company} (${s.why.replace("Already in ", "")})`).join(", ")}</span>
                  )}
                </div>
              </details>
            </div>
          )}

          {visible.length === 0 && !running ? (
            <Empty icon={<Telescope className="w-5 h-5" />} title={run ? "No similar companies found" : "Not searched yet"}>
              {run
                ? run.status === "completed" && "Nothing new turned up. Adding the enquirer's website or more detail on what they do helps; then search again."
                : analysing
                  ? "You can search once the enquiry's analysis has finished."
                  : "Click Find similar companies to look for other businesses near this enquirer that are likely to need the same products."}
            </Empty>
          ) : (
            <div className="grid grid-cols-1 xl:grid-cols-2 gap-2.5">
              {visible.map((item) => (
                <PotentialCard
                  key={item.id}
                  item={item}
                  showSource={false}
                  onOpen={onOpen}
                  onChange={(next) => setData({ ...data, items: items.map((i) => (i.id === next.id ? next : i)) })}
                />
              ))}
            </div>
          )}
          {dismissedCount > 0 && (
            <button className="self-start text-[12px] text-[#6B2BFF] hover:underline" onClick={() => setShowDismissed(!showDismissed)}>
              {showDismissed ? "Hide dismissed" : `Show ${dismissedCount} dismissed`}
            </button>
          )}
          {visible.length > 0 && (
            <p className="text-[11.5px] text-[#9A9AAD]">
              Found by web search: check each company before reaching out. Contact details are only shown where the company publishes them; nothing is guessed.
            </p>
          )}
        </div>
      )}
    </Panel>
  );
}

/** Every potential lead, each company once, newest first. */
export function PotentialLeadsList({ onOpen }: { onOpen: (id: string) => void }) {
  const can = useCan();
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("new");
  const [page, setPage] = useState(1);
  const [data, setData] = useState<any | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams({ page: String(page), page_size: "20" });
      if (query) params.set("q", query);
      if (status) params.set("status", status);
      setData(await mm(`/potential-leads?${params}`));
      setError(null);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }, [page, query, status]);

  useEffect(() => {
    load();
  }, [load]);

  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  return (
    <div className="bg-white rounded-2xl border border-[#EDEDF4] shadow-sm">
      <div className="flex flex-wrap items-center gap-2.5 px-5 py-3.5 border-b border-[#EDEDF4]">
        <form className="relative flex-1 min-w-[220px]" onSubmit={(e) => { e.preventDefault(); setPage(1); setQuery(q.trim()); }}>
          <Search className="w-4 h-4 text-[#A0A0B2] absolute left-3 top-1/2 -translate-y-1/2" />
          <input className={`${inputCls} pl-9`} placeholder="Search company, website, city, reason or enquiry" value={q} onChange={(e) => setQ(e.target.value)} />
        </form>
        <select className={`${inputCls.replace("w-full ", "")} w-auto`} value={status} onChange={(e) => { setPage(1); setStatus(e.target.value); }}>
          <option value="new">To review</option>
          <option value="added">Added as prospects</option>
          <option value="dismissed">Dismissed</option>
          <option value="">All</option>
        </select>
        <button className={secondaryBtn} onClick={load} title="Refresh">
          <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
        </button>
        {can("leads.export") && (
          <button
            className={secondaryBtn}
            onClick={() => download(`/export/potential-leads.csv${status ? `?status=${status}` : ""}`, "potential_leads.csv").catch((e) => toast.error(e.message))}
          >
            <Download className="w-4 h-4" /> CSV
          </button>
        )}
      </div>
      {error && <div className="px-5 py-4 text-[13px] text-red-600">{error}</div>}
      {!data && loading && <div className="py-16 flex justify-center"><Loader2 className="w-5 h-5 animate-spin text-[#6B2BFF]" /></div>}
      {data && data.items.length === 0 && (
        <Empty icon={<Telescope className="w-5 h-5" />} title={query || status !== "new" ? "Nothing matches" : "No potential leads to review"}>
          {query || status !== "new"
            ? "Try another search or status."
            : "Open an enquiry and click Find similar companies: the companies found appear here."}
        </Empty>
      )}
      {data && data.items.length > 0 && (
        <div className="p-4 grid grid-cols-1 xl:grid-cols-2 gap-2.5">
          {data.items.map((item: any) => (
            <PotentialCard
              key={item.id}
              item={item}
              showSource
              onOpen={onOpen}
              onChange={(next) => setData({ ...data, items: data.items.map((i: any) => (i.id === next.id ? next : i)) })}
            />
          ))}
        </div>
      )}
      {data && data.total > data.page_size && (
        <div className="flex items-center justify-between px-5 py-3 border-t border-[#EDEDF4] text-[12.5px] text-[#7A7A8F]">
          <span>{data.total} total</span>
          <div className="flex items-center gap-2">
            <button className={secondaryBtn} disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft className="w-4 h-4" /></button>
            <span>Page {page} of {pages}</span>
            <button className={secondaryBtn} disabled={page >= pages} onClick={() => setPage(page + 1)}><ChevronRight className="w-4 h-4" /></button>
          </div>
        </div>
      )}
    </div>
  );
}
