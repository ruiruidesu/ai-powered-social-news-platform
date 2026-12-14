import type { TrendPoint } from "@/lib/api";

/** Post count over time; falls back to rank (inverted) when X gave no counts. */
export default function Sparkline({ points, width = 110, height = 32 }: { points: TrendPoint[]; width?: number; height?: number }) {
  const useCount = points.some((p) => p.tweet_count !== null);
  const values = points.map((p) => (useCount ? p.tweet_count ?? 0 : -p.rank));
  if (values.length < 2) return <span className="small">—</span>;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;
  const pad = 2;
  const xy = values.map((v, i) => {
    const x = pad + (i * (width - 2 * pad)) / (values.length - 1);
    const y = height - pad - ((v - min) * (height - 2 * pad)) / span;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img"
         aria-label={useCount ? "Post count over time" : "Rank over time"}>
      <polyline points={xy.join(" ")} fill="none" stroke="#111111" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
