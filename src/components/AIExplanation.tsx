"use client";

import { useEffect, useState } from "react";
import { useLang } from "@/lib/language-context";
import { User, GraduationCap, Microscope } from "lucide-react";

// 2026-11-25：同一页面可能有多个实例（移动/桌面布局），共享内存缓存与在途请求，
// 避免同一份翻译被请求多次（否则会撞上 3 次/分钟的后端限流）。
const LAYER_MEMO = new Map<string, Record<string, string>>();
const LAYER_INFLIGHT = new Map<string, Promise<Record<string, string> | null>>();

type ExplanationData = {
  explanations?: {
    zh?: { beginner?: string; student?: string; research?: string };
    en?: { beginner?: string; student?: string; research?: string };
  } | {
    beginner?: string;
    student?: string;
    research?: string;
  };
  confidence?: {
    level?: string;
    reason?: string;
  };
  limitations?: string[];
  disclaimer?: {
    zh?: string;
    en?: string;
  } | string;
};

export default function AIExplanation({ data, reportId }: { data: ExplanationData | null | undefined; reportId?: string }) {
  // 2026-12-02：三段解释默认折叠，避免一屏塞满长文；需要时再展开
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const { lang, t } = useLang();

  // 2026-11-21：其它语言层缺失时（旧报告只有 en/zh/de/ja，且 de/ja 可能是英文），
  // 按需向后端要一次翻译，后端会写回 DB，之后永久命中缓存。
  const [fetchedLayer, setFetchedLayer] = useState<Record<string, string> | null>(null);
  const [loadingLayer, setLoadingLayer] = useState(false);

  useEffect(() => {
    setFetchedLayer(null);
    const raw = (data?.explanations || {}) as any;
    if (!reportId || !raw || typeof raw.beginner === "string") return;
    const current = raw[lang] || {};
    const enLayer = raw["en"] || {};
    const isPlaceholder = !current.beginner || current.beginner === enLayer.beginner;
    if (!isPlaceholder) return;
    const token = typeof window !== "undefined" ? localStorage.getItem("neuroaccess-token") : null;
    if (!token) return;
    // 2026-11-25：本地缓存已翻译的层，避免每次进详情都等一次接口
    const cacheKey = `na-explain:${reportId}:${lang}`;
    const memo = LAYER_MEMO.get(cacheKey);
    if (memo) { setFetchedLayer(memo); return; }
    try {
      const rawCached = localStorage.getItem(cacheKey);
      if (rawCached) {
        const parsed = JSON.parse(rawCached);
        if (parsed && parsed.beginner) { LAYER_MEMO.set(cacheKey, parsed); setFetchedLayer(parsed); return; }
      }
    } catch {}
    let cancelled = false;
    setLoadingLayer(true);
    const inflight = LAYER_INFLIGHT.get(cacheKey);
    if (inflight) {
      inflight.then((layer) => {
        if (!cancelled && layer) { setFetchedLayer(layer); }
      }).finally(() => { if (!cancelled) setLoadingLayer(false); });
      return () => { cancelled = true; };
    }
    const req = fetch("/api/reports/explain", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify({ id: reportId, lang }),
    });
    LAYER_INFLIGHT.set(cacheKey, req.then((r) => r.json()).then((j) => (j && j.layer) || null));
    req
      .then((r) => r.json())
      .then((j) => {
        if (!j?.success || !j.layer) return null;
        LAYER_MEMO.set(cacheKey, j.layer);
        try { localStorage.setItem(cacheKey, JSON.stringify(j.layer)); } catch {}
        if (!cancelled) setFetchedLayer(j.layer);
        return j.layer;
      })
      .finally(() => { LAYER_INFLIGHT.delete(cacheKey); })
      .catch(() => {})
      .finally(() => { if (!cancelled) setLoadingLayer(false); });
    return () => { cancelled = true; };
  }, [data, reportId, lang]);

  // 兼容两种 explanations 格式：{zh:{...}, en:{...}} 和 扁平 {...}
  const rawExplanations = data?.explanations || {};
  const explanations: Record<string, string> = {};
  if (typeof (rawExplanations as any).beginner === "string") {
    // 扁平格式（旧数据兼容）
    Object.assign(explanations, rawExplanations);
  } else {
    // 嵌套格式：{zh: {...}, en: {...}}
    const langLayer = ((rawExplanations as any)[lang]) || {};
    Object.assign(explanations, langLayer);
    if (fetchedLayer) Object.assign(explanations, fetchedLayer);
    // 当前语言缺失时，用 en 层回退（避免显示"该报告解释生成失败"）
    const enLayer = ((rawExplanations as any)["en"]) || {};
    for (const k of ["beginner", "student", "research"]) {
      if (!explanations[k] && enLayer[k]) explanations[k] = enLayer[k];
    }
  }

  // 强制三层解释长度严格递增：入门 < 进阶 < 研究。
  // 旧报告/个别 AI 输出可能低档反而更长（用户多次反馈"学习/进阶档怎么比研究档还长"），
  // 生成端已尽力保证，但历史固化内容不会自动重排 → 这里在展示端按句截断低档，保证层次不乱。
  const MODE_ORDER = ["beginner", "student", "research"];
  function cutBySentence(text: string, maxLen: number): string {
    if (!text || text.length <= maxLen) return text;
    const segs = String(text).split(/(?<=[。！？；；\n.!?])/);
    let buf = "";
    for (const sg of segs) {
      if (sg && buf.length + sg.length <= maxLen) buf += sg;
      else if (sg) break;
    }
    const out = buf.trim();
    return out || (String(text).slice(0, Math.max(1, maxLen)).trim() + "…");
  }
  for (let pass = 0; pass < 5; pass++) {
    let changed = false;
    for (let i = 1; i < MODE_ORDER.length; i++) {
      const prevK = MODE_ORDER[i - 1];
      const curK = MODE_ORDER[i];
      const prev = explanations[prevK];
      const cur = explanations[curK];
      if (prev && cur && prev.length >= cur.length) {
        explanations[prevK] = cutBySentence(prev, Math.max(30, cur.length - 1));
        changed = true;
      }
    }
    if (!changed) break;
  }

  const modes = [
    {
      key: "beginner" as const,
      label: t("beginnerMode"),
      icon: User,
      card: "border-green-200 bg-[var(--color-surface)] dark:border-green-900/50",
      iconBox: "bg-green-50 dark:bg-green-950/30",
      iconColor: "text-green-600 dark:text-green-400",
    },
    {
      key: "student" as const,
      label: t("studentMode"),
      icon: GraduationCap,
      card: "border-blue-200 bg-[var(--color-surface)] dark:border-blue-900/50",
      iconBox: "bg-blue-50 dark:bg-blue-950/30",
      iconColor: "text-blue-600 dark:text-blue-400",
    },
    {
      key: "research" as const,
      label: t("researchMode"),
      icon: Microscope,
      card: "border-purple-200 bg-[var(--color-surface)] dark:border-purple-900/50",
      iconBox: "bg-purple-50 dark:bg-purple-950/30",
      iconColor: "text-purple-600 dark:text-purple-400",
    },
  ];

  // 2026-12-02：进阶解释字数太多，单独压到 120 字；其余保持 200
  const LIMITS: Record<string, number> = { beginner: 200, student: 120, research: 200 };

  // 新报告本身已限 1:2:3（≤390 字），直接全显；
  // 旧报告正文很长，超过 320 字才折叠并给「展开全文」，避免一屏全是字。
  const CLAMP = 120;

  return (
    <div className="space-y-6">
      <div className="grid gap-5 lg:grid-cols-3">
        {modes.map((mode) => {
          const text = explanations[mode.key] || t("explanationFailed");
          const Icon = mode.icon;
          const paragraphs = String(text).split("\n").map((p) => p.trim()).filter(Boolean);

          return (
            <section key={mode.key} className={`rounded-2xl border p-6 shadow-sm ${mode.card}`}>
              <div className="mb-4 flex items-center gap-3">
                <div className={`flex h-10 w-10 items-center justify-center rounded-xl ${mode.iconBox}`}>
                  <Icon className={`h-5 w-5 ${mode.iconColor}`} />
                </div>
                <div>
                  <div className="text-xs font-medium uppercase tracking-wide text-[var(--color-text-secondary)]">{t("aiExplanation")}</div>
                  <h3 className="font-bold text-[var(--color-text)]">{mode.label}</h3>
                </div>
              </div>

              <div className="space-y-3">
                {(expanded[mode.key] || String(text).length <= CLAMP
                  ? paragraphs
                  : [String(text).slice(0, CLAMP).replace(/[，。；,;]$/, "") + "…"]
                ).map((paragraph, index) => (
                    <p key={index} className="text-sm leading-relaxed text-[var(--color-text-secondary)]">
                      {paragraph}
                    </p>
                  ))}
                {String(text).length > CLAMP && (
                  <button
                    type="button"
                    onClick={() => setExpanded((e) => ({ ...e, [mode.key]: !e[mode.key] }))}
                    className="text-xs font-medium text-[var(--color-accent)] hover:underline"
                  >
                    {expanded[mode.key] ? "收起" : "展开全文"}
                  </button>
                )}
              </div>
            </section>
          );
        })}
      </div>
    </div>
  );
}
