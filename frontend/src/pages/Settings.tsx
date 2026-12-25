import { useEffect, useRef, useState, type ReactNode } from "react";
import { Download, Upload, Send, Trash2, UserPlus } from "lucide-react";
import { api, apiErrorMessage } from "../api/client";
import { useAuth } from "../context/AuthContext";
import type { DiscordSettings, GeneralSettings, User } from "../types";
import VintedAccountCard from "../components/VintedAccountCard";

function SectionCard({ title, description, children }: { title: string; description?: string; children: ReactNode }) {
  return (
    <div className="card p-5 space-y-4">
      <div>
        <h2 className="text-sm font-medium text-ink-primary">{title}</h2>
        {description && <p className="text-xs text-ink-secondary mt-1">{description}</p>}
      </div>
      {children}
    </div>
  );
}

export default function Settings() {
  const { user } = useAuth();
  const [discord, setDiscord] = useState<DiscordSettings | null>(null);
  const [general, setGeneral] = useState<GeneralSettings | null>(null);
  const [users, setUsers] = useState<User[]>([]);

  const [botToken, setBotToken] = useState("");
  const [guildId, setGuildId] = useState("");
  const [channelId, setChannelId] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [testChannelId, setTestChannelId] = useState("");
  const [testResult, setTestResult] = useState<string | null>(null);
  const [saveResult, setSaveResult] = useState<{ ok: boolean; text: string } | null>(null);

  const [pollInterval, setPollInterval] = useState(60);
  const [language, setLanguage] = useState("de");
  const [timezone, setTimezone] = useState("Europe/Berlin");

  const [newUsername, setNewUsername] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const fileInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.get<DiscordSettings>("/settings/discord").then((res) => {
      setDiscord(res.data);
      setGuildId(res.data.guild_id);
      setChannelId(res.data.default_channel_id);
      setTestChannelId(res.data.default_channel_id);
    });
    api.get<GeneralSettings>("/settings/general").then((res) => {
      setGeneral(res.data);
      setPollInterval(res.data.poll_interval_seconds);
      setLanguage(res.data.language);
      setTimezone(res.data.timezone);
    });
    if (user?.is_admin) {
      api.get<User[]>("/auth/users").then((res) => setUsers(res.data));
    }
  }, [user]);

  async function saveDiscord() {
    setSaveResult(null);
    const payload: Record<string, string> = { guild_id: guildId, default_channel_id: channelId };
    if (botToken) payload.bot_token = botToken;
    if (webhookUrl) payload.webhook_url = webhookUrl;
    try {
      const res = await api.put<DiscordSettings>("/settings/discord", payload);
      setDiscord(res.data);
      setBotToken("");
      setWebhookUrl("");
      if (res.data.bot_online) {
        setSaveResult({ ok: true, text: `Gespeichert. Bot verbunden als ${res.data.bot_name ?? "?"}.` });
      } else {
        setSaveResult({ ok: false, text: `Gespeichert, aber der Bot ist nicht verbunden: ${res.data.bot_error ?? "unbekannter Fehler"}` });
      }
    } catch (err) {
      setSaveResult({ ok: false, text: apiErrorMessage(err, "Speichern fehlgeschlagen.") });
    }
  }

  async function sendTestMessage() {
    setTestResult(null);
    try {
      await api.post("/settings/discord/test", { channel_id: testChannelId });
      setTestResult("✅ Testnachricht gesendet.");
    } catch {
      setTestResult("❌ Senden fehlgeschlagen - Token/Kanal-ID prüfen.");
    }
  }

  async function saveGeneral() {
    const res = await api.put<GeneralSettings>("/settings/general", {
      poll_interval_seconds: pollInterval,
      language,
      timezone,
    });
    setGeneral(res.data);
  }

  async function exportBackup() {
    const res = await api.get("/backup/export");
    const blob = new Blob([JSON.stringify(res.data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `vinted-monitor-backup-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  }

  async function importBackup(file: File) {
    const text = await file.text();
    const payload = JSON.parse(text);
    await api.post("/backup/import", payload);
    alert("Import abgeschlossen. Importierte Filter sind pausiert - im Filter-Tab aktivieren.");
  }

  async function createUser() {
    if (!newUsername || !newPassword) return;
    const res = await api.post<User>("/auth/users", { username: newUsername, password: newPassword, is_admin: false });
    setUsers((prev) => [...prev, res.data]);
    setNewUsername("");
    setNewPassword("");
  }

  async function deleteUser(id: number) {
    if (!confirm("Diesen Benutzer wirklich löschen?")) return;
    await api.delete(`/auth/users/${id}`);
    setUsers((prev) => prev.filter((u) => u.id !== id));
  }

  return (
    <div className="space-y-6 max-w-2xl">
      <div>
        <h1 className="text-lg font-medium text-ink-primary">Einstellungen</h1>
      </div>

      <SectionCard
        title="Discord"
        description="Bot-Token hier einfügen und speichern - der Bot verbindet sich sofort, ein Neustart ist nicht nötig. Siehe docs/DISCORD_SETUP.md."
      >
        <p className="text-xs text-ink-secondary">
          Status:{" "}
          {discord?.bot_online ? (
            <span className="text-ok">verbunden{discord.bot_name ? ` als ${discord.bot_name}` : ""}</span>
          ) : (
            <span className="text-danger">nicht verbunden{discord?.bot_error ? ` - ${discord.bot_error}` : ""}</span>
          )}
        </p>
        <div>
          <label className="label">Bot-Token {discord?.token_set && <span className="text-ok">(gesetzt)</span>}</label>
          <input
            type="password"
            className="w-full"
            value={botToken}
            onChange={(e) => setBotToken(e.target.value)}
            placeholder={discord?.token_set ? "•••••••••• (zum Ändern überschreiben)" : "Bot-Token einfügen"}
          />
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label className="label">Guild-ID</label>
            <input className="w-full" value={guildId} onChange={(e) => setGuildId(e.target.value)} />
          </div>
          <div>
            <label className="label">Standard-Kanal-ID</label>
            <input className="w-full" value={channelId} onChange={(e) => setChannelId(e.target.value)} />
          </div>
        </div>
        <div>
          <label className="label">Webhook-URL (optional) {discord?.webhook_url_set && <span className="text-ok">(gesetzt)</span>}</label>
          <input
            className="w-full"
            value={webhookUrl}
            onChange={(e) => setWebhookUrl(e.target.value)}
            placeholder="https://discord.com/api/webhooks/..."
          />
        </div>
        <button onClick={saveDiscord} className="btn-primary">
          Speichern &amp; Bot verbinden
        </button>
        {saveResult && <p className={`text-xs ${saveResult.ok ? "text-ok" : "text-danger"}`}>{saveResult.text}</p>}

        <div className="pt-4 border-t border-line space-y-2">
          <label className="label">Testnachricht an Kanal-ID</label>
          <div className="flex gap-2">
            <input className="flex-1 min-w-0" value={testChannelId} onChange={(e) => setTestChannelId(e.target.value)} />
            <button onClick={sendTestMessage} className="btn-secondary">
              <Send className="h-4 w-4" />
              Senden
            </button>
          </div>
          {testResult && <p className="text-xs text-ink-secondary">{testResult}</p>}
        </div>
      </SectionCard>

      <VintedAccountCard isAdmin={!!user?.is_admin} />

      <SectionCard title="Allgemein">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div>
            <label className="label">Polling-Intervall (Sekunden)</label>
            <input
              type="number"
              min={1}
              className="w-full"
              value={pollInterval}
              onChange={(e) => setPollInterval(Number(e.target.value))}
            />
          </div>
          <div>
            <label className="label">Sprache (Embeds)</label>
            <select className="w-full" value={language} onChange={(e) => setLanguage(e.target.value)}>
              <option value="de">Deutsch</option>
              <option value="en">English</option>
            </select>
          </div>
        </div>
        <div>
          <label className="label">Zeitzone</label>
          <input className="w-full" value={timezone} onChange={(e) => setTimezone(e.target.value)} />
        </div>
        <p className="text-xs text-ink-muted">
          Max. parallele Suchvorgänge ({general?.max_concurrent_searches ?? "-"}) wird beim Start aus der .env gelesen
          und erfordert einen Neustart des Backend-Containers zum Ändern.
        </p>
        <button onClick={saveGeneral} className="btn-primary">
          Speichern
        </button>
      </SectionCard>

      <SectionCard title="Backup" description="Filter als JSON exportieren/importieren (keine Zugangsdaten enthalten).">
        <div className="flex flex-wrap gap-3">
          <button onClick={exportBackup} className="btn-secondary">
            <Download className="h-4 w-4" />
            Exportieren
          </button>
          <button onClick={() => fileInputRef.current?.click()} className="btn-secondary">
            <Upload className="h-4 w-4" />
            Importieren
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept="application/json"
            className="hidden"
            onChange={(e) => e.target.files?.[0] && importBackup(e.target.files[0])}
          />
        </div>
      </SectionCard>

      {user?.is_admin && (
        <SectionCard title="Benutzerverwaltung">
          <div className="space-y-2">
            {users.map((u) => (
              <div key={u.id} className="flex items-center justify-between text-sm py-1.5 border-b border-line last:border-0">
                <span className="text-ink-primary">
                  {u.username} {u.is_admin && <span className="text-xs text-accent ml-1">Admin</span>}
                </span>
                {u.id !== user.id && (
                  <button onClick={() => deleteUser(u.id)} className="text-ink-muted hover:text-danger">
                    <Trash2 className="h-4 w-4" />
                  </button>
                )}
              </div>
            ))}
          </div>
          <div className="flex flex-col sm:flex-row gap-2 pt-2">
            <input placeholder="Benutzername" className="flex-1 min-w-0" value={newUsername} onChange={(e) => setNewUsername(e.target.value)} />
            <input
              placeholder="Passwort"
              type="password"
              className="flex-1"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
            <button onClick={createUser} className="btn-secondary shrink-0">
              <UserPlus className="h-4 w-4" />
            </button>
          </div>
        </SectionCard>
      )}
    </div>
  );
}
