import { useEffect, useState } from "react";
import { Bar, BarChart, ResponsiveContainer, XAxis, YAxis, Tooltip, CartesianGrid } from "recharts";
import { Timer, PackageSearch, Send, ListFilter } from "lucide-react";
import { api } from "../api/client";
import { useStatus } from "../hooks/useStatus";
import StatusCard from "../components/StatusCard";
import VintedBlockBanner from "../components/VintedBlockBanner";
import type { SearchFilter } from "../types";

function formatUptime(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (h >= 24) {
    const d = Math.floor(h / 24);
    return `${d}d ${h % 24}h`;
  }
  return `${h}h ${m}m`;
}

export default function Dashboard() {
  const status = useStatus();
  const [filters, setFilters] = useState<SearchFilter[]>([]);

  useEffect(() => {
    api.get<SearchFilter[]>("/filters").then((res) => setFilters(res.data));
  }, []);

  const chartData = filters
    .filter((f) => f.total_matches > 0)
    .sort((a, b) => b.total_matches - a.total_matches)
    .slice(0, 8)
    .map((f) => ({ name: f.name, treffer: f.total_matches }));

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-lg font-medium text-ink-primary">Vinted Monitor</h1>
        <p className="text-sm text-ink-secondary mt-1">Live-Status deines Vinted-Bots. Server-Leistung (CPU, RAM, Festplatte) steht in der Server-Übersicht.</p>
      </div>

      <VintedBlockBanner />

      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 md:gap-4">
        <StatusCard
          label="Bot-Laufzeit"
          value={status ? formatUptime(status.bot_uptime_seconds) : "-"}
          icon={Timer}
          tone={status?.bot_online ? "ok" : "danger"}
        />
        <StatusCard
          label="Gefundene Inserate"
          value={status ? status.listings_found_total.toLocaleString("de-DE") : "-"}
          icon={PackageSearch}
        />
        <StatusCard
          label="Gesendete Nachrichten"
          value={status ? status.notifications_sent_total.toLocaleString("de-DE") : "-"}
          icon={Send}
        />
        <StatusCard label="Aktive Filter" value={status ? String(status.active_filter_count) : "-"} icon={ListFilter} />
      </div>

      {chartData.length > 0 && (
        <div className="card p-5">
          <h2 className="text-sm font-medium text-ink-primary mb-4">Treffer pro Filter</h2>
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={chartData} margin={{ top: 0, right: 0, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="#ece3ef" vertical={false} />
              <XAxis dataKey="name" tick={{ fill: "#958a9b", fontSize: 12 }} axisLine={{ stroke: "#ece3ef" }} tickLine={false} />
              <YAxis width={44} tick={{ fill: "#958a9b", fontSize: 12 }} axisLine={false} tickLine={false} allowDecimals={false}
                tickFormatter={(v: number) => new Intl.NumberFormat("de-DE", { notation: "compact" }).format(v)} />
              <Tooltip
                contentStyle={{ background: "#ffffff", border: "1px solid #ece3ef", borderRadius: 8, fontSize: 12 }}
                labelStyle={{ color: "#1f1424" }}
                cursor={{ fill: "#fdedf6" }}
              />
              <Bar dataKey="treffer" fill="#d6198a" radius={[4, 4, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}

      <div className="card p-5">
        <h2 className="text-sm font-medium text-ink-primary mb-4">Aktive Filter</h2>
        {filters.length === 0 ? (
          <p className="text-sm text-ink-muted">Noch keine Filter angelegt.</p>
        ) : (
          <div className="overflow-x-auto -mx-1"><table className="w-full text-sm">
            <thead>
              <tr className="text-left text-ink-muted border-b border-line">
                <th className="font-medium pb-2">Name</th>
                <th className="font-medium pb-2">Status</th>
                <th className="font-medium pb-2 hidden sm:table-cell">Letzter Poll</th>
                <th className="font-medium pb-2 text-right">Treffer</th>
              </tr>
            </thead>
            <tbody>
              {filters.map((f) => (
                <tr key={f.id} className="border-b border-line last:border-0">
                  <td className="py-2.5 pr-2 text-ink-primary break-words">{f.name}</td>
                  <td className="py-2.5">
                    <span className={f.is_active ? "text-ok" : "text-ink-muted"}>
                      {f.is_active ? "Aktiv" : "Pausiert"}
                    </span>
                  </td>
                  <td className="py-2.5 text-ink-secondary hidden sm:table-cell">
                    {f.last_polled_at ? new Date(f.last_polled_at).toLocaleTimeString("de-DE") : "noch nie"}
                  </td>
                  <td className="py-2.5 text-right font-mono text-ink-primary">{f.total_matches.toLocaleString("de-DE")}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        )}
      </div>
    </div>
  );
}
