import { useEffect, useState } from "react";
import { PauseCircle } from "lucide-react";
import { api, apiErrorMessage } from "../api/client";

// Sperr-Ruhe (scraper/block_guard.py): Vinted sperrt den Server -> der Bot fragt stundenlang nichts an.
type BlockStatus = {
  active: boolean;
  quiet: boolean;
  quiet_until: number | null;
  quiet_left_s: number;
  blocked_since: number | null;
  level: number;
  failed_probes: number;
  next_step_hours: number;
};

function time(ts: number | null): string {
  if (!ts) return "-";
  return new Date(ts * 1000).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export default function VintedBlockBanner() {
  const [s, setS] = useState<BlockStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");

  useEffect(() => {
    const load = () => api.get<BlockStatus>("/status/vinted-block").then((r) => setS(r.data)).catch(() => {});
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, []);

  if (!s?.active) return null;

  const resume = async () => {
    setBusy(true);
    setMsg("");
    try {
      const r = await api.post<BlockStatus>("/status/vinted-block/resume");
      setS(r.data);
      setMsg("Die nächste Anfrage an Vinted ist der Test. Ist Vinted noch gesperrt, beginnt die Pause neu.");
    } catch (e) {
      setMsg(apiErrorMessage(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="card border border-warn/40 p-4 flex gap-3 items-start">
      <PauseCircle className="text-warn shrink-0 mt-0.5" size={22} />
      <div className="text-sm space-y-1 min-w-0">
        <div className="font-medium text-ink-primary">Sperr-Ruhe: Vinted sperrt den Server</div>
        {s.quiet ? (
          <p className="text-ink-secondary">
            Der Bot fragt bis <b>{time(s.quiet_until)} Uhr</b> nichts bei Vinted an, damit die Sperre ablaufen kann.
            Danach testet er einmal. Ist Vinted dann noch gesperrt, wartet er länger ({s.next_step_hours} h).
          </p>
        ) : (
          <p className="text-ink-secondary">Pause vorbei – der Bot testet gerade, ob Vinted wieder antwortet.</p>
        )}
        <p className="text-ink-muted">
          Gesperrt seit {time(s.blocked_since)} · fehlgeschlagene Tests: {s.failed_probes}. Du bekommst eine Push-Nachricht,
          sobald die Sperre vorbei ist.
        </p>
        {s.quiet && (
          <button className="btn-secondary mt-1" disabled={busy} onClick={resume}>
            Jetzt testen
          </button>
        )}
        {msg && <p className="text-ink-secondary">{msg}</p>}
      </div>
    </div>
  );
}
