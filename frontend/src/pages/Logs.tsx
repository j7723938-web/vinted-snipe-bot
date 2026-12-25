import { useEffect, useRef, useState } from "react";
import { api, wsUrl } from "../api/client";
import type { LogEntry } from "../types";

const LEVEL_COLORS: Record<LogEntry["level"], string> = {
  DEBUG: "text-ink-muted",
  INFO: "text-ink-secondary",
  WARNING: "text-warn",
  ERROR: "text-danger",
};

const LEVELS: Array<LogEntry["level"] | "ALL"> = ["ALL", "DEBUG", "INFO", "WARNING", "ERROR"];

export default function Logs() {
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [levelFilter, setLevelFilter] = useState<(typeof LEVELS)[number]>("ALL");
  const [connected, setConnected] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const nextIdRef = useRef(0);

  useEffect(() => {
    api.get<LogEntry[]>("/logs", { params: { limit: 200 } }).then((res) => {
      setEntries([...res.data].reverse());
    });
  }, []);

  useEffect(() => {
    const socket = new WebSocket(wsUrl("/api/ws/logs"));
    socket.onopen = () => setConnected(true);
    socket.onclose = () => setConnected(false);
    socket.onmessage = (event) => {
      const payload = JSON.parse(event.data);
      nextIdRef.current -= 1;
      setEntries((prev) => [...prev.slice(-499), { id: nextIdRef.current, ...payload }]);
    };
    return () => socket.close();
  }, []);

  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight });
  }, [entries]);

  const visible = levelFilter === "ALL" ? entries : entries.filter((e) => e.level === levelFilter);

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-medium text-ink-primary">Logs</h1>
          <p className="text-sm text-ink-secondary mt-1">
            {connected ? "Live verbunden" : "Verbindung wird aufgebaut..."}
          </p>
        </div>
        <div className="flex gap-1 scroll-x max-w-full">
          {LEVELS.map((lvl) => (
            <button
              key={lvl}
              onClick={() => setLevelFilter(lvl)}
              className={`px-3 py-1.5 rounded-md text-xs font-medium ${
                levelFilter === lvl ? "bg-accent-subtle text-accent" : "text-ink-secondary hover:bg-panel-raised"
              }`}
            >
              {lvl}
            </button>
          ))}
        </div>
      </div>

      <div ref={listRef} className="card p-3 md:p-4 h-[65dvh] md:h-[70vh] overflow-y-auto font-mono text-xs space-y-1.5 md:space-y-1">
        {visible.length === 0 && <p className="text-ink-muted">Keine Log-Einträge.</p>}
        {visible.map((entry) => (
          <div key={entry.id} className="flex flex-wrap md:flex-nowrap gap-x-3 gap-y-0.5 border-b border-line/50 pb-1.5 md:border-0 md:pb-0">
            <span className="text-ink-muted shrink-0">
              {new Date(entry.created_at).toLocaleTimeString("de-DE")}
            </span>
            <span className={`shrink-0 md:w-16 ${LEVEL_COLORS[entry.level]}`}>{entry.level}</span>
            <span className="text-ink-muted shrink-0 hidden md:inline">{entry.module}</span>
            <span className="text-ink-primary break-words basis-full md:basis-auto">{entry.message}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
