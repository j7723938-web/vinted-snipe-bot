import { useEffect, useState } from "react";
import { ExternalLink, Trash2, Star } from "lucide-react";
import { api } from "../api/client";
import type { FavoriteListing } from "../types";

export default function Favorites() {
  const [favorites, setFavorites] = useState<FavoriteListing[]>([]);
  const [loading, setLoading] = useState(true);

  async function reload() {
    const res = await api.get<FavoriteListing[]>("/favorites");
    setFavorites(res.data);
  }

  useEffect(() => {
    reload().finally(() => setLoading(false));
  }, []);

  async function handleRemove(id: number) {
    await api.delete(`/favorites/${id}`);
    await reload();
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-lg font-medium text-ink-primary">Favoriten</h1>
        <p className="text-sm text-ink-secondary mt-1">
          Inserate, die du über den „Merken“-Button im Discord-Embed gespeichert hast. Das ist eine eigene Liste in
          diesem Dashboard - dein Vinted-Konto ist damit nicht verknüpft.
        </p>
      </div>

      {loading ? (
        <p className="text-sm text-ink-muted">Wird geladen...</p>
      ) : favorites.length === 0 ? (
        <div className="card p-8 text-center flex flex-col items-center gap-2">
          <Star className="h-6 w-6 text-ink-muted" />
          <p className="text-sm text-ink-secondary">Noch keine Favoriten gemerkt.</p>
        </div>
      ) : (
        <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
          {favorites.map((item) => (
            <div key={item.id} className="card overflow-hidden group">
              <div className="aspect-square bg-panel-raised overflow-hidden">
                {item.image_urls[0] && (
                  <img src={item.image_urls[0]} alt={item.title} className="w-full h-full object-cover" />
                )}
              </div>
              <div className="p-3">
                <p className="text-sm text-ink-primary truncate">{item.title}</p>
                <p className="text-xs text-ink-secondary mt-0.5">
                  {item.brand ?? "-"} · {item.price_amount != null ? `${item.price_amount} ${item.price_currency}` : "-"}
                </p>
                <div className="flex items-center gap-2 mt-2">
                  <a
                    href={item.url}
                    target="_blank"
                    rel="noreferrer"
                    className="btn-secondary flex-1 text-xs py-1.5"
                  >
                    <ExternalLink className="h-3.5 w-3.5" />
                    Öffnen
                  </a>
                  <button onClick={() => handleRemove(item.id)} className="p-1.5 text-ink-muted hover:text-danger">
                    <Trash2 className="h-4 w-4" />
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
