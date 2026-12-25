import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { useEffect, useState, type ReactNode } from "react";
import { LayoutDashboard, ListFilter, ScrollText, Star, Settings, LogOut, Menu, X, type LucideIcon } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import { useStatus } from "../hooks/useStatus";

type NavItem = { to: string; label: string; icon: LucideIcon; end: boolean };

const ITEMS: NavItem[] = [
  { to: "/", label: "Übersicht", icon: LayoutDashboard, end: true },
  { to: "/filters", label: "Filter", icon: ListFilter, end: false },
  { to: "/favorites", label: "Favoriten", icon: Star, end: false },
  { to: "/logs", label: "Logs", icon: ScrollText, end: false },
  { to: "/settings", label: "Einstellungen", icon: Settings, end: false },
];

const navClass = ({ isActive }: { isActive: boolean }) =>
  `flex items-center gap-2.5 rounded-md px-3 py-2.5 md:py-2 text-sm transition-colors ${
    isActive ? "bg-accent-subtle text-accent font-medium" : "text-ink-secondary hover:bg-panel-raised hover:text-ink-primary"
  }`;

export default function Layout({ children }: { children: ReactNode }) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const status = useStatus();
  const [menuOpen, setMenuOpen] = useState(false);

  useEffect(() => setMenuOpen(false), [location.pathname]);

  const handleLogout = async () => {
    await logout();
    navigate("/login");
  };

  const brand = (
    <div className="flex items-center gap-2 min-w-0">
      <img src="/favicon.svg" alt="" className="h-6 w-6 shrink-0" />
      <span className="font-medium text-ink-primary truncate">Vinted Snipe-Bot</span>
      <span
        className={`h-2 w-2 rounded-full shrink-0 ${status?.bot_online ? "bg-ok" : "bg-danger"}`}
        title={status?.bot_online ? "Discord-Bot online" : "Discord-Bot offline"}
      />
    </div>
  );

  const sidebar = (
    <>
      <nav className="flex-1 overflow-y-auto px-3 py-4 space-y-1">
        {ITEMS.map(({ to, label, icon: Icon, end }) => (
          <NavLink key={to} to={to} end={end} className={navClass}>
            <Icon className="h-4 w-4" strokeWidth={2} />
            {label}
          </NavLink>
        ))}
      </nav>
      <div className="px-3 py-4 border-t border-line">
        <div className="px-3 pb-2 text-xs text-ink-muted truncate">{user?.username}</div>
        <button onClick={handleLogout} className="btn-secondary w-full justify-start">
          <LogOut className="h-4 w-4" strokeWidth={2} />
          Abmelden
        </button>
      </div>
    </>
  );

  return (
    <div className="app-backdrop fixed inset-0 flex overflow-hidden">
      <aside className="hidden md:flex w-60 shrink-0 glass-side flex-col">
        <div className="px-5 py-5 border-b border-line">{brand}</div>
        {sidebar}
      </aside>

      {menuOpen && (
        <div className="md:hidden fixed inset-0 z-40 bg-black/20" onClick={() => setMenuOpen(false)}>
          <aside
            className="absolute left-0 top-0 bottom-0 w-72 max-w-[85vw] glass-sheet flex flex-col overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between px-5 py-4 border-b border-line">
              {brand}
              <button onClick={() => setMenuOpen(false)} className="p-2 -mr-2 text-ink-muted" aria-label="Menü schließen">
                <X className="h-5 w-5" />
              </button>
            </div>
            {sidebar}
          </aside>
        </div>
      )}

      <div className="flex-1 min-w-0 flex flex-col">
        <header className="md:hidden flex items-center gap-3 px-4 py-2.5 glass-bar">
          <button onClick={() => setMenuOpen(true)} className="glass-btn h-9 w-9 -ml-1" aria-label="Menü öffnen">
            <Menu className="h-5 w-5" />
          </button>
          {brand}
        </header>
        <main className="flex-1 overflow-y-auto overflow-x-hidden">
          <div className="max-w-6xl mx-auto px-3 sm:px-4 pt-4 pb-6 md:px-8 md:py-8 min-w-0 break-words">{children}</div>
        </main>
      </div>
    </div>
  );
}
