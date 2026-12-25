import { useEffect, useState } from "react";
import { Link2Off } from "lucide-react";
import { api, apiErrorMessage } from "../api/client";
import type { PurchaseAttempt, VintedAccountsResponse, VintedLinkedAccount } from "../types";

function fmtTime(ts?: number | null) {
  return ts ? new Date(ts * 1000).toLocaleString("de-DE") : "-";
}

function flag(code: string) {
  const c = code.toUpperCase() === "UK" ? "GB" : code.toUpperCase();
  return c.length === 2 ? String.fromCodePoint(...[...c].map((ch) => 0x1f1e6 + ch.charCodeAt(0) - 65)) : "";
}

export default function VintedAccountCard({ isAdmin }: { isAdmin: boolean }) {
  const [accounts, setAccounts] = useState<VintedLinkedAccount[]>([]);
  const [allowedIds, setAllowedIds] = useState("");
  const [dailyLimit, setDailyLimit] = useState(5);
  const [purchases, setPurchases] = useState<PurchaseAttempt[]>([]);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  function apply(data: VintedAccountsResponse) {
    setAccounts(data.accounts);
    setAllowedIds(data.buy_settings.allowed_discord_user_ids);
    setDailyLimit(data.buy_settings.daily_limit);
  }

  useEffect(() => {
    api.get<VintedAccountsResponse>("/vinted/accounts").then((r) => apply(r.data)).catch(() => undefined);
    api.get<PurchaseAttempt[]>("/vinted/purchases").then((r) => setPurchases(r.data)).catch(() => undefined);
  }, []);

  async function run(fn: () => Promise<string>) {
    setBusy(true);
    setMsg(null);
    try {
      setMsg({ ok: true, text: await fn() });
    } catch (err) {
      setMsg({ ok: false, text: apiErrorMessage(err) });
    } finally {
      setBusy(false);
    }
  }

  const unlink = (id: string) =>
    run(async () => {
      if (!confirm("Dieses Vinted-Konto wirklich trennen? Der Token wird gelöscht.")) return "Abgebrochen.";
      const r = await api.delete<VintedAccountsResponse>(`/vinted/accounts/${id}`);
      apply(r.data);
      return "Konto getrennt.";
    });

  const saveBuySettings = () =>
    run(async () => {
      await api.put("/vinted/buy-settings", { allowed_discord_user_ids: allowedIds, daily_limit: dailyLimit });
      return "Gespeichert.";
    });

  return (
    <div className="card p-5 space-y-4">
      <div>
        <h2 className="text-sm font-medium text-ink-primary">Vinted-Konten &amp; Autobuy</h2>
        <p className="text-xs text-ink-secondary mt-1">
          Jeder verknüpft sein(e) <b>eigenes</b> Vinted-Konto(en) direkt in Discord mit <code>/setup</code> (dort auch
          Abholstelle pro Land und Gemini-Schlüssel), Wechsel mit <code>/konto</code>. Klick auf „🚀 Autobuy“ unter einem Treffer →
          private Nachricht zum Bestätigen der Zahlung. Der Bot bezahlt nie selbst.
        </p>
      </div>

      {accounts.length === 0 ? (
        <p className="text-xs text-ink-muted">Noch niemand verknüpft - in Discord /setup eingeben.</p>
      ) : (
        <div className="space-y-2">
          {accounts.map((a) => (
            <div key={a.discord_user_id} className="flex items-start justify-between gap-3 text-xs border-b border-line last:border-0 pb-2">
              <div className="space-y-0.5">
                <div className="text-ink-primary text-sm">
                  {a.discord_name || a.discord_user_id}{" "}
                  <span className="text-ink-muted">→ Vinted: {a.login ?? "?"} ({a.domain})</span>
                </div>
                <div className="text-ink-muted">
                  Discord-ID {a.discord_user_id} · Sitzung erneuert {fmtTime(a.last_refresh_at)}
                </div>
                {a.last_error && <div className="text-danger">{a.last_error}</div>}
                <div className="text-ink-secondary">
                  📍{" "}
                  {Object.keys(a.pickup_points).length === 0
                    ? "keine Abholstellen"
                    : Object.entries(a.pickup_points)
                        .map(([c, p]) => `${flag(c)} ${p.label}`)
                        .join(" · ")}
                </div>
              </div>
              {isAdmin && (
                <button onClick={() => unlink(a.discord_user_id)} disabled={busy} className="btn-secondary shrink-0">
                  <Link2Off className="h-4 w-4" />
                  Trennen
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      {isAdmin && (
        <div className="pt-4 border-t border-line space-y-3">
          <div>
            <label className="label">Wer darf /setup und Autobuy nutzen? (Discord-IDs, kommagetrennt)</label>
            <input
              className="w-full"
              value={allowedIds}
              onChange={(e) => setAllowedIds(e.target.value)}
              placeholder="leer = alle auf deinem Server (jeder nutzt sein eigenes Konto)"
            />
          </div>
          <div className="w-48">
            <label className="label">Autobuy-Limit pro Person / 24 h</label>
            <input
              type="number"
              min={0}
              max={100}
              className="w-full"
              value={dailyLimit}
              onChange={(e) => setDailyLimit(Number(e.target.value))}
            />
          </div>
          <button onClick={saveBuySettings} disabled={busy} className="btn-secondary">
            Speichern
          </button>
        </div>
      )}

      {msg && <p className={`text-xs ${msg.ok ? "text-ok" : "text-danger"}`}>{msg.text}</p>}

      {purchases.length > 0 && (
        <div className="pt-4 border-t border-line">
          <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide mb-2">Letzte Kaufvorgänge</h3>
          <div className="space-y-1 text-xs">
            {purchases.slice(0, 10).map((p) => (
              <div key={p.id} className="flex justify-between gap-2 border-b border-line last:border-0 py-1">
                <span className="text-ink-secondary">
                  {p.created_at ? new Date(p.created_at + "Z").toLocaleString("de-DE") : ""} ·{" "}
                  {p.mode === "auto" ? "Autobuy (Filter)" : "Knopf"} · Artikel {p.vinted_item_id}
                  {p.price_amount != null && ` · ${p.price_amount.toFixed(2)} €`}
                </span>
                {p.status === "ready" && p.checkout_url ? (
                  <a href={p.checkout_url} target="_blank" rel="noreferrer" className="text-ok shrink-0">
                    zur Kasse
                  </a>
                ) : (
                  <span className="text-danger shrink-0" title={p.error ?? ""}>
                    {p.status === "pending" ? "läuft" : "fehlgeschlagen"}
                  </span>
                )}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
