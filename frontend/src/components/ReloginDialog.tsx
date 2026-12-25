import { useState } from "react";
import { Lock } from "lucide-react";
import { api, apiErrorMessage } from "../api/client";

// Shown on the same page when the session has expired (see api/session.ts). After login the failed action is repeated.
export default function ReloginDialog({
  username,
  onDone,
  onCancel,
}: {
  username: string;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(username);
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await api.post("/auth/login", { username: name, password });
      onDone();
    } catch (err) {
      setError(apiErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-[60] bg-black/70 flex items-center justify-center p-4">
      <form onSubmit={submit} className="card w-full max-w-sm p-5 space-y-3">
        <h2 className="text-base font-medium text-ink-primary flex items-center gap-2">
          <Lock className="h-4 w-4" /> Bitte kurz neu anmelden
        </h2>
        <p className="text-sm text-ink-secondary">Deine Sitzung ist abgelaufen. Du bleibst auf dieser Seite, nichts geht verloren – nach der Anmeldung wird das Unterbrochene automatisch wiederholt.</p>
        <label className="block text-sm text-ink-secondary">
          Benutzername
          <input className="mt-1 w-full" value={name} onChange={(e) => setName(e.target.value)} autoComplete="username" />
        </label>
        <label className="block text-sm text-ink-secondary">
          Passwort
          <input type="password" className="mt-1 w-full" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" autoFocus />
        </label>
        {error && <p className="text-sm text-danger">{error}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-secondary" onClick={onCancel} disabled={busy}>
            Abbrechen
          </button>
          <button type="submit" className="btn-primary" disabled={busy || !name || !password}>
            {busy ? "Prüfe …" : "Anmelden"}
          </button>
        </div>
      </form>
    </div>
  );
}
