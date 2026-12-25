import { useState, type FormEvent } from "react";
import { X } from "lucide-react";
import TagInput from "./TagInput";
import { apiErrorMessage } from "../api/client";
import type { FilterFormValues } from "../types";

const COUNTRIES = [
  ["de", "Deutschland"], ["at", "Österreich"], ["fr", "Frankreich"], ["be", "Belgien"],
  ["nl", "Niederlande"], ["es", "Spanien"], ["it", "Italien"], ["pt", "Portugal"],
  ["pl", "Polen"], ["cz", "Tschechien"], ["sk", "Slowakei"], ["lt", "Litauen"],
  ["se", "Schweden"], ["dk", "Dänemark"], ["fi", "Finnland"], ["gb", "Vereinigtes Königreich"],
  ["us", "USA"],
] as const;

const SHIPPING_OPTIONS: [string, string][] = [
  ["any", "Beliebig"],
  ["domestic", "Nur Inland"],
  ["international", "Auch international"],
];

const SORT_OPTIONS: [string, string][] = [
  ["newest_first", "Neueste zuerst"],
  ["price_low_to_high", "Preis aufsteigend"],
  ["price_high_to_low", "Preis absteigend"],
  ["relevance", "Relevanz"],
];

const DEFAULT_VALUES: FilterFormValues = {
  name: "", brands: [], categories: [], sizes: [], conditions: [], colors: [], materials: [],
  keywords: [], excluded_keywords: [], price_min: null, price_max: null,
  country: "de", language: "de", shipping: "any", sort: "newest_first",
  discord_channel_id: "", source_url: "", is_active: true,
  autobuy_enabled: false, autobuy_max_price: null, autobuy_discord_user_id: "",
};

interface FilterFormProps {
  initialValues?: Partial<FilterFormValues>;
  submitLabel: string;
  onSubmit: (values: FilterFormValues) => Promise<void>;
  onCancel: () => void;
}

export default function FilterForm({ initialValues, submitLabel, onSubmit, onCancel }: FilterFormProps) {
  const [values, setValues] = useState<FilterFormValues>({ ...DEFAULT_VALUES, ...initialValues });
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function set<K extends keyof FilterFormValues>(key: K, value: FilterFormValues[K]) {
    setValues((prev) => ({ ...prev, [key]: value }));
  }

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      await onSubmit(values);
    } catch (err) {
      setError(apiErrorMessage(err, "Speichern fehlgeschlagen. Bitte Eingaben prüfen."));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/50" onClick={onCancel}>
      <div
        className="h-[100dvh] w-full max-w-lg overflow-y-auto bg-panel-surface sm:border-l border-line"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-4 sm:px-6 py-4 border-b border-line sticky top-0 z-10 bg-panel-surface" style={{ paddingTop: "max(1rem, env(safe-area-inset-top))" }}>
          <h2 className="text-sm font-medium text-ink-primary">Filter</h2>
          <button onClick={onCancel} className="text-ink-muted hover:text-ink-primary" aria-label="Schließen">
            <X className="h-5 w-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-4 sm:p-6 space-y-6" style={{ paddingBottom: "max(1.5rem, env(safe-area-inset-bottom))" }}>
          <section className="space-y-3">
            <div>
              <label className="label">Name</label>
              <input
                className="w-full"
                value={values.name}
                onChange={(e) => set("name", e.target.value)}
                placeholder="z. B. Nike Polos XS/S"
                required
              />
            </div>
            <label className="flex items-center gap-2 text-sm text-ink-secondary">
              <input
                type="checkbox"
                checked={values.is_active}
                onChange={(e) => set("is_active", e.target.checked)}
                className="rounded"
              />
              Filter aktiv
            </label>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide">Vinted-Link (optional)</h3>
            <div>
              <input
                className="w-full"
                value={values.source_url}
                onChange={(e) => set("source_url", e.target.value)}
                placeholder="https://www.vinted.de/catalog?search_text=nike&brand_ids[]=53..."
              />
              <p className="text-xs text-ink-muted mt-1.5">
                Such auf Vinted mit allen gewünschten Filtern und kopiere die Adresse aus dem Browser hierher. Genau
                diese Suche wird dann überwacht (immer „Neueste zuerst“); das Land ergibt sich aus dem Link. Die
                Felder darunter sind dann nur noch für zusätzliches Feintuning gedacht.
              </p>
            </div>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide">Produkt</h3>
            <div>
              <label className="label">Marke</label>
              <TagInput values={values.brands} onChange={(v) => set("brands", v)} placeholder="Nike, Adidas, ..." />
            </div>
            <div>
              <label className="label">Kategorie</label>
              <TagInput values={values.categories} onChange={(v) => set("categories", v)} placeholder="Polo, T-Shirt, ..." />
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="label">Größe</label>
                <TagInput values={values.sizes} onChange={(v) => set("sizes", v)} placeholder="XS, S, ..." />
              </div>
              <div>
                <label className="label">Zustand</label>
                <TagInput values={values.conditions} onChange={(v) => set("conditions", v)} placeholder="Neu, Sehr gut, ..." />
              </div>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="label">Farbe</label>
                <TagInput values={values.colors} onChange={(v) => set("colors", v)} placeholder="Schwarz, Weiß, ..." />
              </div>
              <div>
                <label className="label">Material</label>
                <TagInput values={values.materials} onChange={(v) => set("materials", v)} placeholder="Baumwolle, ..." />
              </div>
            </div>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide">Preis</h3>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="label">Von (€)</label>
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  className="w-full"
                  value={values.price_min ?? ""}
                  onChange={(e) => set("price_min", e.target.value === "" ? null : Number(e.target.value))}
                />
              </div>
              <div>
                <label className="label">Bis (€)</label>
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  className="w-full"
                  value={values.price_max ?? ""}
                  onChange={(e) => set("price_max", e.target.value === "" ? null : Number(e.target.value))}
                />
              </div>
            </div>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide">Suchtext</h3>
            <div>
              <label className="label">Schlagwörter</label>
              <TagInput values={values.keywords} onChange={(v) => set("keywords", v)} placeholder="dri fit, vintage, ..." />
            </div>
            <div>
              <label className="label">Ausgeschlossene Wörter</label>
              <TagInput
                values={values.excluded_keywords}
                onChange={(v) => set("excluded_keywords", v)}
                placeholder="beschädigt, defekt, ..."
              />
            </div>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide">Herkunft &amp; Versand</h3>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="label">Land</label>
                <select className="w-full" value={values.country} onChange={(e) => set("country", e.target.value)}>
                  {COUNTRIES.map(([code, name]) => (
                    <option key={code} value={code}>
                      {name}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="label">Sprache (Discord-Embed)</label>
                <select className="w-full" value={values.language} onChange={(e) => set("language", e.target.value)}>
                  <option value="de">Deutsch</option>
                  <option value="en">English</option>
                </select>
              </div>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="label">Versand</label>
                <select
                  className="w-full"
                  value={values.shipping}
                  onChange={(e) => set("shipping", e.target.value as FilterFormValues["shipping"])}
                >
                  {SHIPPING_OPTIONS.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="label">Sortierung</label>
                <select
                  className="w-full"
                  value={values.sort}
                  onChange={(e) => set("sort", e.target.value as FilterFormValues["sort"])}
                >
                  {SORT_OPTIONS.map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </div>
            </div>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide">Discord</h3>
            <div>
              <label className="label">Kanal-ID</label>
              <input
                className="w-full"
                value={values.discord_channel_id}
                onChange={(e) => set("discord_channel_id", e.target.value)}
                placeholder="Leer lassen für Standard-Kanal"
              />
            </div>
          </section>

          <section className="space-y-3">
            <h3 className="text-xs font-medium text-ink-muted uppercase tracking-wide">⚡ Autobuy</h3>
            <label className="flex items-center gap-2 text-sm text-ink-secondary">
              <input
                type="checkbox"
                checked={values.autobuy_enabled}
                onChange={(e) => set("autobuy_enabled", e.target.checked)}
                className="rounded"
              />
              Bei neuen Treffern automatisch die Vinted-Kasse vorbereiten
            </label>
            {values.autobuy_enabled && (
              <div>
                <label className="label">Discord-ID des Käufers (dessen /setup-Konto kauft, bekommt die DM)</label>
                <input
                  className="w-full mb-3"
                  required
                  pattern="[0-9]+"
                  value={values.autobuy_discord_user_id}
                  onChange={(e) => set("autobuy_discord_user_id", e.target.value.trim())}
                  placeholder="z. B. 123456789012345678 (steht im Dashboard bei Vinted-Konten)"
                />
                <label className="label">Autobuy nur bis Gesamtpreis (€, inkl. Käuferschutz)</label>
                <input
                  type="number"
                  min={0}
                  step="0.01"
                  className="w-full"
                  required
                  value={values.autobuy_max_price ?? ""}
                  onChange={(e) => set("autobuy_max_price", e.target.value === "" ? null : Number(e.target.value))}
                />
              </div>
            )}
            <p className="text-xs text-ink-muted">
              Der Käufer muss sein Konto in Discord mit /setup verknüpft haben. Der Bot legt sofort die Bestellung an
              (mit gespeicherter Abholstelle) und schickt ihm eine private Nachricht - die Zahlung bestätigt er selbst
              auf Vinted.
            </p>
          </section>

          {error && <p className="text-sm text-danger">{error}</p>}

          <div className="flex gap-3 pt-2">
            <button type="submit" disabled={saving} className="btn-primary flex-1">
              {saving ? "Speichert..." : submitLabel}
            </button>
            <button type="button" onClick={onCancel} className="btn-secondary">
              Abbrechen
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
