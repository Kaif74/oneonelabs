import { cn } from "@/lib/utils";

function buildLinePath(values: number[], width: number, height: number, padding = 8) {
  const min = Math.min(...values);
  const max = Math.max(...values);
  const range = max - min || 1;
  const step = (width - padding * 2) / Math.max(values.length - 1, 1);
  const points = values.map((value, index) => ({
    x: padding + index * step,
    y: padding + (1 - (value - min) / range) * (height - padding * 2),
  }));

  let path = `M ${points[0].x} ${points[0].y}`;
  for (let i = 1; i < points.length; i += 1) {
    const previous = points[i - 1];
    const current = points[i];
    const midX = (previous.x + current.x) / 2;
    path += ` C ${midX} ${previous.y}, ${midX} ${current.y}, ${current.x} ${current.y}`;
  }
  return { path, points };
}

export function AreaChart({
  data,
  height = 160,
  color = "var(--color-text-primary)",
  labels = true,
  className,
}: {
  data: number[];
  height?: number;
  color?: string;
  labels?: boolean;
  className?: string;
}) {
  const width = 720;
  const { path, points } = buildLinePath(data, width, height, 14);
  const area = `${path} L ${width - 14} ${height} L 14 ${height} Z`;
  const gradientId = `area-${color.replace(/[^a-zA-Z0-9]/g, "")}`;

  return (
    <div className={cn("w-full", className)}>
      <svg
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        className="w-full"
        style={{ height }}
        aria-hidden
      >
        <defs>
          <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity="0.14" />
            <stop offset="100%" stopColor={color} stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0.25, 0.5, 0.75].map((ratio) => (
          <line
            key={ratio}
            x1="0"
            x2={width}
            y1={height * ratio}
            y2={height * ratio}
            stroke="var(--color-border)"
            strokeWidth="1"
            vectorEffect="non-scaling-stroke"
          />
        ))}
        <path d={area} fill={`url(#${gradientId})`} />
        <path
          d={path}
          fill="none"
          stroke={color}
          strokeWidth="1.75"
          strokeLinecap="round"
          vectorEffect="non-scaling-stroke"
        />
        {points.map((point, index) => (
          <circle
            key={index}
            cx={point.x}
            cy={point.y}
            r="3"
            fill="var(--color-background-surface)"
            stroke={color}
            strokeWidth="1.5"
            vectorEffect="non-scaling-stroke"
            className="opacity-0 transition-opacity hover:opacity-100"
          />
        ))}
      </svg>
      {labels ? (
        <div className="mt-2 flex justify-between px-1 font-mono text-[10px] text-subtle-foreground">
          {data.map((_, index) => (
            <span key={index}>D{index + 1}</span>
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function Sparkline({
  data,
  color = "var(--color-text-primary)",
  className,
}: {
  data: number[];
  color?: string;
  className?: string;
}) {
  const width = 132;
  const height = 36;
  const { path, points } = buildLinePath(data, width, height, 3);
  return (
    <svg
      viewBox={`0 0 ${width} ${height}`}
      preserveAspectRatio="none"
      className={cn("h-9 w-[132px]", className)}
      aria-hidden
    >
      <path
        d={`${path} L ${width - 3} ${height} L 3 ${height} Z`}
        fill={color}
        opacity="0.05"
      />
      <path
        d={path}
        fill="none"
        stroke={color}
        strokeWidth="1.5"
        strokeLinecap="round"
        vectorEffect="non-scaling-stroke"
      />
      <circle cx={points[points.length - 1].x} cy={points[points.length - 1].y} r="2.5" fill={color} />
    </svg>
  );
}

export function DonutChart({
  segments,
  total,
  label,
}: {
  segments: { label: string; value: number; color: string }[];
  total: number;
  label: string;
}) {
  let offset = 0;
  return (
    <div className="flex items-center gap-8">
      <div className="relative size-36 shrink-0">
        <svg viewBox="0 0 100 100" className="size-full -rotate-90">
          <circle cx="50" cy="50" r="41" fill="none" stroke="var(--color-background-muted)" strokeWidth="12" />
          {segments.map((segment) => {
            const percent = (segment.value / total) * 100;
            const circle = (
              <circle
                key={segment.label}
                cx="50"
                cy="50"
                r="41"
                fill="none"
                stroke={segment.color}
                strokeWidth="12"
                pathLength="100"
                strokeDasharray={`${percent} ${100 - percent}`}
                strokeDashoffset={-offset}
                strokeLinecap="butt"
              />
            );
            offset += percent;
            return circle;
          })}
        </svg>
        <div className="absolute inset-0 grid place-items-center text-center">
          <div>
            <div className="text-xl font-semibold tracking-[-0.03em]">{total}</div>
            <div className="text-[10px] uppercase tracking-wider text-subtle-foreground">
              {label}
            </div>
          </div>
        </div>
      </div>
      <div className="min-w-0 flex-1 space-y-2.5">
        {segments.map((segment) => (
          <div key={segment.label} className="flex items-center gap-2 text-xs">
            <span
              className="size-2 shrink-0 rounded-[2px]"
              style={{ backgroundColor: segment.color }}
            />
            <span className="flex-1 text-muted-foreground">{segment.label}</span>
            <span className="font-mono text-[11px] tabular-nums text-foreground">
              {Math.round((segment.value / total) * 100)}%
            </span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function MiniBars({
  data,
  max,
  className,
}: {
  data: number[];
  max?: number;
  className?: string;
}) {
  const ceiling = max ?? Math.max(...data);
  return (
    <div className={cn("flex h-16 items-end gap-1.5", className)}>
      {data.map((value, index) => (
        <div
          key={index}
          className="w-full rounded-[3px] bg-surface-strong transition-colors hover:bg-border-strong"
          style={{ height: `${Math.max((value / ceiling) * 100, 4)}%` }}
        />
      ))}
    </div>
  );
}
