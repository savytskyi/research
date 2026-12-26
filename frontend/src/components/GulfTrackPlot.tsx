type Position = { latitude: number; longitude: number; time?: string; valid_at?: string; kind?: string }
export function GulfTrackPlot({ observed, forecast = [] }: { observed: Position[]; forecast?: Position[] }) {
  const x = (lon: number) => (lon + 105) * 16
  const y = (lat: number) => (45 - lat) * 16
  const points = (rows: Position[]) => rows.map(p => `${x(p.longitude)},${y(p.latitude)}`).join(' ')
  return <div className="space-y-2">
    <svg
      viewBox="0 0 720 560"
      role="img"
      aria-label="Gulf storm positions and forecast track; solid observed or estimated positions, dashed forecast"
      className="w-full max-h-96 rounded border border-edge bg-ink"
    >
      {[
        -100,
        -90,
        -80,
        -70
      ].map(lon => <g key={lon}>
        <line
          x1={x(lon)}
          x2={x(lon)}
          y1={0}
          y2={560}
          stroke="#334155"
        />
        <text
          x={x(lon)+4}
          y={545}
          fill="#94a3b8"
          fontSize="12"
        >{lon}°</text>
      </g>)}
      {[
        15,
        20,
        25,
        30,
        35,
        40
      ].map(lat => <g key={lat}>
        <line
          x1={0}
          x2={720}
          y1={y(lat)}
          y2={y(lat)}
          stroke="#334155"
        />
        <text
          x={4}
          y={y(lat)-4}
          fill="#94a3b8"
          fontSize="12"
        >{lat}°N</text>
      </g>)}
      <rect x={x(-98)} y={y(31.5)} width={18*16} height={13.5*16} fill="#4cc9f0" fillOpacity={0.08} stroke="#4cc9f0" />
      <svg x={0} y={0} width={720} height={560} overflow="hidden">
        <polyline points={points(observed)} fill="none" stroke="#f472b6" strokeWidth={2} />
        <polyline
          points={points([
            ...(observed.length ? [observed[observed.length-1]] : []),
            ...forecast
          ])}
          fill="none"
          stroke="#a78bfa"
          strokeWidth={2}
          strokeDasharray="7 5"
        />
        {[
          ...observed,
          ...forecast
        ].map((p,i) => <circle
          key={`${p.time || p.valid_at || 'position'}-${i}`}
          cx={x(p.longitude)}
          cy={y(p.latitude)}
          r={3}
          fill={i < observed.length ? '#f472b6' : '#a78bfa'}
        >
          <title>{p.time || p.valid_at || 'Advisory position'} · {p.latitude}, {p.longitude} · {p.kind || 'advisory estimate'}</title>
        </circle>)}
      </svg>
    </svg>
    <p className="text-xs text-muted">Pink: reported positions. Dashed purple: forecast. Cyan box: approximate Gulf context. Clipped to 105–60°W, 10–45°N;
      no offshore asset exposure or shutdown is inferred from proximity.</p>
  </div>
}
