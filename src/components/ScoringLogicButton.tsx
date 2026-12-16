"use client";

import { useState } from "react";
import { Info, X } from "lucide-react";
import { useLang } from "@/lib/language-context";

/**
 * 2026-11-21：报告页「分析逻辑」入口。
 * 之前 scoring* 一整套文案写在 translations 里，但没有任何组件引用，
 * 页面上没有入口 → 用户找不到评分依据。这里把已有文案接出来，不新增文案、不改算法。
 */
export default function ScoringLogicButton() {
  const { t } = useLang();
  // t() 在缺键时会返回键名本身，这里做一次兜底，避免按钮显示成 scoringViewLogic
  const tt = (k: string, f: string) => { const v = t(k); return !v || v === k ? f : v; };
  const [open, setOpen] = useState(false);

  const ranges = [
    ["scoringRangeExcellent", "80–100"],
    ["scoringRangeGood", "60–79"],
    ["scoringRangeFair", "40–59"],
    ["scoringRangePoor", "20–39"],
    ["scoringRangeBad", "0–19"],
  ] as const;

  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={tt("scoringViewLogic", "分析逻辑")}
        title={tt("scoringViewLogic", "分析逻辑")}
        className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-[var(--color-border)] px-2.5 text-xs font-medium text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-primary)]/30 hover:text-[var(--color-primary)]"
      >
        <Info className="h-4 w-4" aria-hidden="true" />
        <span className="hidden sm:inline">{tt("scoringViewLogic", "分析逻辑")}</span>
      </button>

      {open && (
        <div
          className="fixed inset-0 z-[130] flex items-end justify-center bg-black/50 p-0 sm:items-center sm:p-6"
          role="dialog"
          aria-modal="true"
          aria-label={t("scoringTitle") || "评分逻辑"}
          onClick={() => setOpen(false)}
        >
          <div
            className="max-h-[85vh] w-full max-w-lg overflow-y-auto rounded-t-2xl border border-[var(--color-border)] bg-[var(--color-surface)] p-5 sm:rounded-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="mb-3 flex items-start justify-between gap-3">
              <h3 className="text-base font-bold text-[var(--color-text)]">
                {tt("scoringTitle", "信号质量评分逻辑")}
              </h3>
              <button
                type="button"
                onClick={() => setOpen(false)}
                aria-label={tt("close", "关闭")}
                className="rounded-lg p-1 text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg)]"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>

            <p className="mb-3 text-sm leading-relaxed text-[var(--color-text-secondary)]">
              {t("scoringFormulaDesc")}
            </p>

            <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
              {tt("scoringRangeTitle", "评分参考区间")}
            </h4>
            <ul className="mb-4 space-y-1 text-sm text-[var(--color-text-secondary)]">
              {ranges.map(([k, fallback]) => (
                <li key={k} className="flex gap-2">
                  <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-[var(--color-primary)]" />
                  <span>{tt(k, fallback)}</span>
                </li>
              ))}
            </ul>

            <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
              {tt("scoringNoiseTitle", "噪声判定")}
            </h4>
            <p className="mb-3 text-sm leading-relaxed text-[var(--color-text-secondary)]">
              {t("scoringNoiseDesc")}
            </p>

            <h4 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-[var(--color-text-secondary)]">
              {tt("scoringArtifactTitle", "伪影类型")}
            </h4>
            <p className="text-sm leading-relaxed text-[var(--color-text-secondary)]">
              {t("scoringArtifactDesc")}
            </p>
          </div>
        </div>
      )}
    </>
  );
}
