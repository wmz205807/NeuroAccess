"use client";

import { useLang } from "@/lib/language-context";

/**
 * 大脑分区图（可点击定位）
 * 底图：Gray's Anatomy Plate 728 矢量化版（公有领域，Wikimedia Commons）
 * 每个分区一个编号，点击后滚动并展开右侧对应知识卡片。
 */
type Region = {
  id: string;
  n: number;
  nameKey: string;
  color: string;
  points: string[];
  noteKey: string;
  side: "left" | "right";
  x: number;
  y: number;
  deep?: boolean;
};

const REGIONS: Region[] = [
  { id: "prefrontal_lobe", n: 1, nameKey: "brainRegionPrefrontal", color: "#4D8DFF", side: "left", x: 21, y: 45,
    points: ["计划、决策、设定目标", "抑制冲动、控制情绪", "工作记忆与注意力维持", "语言表达（布罗卡区）", "社交判断与行为规范"],
    noteKey: "brainRegionPrefrontalNote" },
  { id: "parietal_lobe", n: 2, nameKey: "brainRegionParietal", color: "#D8A62E", side: "left", x: 54, y: 24,
    points: ["触觉、温度、疼痛", "空间感知与方向判断", "手眼协调与工具使用", "身体图式（知道肢体在哪）", "数量感与数学直觉"],
    noteKey: "brainRegionParietalNote" },
  { id: "anterior_cingulate", n: 3, nameKey: "brainRegionAcc", color: "#4FA65A", side: "left", x: 47, y: 41,
    points: ["冲突监控与错误检测", "疼痛的情绪成分", "动机、坚持与努力感", "情绪调节", "决策后的结果评估"],
    noteKey: "brainRegionAccNote", deep: true },
  { id: "hypothalamus", n: 4, nameKey: "brainRegionHypothalamus", color: "#C77FB0", side: "left", x: 45, y: 56,
    points: ["体温调节", "饥饿、口渴与能量平衡", "控制垂体与内分泌", "昼夜节律", "应激时的激素反应"],
    noteKey: "brainRegionHypothalamusNote", deep: true },
  { id: "amygdala", n: 5, nameKey: "brainRegionAmygdala", color: "#E0679A", side: "left", x: 50, y: 64,
    points: ["识别恐惧与威胁", "恐惧条件反射学习", "情绪记忆的强度标记", "警觉与攻击反应", "解读他人表情"],
    noteKey: "brainRegionAmygdalaNote", deep: true },
  { id: "occipital_lobe", n: 6, nameKey: "brainRegionOccipital", color: "#D9738F", side: "right", x: 85, y: 47,
    points: ["视觉信息的初级处理", "颜色、形状、边缘识别", "运动与深度感知", "视觉想象与梦境画面", "协助面孔识别"],
    noteKey: "brainRegionOccipitalNote" },
  { id: "temporal_lobe", n: 7, nameKey: "brainRegionTemporal", color: "#6FA84B", side: "right", x: 44, y: 70,
    points: ["听觉信息处理", "语言理解（韦尼克区）", "长期记忆存储", "物体与人脸识别", "音乐与韵律感知"],
    noteKey: "brainRegionTemporalNote" },
  { id: "hippocampus", n: 8, nameKey: "brainRegionHippocampus", color: "#7C6BD6", side: "right", x: 56, y: 68,
    points: ["形成新的长期记忆", "空间导航（位置细胞）", "记忆巩固与提取", "情景记忆（何时何地）", "长期压力下易受损"],
    noteKey: "brainRegionHippocampusNote", deep: true },
  { id: "brainstem", n: 9, nameKey: "brainRegionBrainstem", color: "#C9A46A", side: "right", x: 66, y: 82,
    points: ["控制呼吸与心跳", "调节血压", "睡眠-觉醒周期", "吞咽、咳嗽等反射", "大脑与身体的信号中转"],
    noteKey: "brainRegionBrainstemNote" },
  { id: "cerebellum", n: 10, nameKey: "brainRegionCerebellum", color: "#3F9E8F", side: "right", x: 76, y: 84,
    points: ["平衡与姿势维持", "精细动作协调", "运动技能学习（如骑车）", "动作节律与计时", "参与注意力与语言流畅度"],
    noteKey: "brainRegionCerebellumNote" },
];

export default function BrainMap({ onSelect }: { onSelect?: (id: string) => void }) {
  const { t } = useLang();
  return (
    <div className="rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-4 sm:p-6">
      <div className="mb-5">
        <h3 className="text-base font-bold text-[var(--color-text)]">{t("brainMapTitle")}</h3>
        <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
          {t("brainMapHint")}
        </p>
      </div>

      <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)_minmax(0,1fr)] lg:items-start">
        <div className="order-2 space-y-2.5 lg:order-1">
          {REGIONS.filter((r) => r.side === "left").map((r) => <Card key={r.id} r={r} onSelect={onSelect} />)}
        </div>

        <div className="order-1 lg:order-2 lg:sticky lg:top-4">
          <div className="relative mx-auto w-full max-w-[520px]">
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/brain/lobes.svg" alt="大脑分区（侧视）" className="w-full" draggable={false} />

            {REGIONS.map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => onSelect?.(r.id)}
                title={`${t(r.nameKey)}｜${t(r.noteKey)}`}
                aria-label={t(r.nameKey)}
                className="absolute flex h-6 w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full text-[10px] font-bold text-white shadow-md transition-transform hover:scale-125 focus:outline-none focus:ring-2 focus:ring-offset-1"
                style={{
                  left: `${r.x}%`,
                  top: `${r.y}%`,
                  background: r.color,
                  border: r.deep ? "1.5px dashed rgba(255,255,255,0.9)" : "none",
                }}
              >
                {r.n}
              </button>
            ))}
          </div>
        </div>

        <div className="order-3 space-y-2.5">
          {REGIONS.filter((r) => r.side === "right").map((r) => <Card key={r.id} r={r} onSelect={onSelect} />)}
        </div>
      </div>
    </div>
  );
}

// 2026-12-05：四周卡片只留名字（用户要求），详细说明统一放在下方卡片里，
// 点击名字滚到对应卡片并展开。
function Card({ r, onSelect }: { r: Region; onSelect?: (id: string) => void }) {
  const { t } = useLang();
  return (
    <button
      type="button"
      onClick={() => onSelect?.(r.id)}
      title={t(r.noteKey)}
      className="group flex w-full items-center gap-2 rounded-xl border px-2.5 py-2 text-left transition-colors hover:brightness-[0.97]"
      style={{ borderColor: `${r.color}66`, background: `${r.color}10` }}
    >
      <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[10px] font-bold text-white" style={{ background: r.color }}>
        {r.n}
      </span>
      <span className="text-xs font-bold text-[var(--color-text)]">{t(r.nameKey)}</span>
      {r.deep && <span className="text-[9px] text-[var(--color-text-secondary)] opacity-70">{t("brainRegionDeep")}</span>}
      <span className="ml-auto text-[11px] opacity-30 transition-opacity group-hover:opacity-70">›</span>
    </button>
  );
}
