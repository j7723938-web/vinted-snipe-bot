import type { LucideIcon } from "lucide-react";

interface StatusCardProps {
  label: string;
  value: string;
  unit?: string;
  icon: LucideIcon;
  tone?: "default" | "ok" | "warn" | "danger";
}

const TONE_CLASSES: Record<NonNullable<StatusCardProps["tone"]>, string> = {
  default: "text-ink-primary",
  ok: "text-ok",
  warn: "text-warn",
  danger: "text-danger",
};

export default function StatusCard({ label, value, unit, icon: Icon, tone = "default" }: StatusCardProps) {
  return (
    <div className="card px-5 py-4">
      <div className="flex items-center justify-between mb-3">
        <span className="text-xs font-medium text-ink-secondary">{label}</span>
        <Icon className="h-4 w-4 text-ink-muted" strokeWidth={2} />
      </div>
      <div className={`font-mono text-2xl tabular-nums ${TONE_CLASSES[tone]}`}>
        {value}
        {unit && <span className="text-sm text-ink-muted ml-1">{unit}</span>}
      </div>
    </div>
  );
}
