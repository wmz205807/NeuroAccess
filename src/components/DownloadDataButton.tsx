"use client";

import { useEffect, useRef, useState } from "react";
import { DownloadCloud, BookOpen, GraduationCap, EyeOff, X } from "lucide-react";
import { useLang } from "@/lib/language-context";
import { setDownloadBtnHidden } from "@/lib/download-btn-state";

export default function DownloadDataButton({ fixed = false }: { fixed?: boolean }) {
  const { t } = useLang();
  const [open, setOpen] = useState(false);
  const btnRef = useRef<HTMLButtonElement | null>(null);

  // 2026-11-21：手机上悬浮按钮会压住页脚（德语等长文案页脚变两行更高）。
  // 这里监听页脚是否可见，可见时把按钮抬到页脚上方，按实际高度计算，任何语言都不会压。
  useEffect(() => {
    if (!fixed) return;
    const btn = btnRef.current;
    if (!btn) return;

    let io: IntersectionObserver | null = null;
    let footerEl: HTMLElement | null = null;

    const apply = (lift: number) => {
      btn.style.bottom = lift > 0 ? lift + "px" : "";
    };

    const attach = (el: HTMLElement) => {
      footerEl = el;
      io = new IntersectionObserver(
        (entries) => {
          const visible = entries.some((e) => e.isIntersecting);
          apply(visible ? el.getBoundingClientRect().height + 12 : 0);
        },
        { threshold: 0 }
      );
      io.observe(el);
      // 首次也要算一次（observer 首帧才回调）
      const r = el.getBoundingClientRect();
      if (r.top < window.innerHeight && r.bottom > 0) apply(r.height + 12);
    };

    // 页脚可能比本组件晚挂载，最多等 4 秒
    let tries = 0;
    const timer = setInterval(() => {
      const el = document.querySelector("footer") as HTMLElement | null;
      if (el) {
        clearInterval(timer);
        attach(el);
      } else if (++tries > 40) {
        clearInterval(timer);
      }
    }, 100);

    const onResize = () => {
      if (!footerEl) return;
      const r = footerEl.getBoundingClientRect();
      const visible = r.top < window.innerHeight && r.bottom > 0;
      apply(visible ? r.height + 12 : 0);
    };
    window.addEventListener("resize", onResize);

    return () => {
      clearInterval(timer);
      if (io) io.disconnect();
      window.removeEventListener("resize", onResize);
    };
  }, [fixed]);

  // 2026-10-18：按用户要求**恢复右下角悬浮形态（原来的位置）**。
  // 历史：10-15 曾把它从悬浮改到页脚（与免责声明同排）；用户明确要求改回原处。
  const btnClass = fixed
    ? "fixed bottom-5 right-4 sm:bottom-6 sm:right-6 z-50 inline-flex h-12 w-12 items-center justify-center gap-0 rounded-full sm:h-auto sm:w-auto sm:min-h-[44px] sm:gap-2 sm:rounded-xl bg-yellow-300 hover:bg-yellow-400 active:bg-yellow-500 text-yellow-800 font-semibold text-sm p-0 sm:px-5 sm:py-3 shadow-lg sm:shadow-md transition-colors"
    : "inline-flex items-center gap-2 rounded-xl bg-yellow-300 hover:bg-yellow-400 active:bg-yellow-500 text-yellow-800 font-semibold text-sm px-4 py-2.5 shadow-sm transition-colors";

  return (
    <>
      <button ref={btnRef} type="button" onClick={() => setOpen(true)} aria-label={t("downloadTestEEG")} title={t("downloadTestEEG")} className={btnClass}>
        <DownloadCloud className="h-5 w-5 sm:h-5 sm:w-5" aria-hidden="true" />
        <span className={fixed ? "hidden sm:inline" : ""}>{t("downloadTestEEG")}</span>
      </button>

      {open && (
        <div className="fixed inset-0 z-[120] flex items-center justify-center p-4">
          <div className="absolute inset-0 bg-black/50 backdrop-blur-sm" onClick={() => setOpen(false)} />
          {/* 显式 `text-left`：浮层会继承祖先的 text-align。
              2026-10-18 曾因按钮被移进 <footer className="text-center">，导致整个弹窗
              的文字被居中（满宽按钮不受影响 ⇒ 只有文字跑偏）。按钮现已恢复为右下角
              悬浮、不再位于页脚子树中，这里保留 text-left 作为防御。 */}
          <div className="relative z-10 w-full max-w-md text-left bg-[var(--color-surface)] rounded-2xl shadow-2xl border border-[var(--color-border)] overflow-hidden max-h-[90vh] flex flex-col">
            <div className="flex items-center justify-between px-5 h-14 border-b border-[var(--color-border)] shrink-0">
              <h2 className="text-sm font-semibold flex items-center gap-2">
                <DownloadCloud className="w-4 h-4" />
                {t("downloadData")}
              </h2>
              <button type="button" onClick={() => setOpen(false)} className="p-1.5 rounded-lg hover:bg-[var(--color-bg)] transition-colors">
                <X className="w-4 h-4 text-[var(--color-text-secondary)]" />
              </button>
            </div>
            <div className="p-5 space-y-3 overflow-y-auto">
              <p className="text-xs text-[var(--color-text-secondary)]">{t("downloadDataDesc")}</p>

              <div className="rounded-xl border border-[var(--color-border)] p-4">
                <div className="flex items-start gap-3">
                  <BookOpen className="w-5 h-5 text-blue-500 mt-0.5" />
                  <div className="flex-1 min-w-0">
                    <div className="text-sm font-semibold text-[var(--color-text)]">{t("packBeginner")}</div>
                    <div className="text-[11px] text-[var(--color-text-secondary)] mt-0.5">{t("packBeginnerDesc")}</div>
                  </div>
                </div>
                <a
                  href="/downloads/eeg-sample-data.zip?v=2"
                  download
                  className="mt-3 inline-flex w-full items-center justify-center gap-2 rounded-lg bg-blue-500 hover:bg-blue-600 text-white text-sm font-medium px-4 py-2.5 transition-colors"
                >
                  <DownloadCloud className="h-4 w-4" />
                  {t("downloadSample")}
                </a>
              </div>

              <div className="rounded-xl border border-[var(--color-border)] p-4">
                <div className="flex items-start gap-3">
                  <GraduationCap className="w-5 h-5 text-emerald-500 mt-0.5" />
                  <div className="flex-1 min-w-0">
                    <div className="text-sm font-semibold text-[var(--color-text)]">{t("packAdvanced")}</div>
                    <div className="text-[11px] text-[var(--color-text-secondary)] mt-0.5">{t("packAdvancedDesc")}</div>
                  </div>
                </div>
                <a
                  href="/downloads/eeg-real-data.zip?v=2"
                  download
                  className="mt-3 inline-flex w-full items-center justify-center gap-2 rounded-lg bg-emerald-500 hover:bg-emerald-600 text-white text-sm font-medium px-4 py-2.5 transition-colors"
                >
                  <DownloadCloud className="h-4 w-4" />
                  {t("downloadReal")}
                </a>
              </div>

              <button
                type="button"
                onClick={() => {
                  setDownloadBtnHidden(true);
                  setOpen(false);
                }}
                className="w-full flex items-center justify-center gap-2 rounded-lg border border-[var(--color-border)] text-[var(--color-text-secondary)] hover:text-[var(--color-text)] text-xs py-2.5 transition-colors"
              >
                <EyeOff className="h-4 w-4" />
                {t("hideDownloadBtn")}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
