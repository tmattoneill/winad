/** A tiny SVG polyline of bids per bucket (60 buckets). Flat at the bottom when silent. */
export default function Sparkline({
  values,
  width = 120,
  height = 18,
  title,
}: {
  values: number[];
  width?: number;
  height?: number;
  title?: string;
}) {
  const max = Math.max(1, ...values);
  const n = Math.max(2, values.length);
  const step = width / (n - 1);
  const points = values
    .map((v, i) => `${(i * step).toFixed(1)},${(height - 1 - (v / max) * (height - 3)).toFixed(1)}`)
    .join(" ");
  const active = values.some((v) => v > 0);
  return (
    <svg
      className={`spark${active ? " active" : ""}`}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={title ?? "bids over time"}
    >
      {title && <title>{title}</title>}
      <polyline points={points} fill="none" strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
