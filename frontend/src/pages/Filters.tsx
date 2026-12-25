import { useEffect, useState } from "react";
import { Plus, Copy, Trash2, Pencil, Power } from "lucide-react";
import { api, apiErrorMessage } from "../api/client";
import FilterForm from "../components/FilterForm";
import type { FilterFormValues, SearchFilter } from "../types";

export default function Filters() {
  const [filters, setFilters] = useState<SearchFilter[]>([]);
  const [loading, setLoading] = useState(true);
  const [editing, setEditing] = useState<SearchFilter | "new" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  async function reload() {
    const res = await api.get<SearchFilter[]>("/filters");
    setFilters(res.data);
  }

  useEffect(() => {
    reload().finally(() => setLoading(false));
  }, []);

  async function handleCreate(values: FilterFormValues) {
    await api.post("/filters", values);
    setEditing(null);
    await reload();
  }

  async function handleUpdate(id: number, values: FilterFormValues) {
    await api.put(`/filters/${id}`, values);
    setEditing(null);
    await reload();
  }

  async function handleToggle(id: number) {
    setActionError(null);
    try {
      await api.patch(`/filters/${id}/toggle`);
      await reload();
    } catch (err) {
      setActionError(apiErrorMessage(err, "Konnte Filter nicht umschalten."));
    }
  }

  async function handleDuplicate(id: number) {
    setActionError(null);
    try {
      await api.post(`/filters/${id}/duplicate`);
      await reload();
    } catch (err) {
      setActionError(apiErrorMessage(err, "Konnte Filter nicht duplizieren."));
    }
  }

  async function handleDelete(id: number) {
    if (!confirm("Diesen Filter wirklich löschen?")) return;
    setActionError(null);
    try {
      await api.delete(`/filters/${id}`);
      await reload();
    } catch (err) {
      setActionError(apiErrorMessage(err, "Konnte Filter nicht löschen."));
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-lg font-medium text-ink-primary">Filter</h1>
          <p className="text-sm text-ink-secondary mt-1">Jeder Filter durchsucht Vinted unabhängig von den anderen.</p>
        </div>
        <button onClick={() => setEditing("new")} className="btn-primary">
          <Plus className="h-4 w-4" />
          Neuer Filter
        </button>
      </div>

      {actionError && (
        <div className="rounded-md border border-danger/30 bg-danger/10 px-4 py-2.5 text-sm text-danger">
          {actionError}
        </div>
      )}

      {loading ? (
        <p className="text-sm text-ink-muted">Wird geladen...</p>
      ) : filters.length === 0 ? (
        <div className="card p-8 text-center">
          <p className="text-sm text-ink-secondary">Noch keine Filter angelegt.</p>
          <button onClick={() => setEditing("new")} className="btn-primary mt-4 mx-auto">
            <Plus className="h-4 w-4" />
            Ersten Filter erstellen
          </button>
        </div>
      ) : (
        <div className="grid gap-3">
          {filters.map((f) => (
            <div key={f.id} className="card p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 sm:gap-4">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className={`h-1.5 w-1.5 rounded-full ${f.is_active ? "bg-ok" : "bg-ink-muted"}`} aria-hidden />
                  <span className="font-medium text-ink-primary truncate">{f.name}</span>
                </div>
                <p className="text-xs text-ink-secondary mt-1 sm:truncate break-words">
                  {[
                    f.brands.length ? f.brands.join(", ") : null,
                    f.price_max ? `bis ${f.price_max} €` : null,
                    f.sizes.length ? f.sizes.join("/") : null,
                    f.country.toUpperCase(),
                  ]
                    .filter(Boolean)
                    .join(" · ") || "Keine Einschränkungen"}
                </p>
                {f.last_error && <p className="text-xs text-danger mt-1 sm:truncate break-words">⚠ {f.last_error}</p>}
              </div>
              <div className="flex items-center gap-1 shrink-0 border-t border-line pt-2 sm:border-0 sm:pt-0">
                <span className="font-mono text-sm text-ink-secondary mr-auto sm:mr-2">{f.total_matches} Treffer</span>
                <button
                  onClick={() => handleToggle(f.id)}
                  className="p-2.5 sm:p-2 rounded-md text-ink-secondary hover:bg-panel-raised hover:text-ink-primary"
                  title={f.is_active ? "Pausieren" : "Aktivieren"}
                >
                  <Power className="h-4 w-4" />
                </button>
                <button
                  onClick={() => setEditing(f)}
                  className="p-2.5 sm:p-2 rounded-md text-ink-secondary hover:bg-panel-raised hover:text-ink-primary"
                  title="Bearbeiten"
                >
                  <Pencil className="h-4 w-4" />
                </button>
                <button
                  onClick={() => handleDuplicate(f.id)}
                  className="p-2.5 sm:p-2 rounded-md text-ink-secondary hover:bg-panel-raised hover:text-ink-primary"
                  title="Duplizieren"
                >
                  <Copy className="h-4 w-4" />
                </button>
                <button
                  onClick={() => handleDelete(f.id)}
                  className="p-2.5 sm:p-2 rounded-md text-ink-secondary hover:bg-danger/10 hover:text-danger"
                  title="Löschen"
                >
                  <Trash2 className="h-4 w-4" />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {editing === "new" && (
        <FilterForm submitLabel="Filter erstellen" onSubmit={handleCreate} onCancel={() => setEditing(null)} />
      )}
      {editing && editing !== "new" && (
        <FilterForm
          initialValues={editing}
          submitLabel="Änderungen speichern"
          onSubmit={(values) => handleUpdate(editing.id, values)}
          onCancel={() => setEditing(null)}
        />
      )}
    </div>
  );
}
