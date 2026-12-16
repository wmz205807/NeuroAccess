"use client";

/**
 * 案例页的「原始波形」区块。
 *
 * 2026-10-18：用户指出「案例库用户只看得到分析，看不到原本的数据；看不到原始数据，
 * 分析就没有意义，要告诉用户为什么这么分析」。
 *
 * 2026-12-09：用户反馈「波形图还是假」。数据是真的（CHB-MIT 原始 EDF），假在渲染：
 * 23 条通道被塞进 60vh（约 600px）里压扁，每条约 25px，相邻通道波形互相叠在一起，
 * 看起来就像一团合成噪声。现在改为**每屏 10 条通道 + 通道分组翻页**，并去掉
 * maxHeight 让图按 1:1 显示，波形不再被纵向压缩。
 */

import { useEffect, useMemo, useState } from "react";
import { buildWaveformSvg, svgToDataUrl } from "@/lib/waveform-svg";
import { useLang } from "@/lib/language-context";
import { Loader2, Waves, ChevronLeft, ChevronRight } from "lucide-react";

const CH_PER_PAGE = 10;

const TXT: Record<string, any> = {
  zh: {
    title: "原始波形",
    sub: "案例附带的真实记录片段，未经任何加工（只去掉了直流偏置）",
    why: "上面那些频段数字就是这张图算出来的：先把这段记录做 FFT，再按 δ / θ / α / β 四个频段求相对功率。所以你可以对着波形核对 —— 比如发作段是不是肉眼就能看出「又慢又大」、快波明显变少。",
    loading: "正在读取原始记录…",
    failed: "波形加载失败",
    prev: "上一段",
    next: "下一段",
    pageTpl: (a: number, b: number) => `第 ${a} / ${b} 段（每段 10 秒）`,
    prevCh: "上一组",
    nextCh: "下一组",
    chTpl: (a: number, b: number, c: number) => `通道 ${a}–${b} / ${c}`,
  },
  en: {
    title: "Raw waveform",
    sub: "The real recorded segment attached to this case, unprocessed (DC offset removed)",
    why: "The band-power figures above come from this very plot: the segment is FFT'd, then relative power is computed for δ / θ / α / β. So you can check the conclusion yourself — e.g. whether the seizure segment really looks 'slow and large' with fast activity clearly reduced.",
    loading: "Loading the raw recording…",
    failed: "Failed to load waveform",
    prev: "Previous",
    next: "Next",
    pageTpl: (a: number, b: number) => `Segment ${a} / ${b} (10 s each)`,
    prevCh: "Prev channels",
    nextCh: "Next channels",
    chTpl: (a: number, b: number, c: number) => `Channels ${a}–${b} / ${c}`,
  },
};

type WaveData = { channels: Record<string, number[]>; times: number[]; dur: number };

export default function CaseWaveform({ caseId }: { caseId: string }) {
  const { lang } = useLang();
  const t = TXT[lang] || TXT.en;
  const [data, setData] = useState<WaveData | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [page, setPage] = useState(0);
  const [totalPages, setTotalPages] = useState(1);
  const [chPage, setChPage] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setFailed(false);
    setData(null);
    setChPage(0);
    (async () => {
      try {
        const resp = await fetch(`/api/cases/waveform?case_id=${encodeURIComponent(caseId)}&page=${page}`);
        if (cancelled) return;
        const j = await resp.json();
        if (cancelled) return;
        if (!j?.success || !j.channels || !Array.isArray(j.times) || j.times.length < 2) {
          setFailed(true);
          setLoading(false);
          return;
        }
        const durWin = Math.abs(j.times[j.times.length - 1] - j.times[0]) || 0;
        setData({ channels: j.channels, times: j.times, dur: durWin });
        setTotalPages(j.totalPages || 1);
        setLoading(false);
      } catch {
        if (!cancelled) {
          setFailed(true);
          setLoading(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [caseId, page]);

  const chNames = useMemo(() => (data ? Object.keys(data.channels) : []), [data]);
  const chTotalPages = Math.max(1, Math.ceil(chNames.length / CH_PER_PAGE));
  const chFrom = chPage * CH_PER_PAGE;

  const src = useMemo(() => {
    if (!data || chNames.length === 0) return null;
    const names = chNames.slice(chFrom, chFrom + CH_PER_PAGE);
    if (names.length === 0) return null;
    const chs: Record<string, number[]> = {};
    for (const n of names) chs[n] = data.channels[n];
    // 2026-12-09：与「分析报告」的波形保持同一套深色观感（用户贴报告页对比），
    // 但保留逐通道定标 —— 案例是双极导联，全局定标会把安静通道压成直线。
    const svg = buildWaveformSvg(
      { waveform_preview: { channels: chs, times: data.times, duration_seconds: data.dur } },
      0,
      false,
      true,
    );
    return svg ? svgToDataUrl(svg) : null;
  }, [data, chNames, chFrom]);

  return (
    <div className="rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] p-3">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <div className="text-xs font-semibold text-[var(--color-text)]">{t.title}</div>
        <div className="text-[11px] text-[var(--color-text-secondary)]">{t.sub}</div>
      </div>

      <div className="mt-2 rounded-lg bg-[var(--color-surface)] overflow-hidden">
        {loading ? (
          <div className="flex h-40 items-center justify-center text-xs text-[var(--color-text-secondary)]">
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />{t.loading}
          </div>
        ) : failed || !src ? (
          <div className="flex h-32 items-center justify-center text-xs text-[var(--color-text-secondary)]">
            <Waves className="mr-2 h-4 w-4 opacity-50" />{t.failed}
          </div>
        ) : (
          <img
            src={src}
            alt={t.title || "EEG Waveform"}
            draggable={false}
            className="block h-auto w-full select-none"
          />
        )}
      </div>

      {(totalPages > 1 || chTotalPages > 1) && (
        <div className="mt-2 flex flex-wrap items-center justify-center gap-x-5 gap-y-2">
          {totalPages > 1 && (
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setPage((p) => Math.max(0, p - 1))}
                disabled={page <= 0}
                className="flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-hover-bg)] disabled:cursor-not-allowed disabled:opacity-40"
              >
                <ChevronLeft size={13} />{t.prev}
              </button>
              <span className="font-mono text-[11px] text-[var(--color-text-secondary)]">
                {t.pageTpl(page + 1, totalPages)}
              </span>
              <button
                type="button"
                onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
                disabled={page >= totalPages - 1}
                className="flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-hover-bg)] disabled:cursor-not-allowed disabled:opacity-40"
              >
                {t.next}<ChevronRight size={13} />
              </button>
            </div>
          )}

          {chTotalPages > 1 && (
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setChPage((p) => Math.max(0, p - 1))}
                disabled={chPage <= 0}
                className="flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-hover-bg)] disabled:cursor-not-allowed disabled:opacity-40"
              >
                <ChevronLeft size={13} />{t.prevCh}
              </button>
              <span className="font-mono text-[11px] text-[var(--color-text-secondary)]">
                {t.chTpl(chFrom + 1, Math.min(chFrom + CH_PER_PAGE, chNames.length), chNames.length)}
              </span>
              <button
                type="button"
                onClick={() => setChPage((p) => Math.min(chTotalPages - 1, p + 1))}
                disabled={chPage >= chTotalPages - 1}
                className="flex items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-hover-bg)] disabled:cursor-not-allowed disabled:opacity-40"
              >
                {t.nextCh}<ChevronRight size={13} />
              </button>
            </div>
          )}
        </div>
      )}

      <p className="mt-2 text-[11px] leading-5 text-[var(--color-text-secondary)]">{t.why}</p>
    </div>
  );
}
