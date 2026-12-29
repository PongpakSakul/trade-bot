import { useId, useState } from "react";

export type Point = [number, number | null];
const usd = (n: number) =>
  n.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
const day = (t: number) =>
  new Date(t).toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "America/New_York",
  });

export default function Chart({
  points,
  mini = false,
  equity = false,
}: {
  points: Point[];
  mini?: boolean;
  equity?: boolean;
}) {
  const id = useId();
  const [hover, setHover] = useState<number | null>(null);
  const values = points.flatMap(([, v]) => (v == null ? [] : [v]));
  if (!values.length)
    return mini ? (
      <span>—</span>
    ) : (
      <div className="blank">
        {equity ? "No recorded valuations yet" : "Price history unavailable"}
      </div>
    );
  const low = values.reduce((a, b) => Math.min(a, b)),
    high = values.reduce((a, b) => Math.max(a, b));
  const pad = Math.max((high - low) * 0.1, 0.01);
  const top = high + pad,
    bottom = low - pad;
  const x = (i: number) =>
    points.length === 1 ? 300 : (600 * i) / (points.length - 1);
  const y = (v: number) => (180 * (top - v)) / (top - bottom);
  const segments: number[][] = [];
  let gap = true;
  points.forEach(([, v], i) => {
    if (v == null) {
      gap = true;
      return;
    }
    if (gap) segments.push([]);
    segments[segments.length - 1].push(i);
    gap = false;
  });
  const active = hover != null && points[hover] ? hover : null;
  const labels = Array.from(
    new Set(
      [0, 0.25, 0.5, 0.75, 1].map((n) => Math.round(n * (points.length - 1))),
    ),
  );
  return (
    <div className={mini ? "mini" : "plot"}>
      <svg
        viewBox="0 0 600 180"
        preserveAspectRatio="none"
        role="img"
        aria-label={equity ? "Recorded portfolio equity" : "Daily close prices"}
        onPointerMove={
          mini
            ? undefined
            : (e) => {
                const box = e.currentTarget.getBoundingClientRect();
                setHover(
                  Math.round(
                    ((e.clientX - box.left) / box.width) * (points.length - 1),
                  ),
                );
              }
        }
        onPointerLeave={() => setHover(null)}
      >
        <defs>
          <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
            <stop stopColor="currentColor" stopOpacity=".28" />
            <stop offset="1" stopColor="currentColor" stopOpacity=".01" />
          </linearGradient>
        </defs>
        {!mini &&
          [0, 45, 90, 135, 180].map((v) => (
            <path
              key={v}
              d={`M0 ${v}H600`}
              stroke="#263441"
              strokeDasharray="4 4"
            />
          ))}
        {segments.map((group) => {
          const start = group[0],
            end = group[group.length - 1];
          const line = group
            .map((i, j) => (j ? "L" : "M") + x(i) + " " + y(points[i][1]))
            .join(" ");
          return (
            <g key={start}>
              {!mini && (
                <path
                  d={line + " V180 H" + x(start) + " Z"}
                  fill={`url(#${id})`}
                />
              )}
              <path
                d={line}
                stroke="currentColor"
                strokeWidth={mini ? 1.4 : 2.2}
                vectorEffect="non-scaling-stroke"
                strokeLinejoin="round"
                fill="none"
              />
              {!mini && (end === points.length - 1 || start === end) && (
                <circle
                  cx={x(end)}
                  cy={y(points[end][1])}
                  r="3.5"
                  fill="currentColor"
                />
              )}
            </g>
          );
        })}
        {active != null && (
          <path
            d={`M${x(active)} 0v180`}
            stroke="currentColor"
            strokeDasharray="4 3"
          />
        )}
      </svg>
      {!mini && (
        <>
          {[0, 0.25, 0.5, 0.75, 1].map((t) => (
            <span className="axis" key={t} style={{ top: t * 100 + "%" }}>
              {usd(top - (top - bottom) * t)}
            </span>
          ))}
          {labels.map((i) => (
            <span className="date" key={i} style={{ left: x(i) / 6 + "%" }}>
              {equity ? "#" + (i + 1) : day(points[i][0])}
            </span>
          ))}
          {active != null && (
            <span
              className="tip"
              style={{ left: Math.max(15, Math.min(85, x(active) / 6)) + "%" }}
            >
              {equity
                ? new Date(points[active][0]).toISOString()
                : day(points[active][0])}{" "}
              ·{" "}
              {points[active][1] != null
                ? "$" + usd(points[active][1])
                : "Unavailable"}
            </span>
          )}
        </>
      )}
    </div>
  );
}
