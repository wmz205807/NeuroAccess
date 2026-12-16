/**
 * 大脑分区示意图（侧视轮廓 + 目标区域高亮）
 * 纯 SVG，无外部图片依赖，配色跟随站点主题。
 */
export default function BrainDiagram({
  region,
  color = "#4D8DFF",
  size = 160,
}: {
  region: string;
  color?: string;
  size?: number;
}) {
  const on = (k: string) => (region === k ? 1 : 0);
  const fill = (k: string) => (on(k) ? color : "rgba(120,140,170,0.18)");
  const stroke = (k: string) => (on(k) ? color : "rgba(120,140,170,0.45)");

  const deep: Record<string, { cx: number; cy: number; r: number }> = {
    amygdala: { cx: 118, cy: 92, r: 7 },
    hippocampus: { cx: 104, cy: 96, r: 9 },
    hypothalamus: { cx: 96, cy: 80, r: 6 },
    anterior_cingulate: { cx: 86, cy: 58, r: 8 },
  };
  const d = deep[region];

  return (
    <svg viewBox="0 0 200 140" width={size} height={(size * 140) / 200} role="img" aria-label={region}>
      {/* 大脑皮层轮廓 */}
      <ellipse cx="100" cy="66" rx="66" ry="46" fill="rgba(120,140,170,0.10)" stroke="rgba(120,140,170,0.55)" strokeWidth="1.2" />

      {/* 额叶（前部） */}
      <path d="M40 58 Q38 30 66 24 L86 24 Q70 44 70 66 Q70 78 76 88 Q52 84 44 70 Z"
        fill={fill("prefrontal_lobe")} stroke={stroke("prefrontal_lobe")} strokeWidth="1" opacity="0.9" />
      {/* 顶叶（上部中间） */}
      <path d="M88 24 Q118 18 140 34 L140 52 Q118 58 96 56 Q88 44 88 24 Z"
        fill={fill("parietal_lobe")} stroke={stroke("parietal_lobe")} strokeWidth="1" opacity="0.9" />
      {/* 枕叶（后部） */}
      <path d="M142 34 Q168 46 166 70 Q162 86 146 92 L140 66 Q140 48 142 34 Z"
        fill={fill("occipital_lobe")} stroke={stroke("occipital_lobe")} strokeWidth="1" opacity="0.9" />
      {/* 颞叶（下部侧方） */}
      <path d="M78 90 Q96 98 122 96 Q136 94 140 86 L142 100 Q128 112 104 110 Q86 108 78 98 Z"
        fill={fill("temporal_lobe")} stroke={stroke("temporal_lobe")} strokeWidth="1" opacity="0.9" />

      {/* 脑干 */}
      <path d="M96 104 Q100 118 104 126 Q110 120 110 104 Z"
        fill={fill("brainstem")} stroke={stroke("brainstem")} strokeWidth="1" />
      {/* 小脑 */}
      <ellipse cx="132" cy="108" rx="20" ry="12"
        fill={fill("cerebellum")} stroke={stroke("cerebellum")} strokeWidth="1" />

      {/* 深部结构 */}
      <circle cx="118" cy="92" r="7" fill={fill("amygdala")} stroke={stroke("amygdala")} strokeWidth="1" />
      <ellipse cx="104" cy="96" rx="10" ry="6" fill={fill("hippocampus")} stroke={stroke("hippocampus")} strokeWidth="1" />
      <circle cx="96" cy="80" r="6" fill={fill("hypothalamus")} stroke={stroke("hypothalamus")} strokeWidth="1" />
      <ellipse cx="86" cy="58" rx="9" ry="7" fill={fill("anterior_cingulate")} stroke={stroke("anterior_cingulate")} strokeWidth="1" />

      {/* 定位引线（有深部结构时指向它） */}
      {d && (
        <g>
          <line x1={d.cx} y1={d.cy} x2="176" y2="26" stroke={color} strokeWidth="1" strokeDasharray="3 2" />
          <circle cx={d.cx} cy={d.cy} r="2.5" fill={color} />
        </g>
      )}
    </svg>
  );
}
