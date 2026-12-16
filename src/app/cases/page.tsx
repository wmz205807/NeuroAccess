"use client";

import { useEffect, useState, useMemo } from "react";
import { motion, AnimatePresence } from "framer-motion";
import {
  Stethoscope,
  Brain,
  Activity,
  Eye,
  ChevronDown,
  ChevronUp,
  User,
  GraduationCap,
  Microscope,
  Search,
  Filter,
  Database,
} from "lucide-react";
import { useLang } from "@/lib/language-context";
import type { Lang } from "@/lib/translations";
import Link from "next/link";
import { useRouter } from "next/navigation";
import EegCanvasViewer from "@/components/eeg/EegCanvasViewer";
import { cases, SRC_L } from "@/lib/cases-data";
import type { CaseStudy, SrcL, SourceType, DataKind, LangString, LangStringArray } from "@/lib/cases-data";


/* 案例数据类型（多语言） */

const difficultyColor: Record<string, string> = {
  beginner: "bg-green-50 text-green-700 border-green-200 dark:bg-green-950/40 dark:text-green-400 dark:border-green-800",
  intermediate: "bg-yellow-50 text-yellow-700 border-yellow-200 dark:bg-yellow-950/40 dark:text-yellow-400 dark:border-yellow-800",
  advanced: "bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-400 dark:border-red-800",
};

export default function CasesPage() {
  const { lang, t } = useLang();
  const router = useRouter();

  useEffect(() => {
    // 空闲时只预取前 2 个，避免一次拉 8 个把服务端压满
    const id = window.setTimeout(() => {
      cases.slice(0, 2).forEach((c) => router.prefetch(`/cases/${c.id}`));
    }, 600);
    return () => window.clearTimeout(id);
  }, [router]);

  /** 「教育参考案例 + 数据来源」统一文案（自包含七语言） */
  const src = SRC_L[lang as SrcL] || SRC_L.en;
  // 来源类型 / 数据状态文案：缺省一律回退到最保守的「教育参考」，绝不猜测来源
  const sourceTypeText = (v?: SourceType) =>
    v === "literature" ? src.stLiterature
      : v === "simulated" ? src.stSimulated
        : v === "public" ? src.stPublic
          : v === "unknown" ? src.stUnknown
            : src.stReference;
  const dataStatusText = (k?: DataKind) =>
    k === "illustrative" ? src.dsIllustrative
      : k === "real" ? src.dsReal
        : k === "public" ? src.dsPublic
          : k === "unknown" ? src.dsUnknown
            : src.dsSimulated;
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [selectedCategory, setSelectedCategory] = useState<string>("all");
  const [selectedDifficulty, setSelectedDifficulty] = useState<string>("all");
  const [search, setSearch] = useState("");
  const [selectedTag, setSelectedTag] = useState<string | null>(null);

  const categories = ["all", ...Array.from(new Set(cases.map((c) => c.categoryKey)))];
  const difficulties = ["all", "beginner", "intermediate", "advanced"];

  const filtered = useMemo(() => {
    let result = cases.filter((c) => {
      if (selectedCategory !== "all" && c.categoryKey !== selectedCategory) return false;
      if (selectedDifficulty !== "all" && c.difficultyKey !== selectedDifficulty) return false;
      if (selectedTag && !c.tags.includes(selectedTag)) return false;
      const q = search.toLowerCase();
      if (q) {
        // 2026-11-10：跨语言检索 —— 中文界面搜英文、英文界面搜中文都要能命中；
        // 同时覆盖详情/三档解释/来源说明，不再只看标题与描述。
        const parts: string[] = [];
        for (const l of ["zh", "en"] as const) {
          const t1 = c.title[l]; const d1 = c.description[l]; const dt1 = c.details[l];
          const b1 = c.beginner_explanation[l]; const s1 = c.student_explanation[l]; const r1 = c.research_explanation[l];
          if (t1) parts.push(t1); if (d1) parts.push(d1); if (dt1) parts.push(dt1);
          if (b1) parts.push(b1); if (s1) parts.push(s1); if (r1) parts.push(r1);
          if (c.source?.[l]) parts.push(c.source[l]);
        }
        parts.push(...(c.tags || []));
        const haystack = parts.join(" ").toLowerCase();
        if (!haystack.includes(q)) return false;
      }
      return true;
    });

    return result;
  }, [cases, selectedCategory, selectedDifficulty, search, selectedTag, lang]);

  const toggle = (id: string) => {
    setExpandedId(expandedId === id ? null : id);
  };

  return (
    <motion.div
      className="min-h-screen bg-[var(--color-bg)] text-[var(--color-text)]"
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.32, ease: [0.22, 0.8, 0.22, 1] }}
    >
      <section className="max-w-6xl mx-auto px-3 sm:px-5 py-4 sm:py-8 pb-[env(safe-area-inset-bottom,16px)]">
        {/* 标题 */}
        <div className="mb-6">
          <h1 className="text-2xl font-bold tracking-tight">{t("casesTitle")}</h1>
          <p className="text-sm text-[var(--color-text)]/70 mt-1">{t("casesSubtitle")}</p>
        </div>

        {/* 搜索 + 筛选 */}
        <div className="space-y-4 mb-6">
          {/* 搜索框 */}
          <div className="relative">
            <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-[var(--color-text-secondary)]" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder={t("casesSearchPlaceholder")}
              className="w-full rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] py-2.5 pl-10 pr-4 text-sm text-[var(--color-text)] placeholder:text-[var(--color-text-secondary)]/50 focus:border-[var(--color-primary)]/30 focus:outline-none focus:ring-2 focus:ring-[var(--color-primary)]/10"
            />
          </div>

          {/* 筛选栏 */}
          <div className="flex flex-wrap items-center gap-3">
            {/* 分类 */}
            <div className="flex items-center gap-1.5">
              <Stethoscope className="w-3.5 h-3.5 text-[var(--color-text-secondary)]" />
              {categories.map((cat) => (
                <button
                  key={cat}
                  onClick={() => setSelectedCategory(cat)}
                  className={`inline-flex min-h-[34px] items-center text-xs px-3 py-1 rounded-lg border transition-all ${
                    selectedCategory === cat
                      ? "bg-blue-600 text-white dark:bg-blue-500 border-blue-600 dark:bg-blue-600 dark:text-white"
                      : "bg-[var(--color-surface)] text-[var(--color-text-secondary)] border-[var(--color-border)] hover:bg-[var(--color-border)]"
                  }`}
                >
                  {cat === "all" ? t("all") : t(`cat${cat}`)}
                </button>
              ))}
            </div>

            {/* 难度 */}
            <div className="flex items-center gap-1.5 ml-2">
              <Filter className="w-3.5 h-3.5 text-[var(--color-text-secondary)]" />
              {difficulties.map((d) => (
                <button
                  key={d}
                  onClick={() => setSelectedDifficulty(d)}
                  className={`inline-flex min-h-[34px] items-center text-xs px-3 py-1 rounded-lg border transition-all ${
                    selectedDifficulty === d
                      ? "bg-blue-600 text-white dark:bg-blue-500 border-blue-600 dark:bg-blue-600 dark:text-white"
                      : "bg-[var(--color-surface)] text-[var(--color-text-secondary)] border-[var(--color-border)] hover:bg-[var(--color-border)]"
                  }`}
                >
                  {d === "all" ? t("all") : t(`diff${d}`)}
                </button>
              ))}
            </div>
          </div>

          {/* 标签筛选（仅在有选中标签时显示清除按钮） */}
          {selectedTag && (
            <div className="flex items-center gap-2">
              <span className="text-xs text-[var(--color-text-secondary)]">{t("tags")}</span>
              <span className="inline-flex items-center gap-1 rounded-full bg-blue-50 dark:bg-blue-950/30 px-2.5 py-0.5 text-xs text-blue-700 dark:text-blue-400">
                {t("tag" + selectedTag.charAt(0).toUpperCase() + selectedTag.slice(1)) || selectedTag}
                <button onClick={() => setSelectedTag(null)} className="ml-1 hover:text-blue-900 dark:hover:text-blue-200">×</button>
              </span>
            </div>
          )}
        </div>

        {/* 案例列表 */}
        <div className="space-y-4">
          {filtered.length === 0 && (
            <div className="py-16 text-center text-sm text-[var(--color-text-secondary)]">{t("casesEmptyState")}</div>
          )}
          {filtered.map((c, i) => {
            const isExpanded = expandedId === c.id;
            const title = c.title[lang] || c.title.en || c.title.zh || "";
            const description = c.description[lang] || c.description.en || c.description.zh || "";
            const details = c.details[lang] || c.details.en || c.details.zh || "";

            const beginnerExp = c.beginner_explanation[lang] || c.beginner_explanation.en || c.beginner_explanation.zh || "";
            const studentExp = c.student_explanation[lang] || c.student_explanation.en || c.student_explanation.zh || "";
            const researchExp = c.research_explanation[lang] || c.research_explanation.en || c.research_explanation.zh || "";
            const limitations = c.limitations[lang] || c.limitations.en || c.limitations.zh || [];
            const cannotTell = c.what_this_data_cannot_tell[lang] || c.what_this_data_cannot_tell.en || c.what_this_data_cannot_tell.zh || [];
            const sourceNote = c.source ? (c.source[lang] || c.source.en || c.source.zh || "") : "";

            return (
              <motion.div
                key={c.id}
                initial={{ opacity: 0, y: 15 }}
                animate={{ opacity: 1, y: 0 }}
                transition={{ delay: i * 0.015 }}
                className="bg-[var(--color-surface)] rounded-2xl border border-[var(--color-border)] overflow-hidden hover:shadow-lg hover:shadow-gray-900/5 transition-all duration-300"
              >
                {/* 卡片头部（点击展开）—— 2026-10-15：补上按钮语义与键盘支持。
                    此前是个裸 div：没有 hover 反馈、键盘按不动、读屏也不知道能展开，
                    也拿不到全站的「按下回弹」。加 role="button" 后自动获得该反馈。 */}
                <div
                  role="button"
                  tabIndex={0}
                  aria-expanded={isExpanded}
                  className="cursor-pointer select-none p-5 transition-colors hover:bg-[var(--color-bg)]"
                  onMouseEnter={() => router.prefetch(`/cases/${c.id}`)}
                  onTouchStart={() => router.prefetch(`/cases/${c.id}`)}
                  onPointerDown={() => router.prefetch(`/cases/${c.id}`)}
                  onClick={() => router.push(`/cases/${c.id}`)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      router.push(`/cases/${c.id}`);
                    }
                  }}
                >
                  <div className="flex items-start justify-between gap-4">
                    <div className="flex-1 min-w-0">
                      {/* 标签行 */}
                      <div className="flex items-center gap-2 mb-2">
                        <span
                          className={`text-xs px-2 py-0.5 rounded-full border ${difficultyColor[c.difficultyKey]}`}
                        >
                          {t(`diff${c.difficultyKey}`)}
                        </span>
                        <span className="text-xs text-[var(--color-text-secondary)]">{t(`cat${c.categoryKey}`)}</span>
                        <span className="text-xs text-[var(--color-text-secondary)] flex items-center gap-1">
                          <Eye className="w-3 h-3" />
                          {t("readTime").replace("{min}", c.readTime.replace(/[^0-9]/g, ""))}
                        </span>
                      </div>
                      {/* 标题 */}
                      <h3 className="text-sm font-bold text-[var(--color-text)] leading-snug">
                        <Link href={`/cases/${c.id}`} className="hover:underline">{title}</Link>
                      </h3>
                      {/* 简介 */}
                      <p className="text-xs text-[var(--color-text-secondary)] mt-1.5 line-clamp-2">{description}</p>
                      {/* 真实数据来源标识（列表态即显示：读者与搜索引擎都能看到来源真实可查） */}
                      {c.dataset && (
                        <p className="mt-2 flex items-center gap-1.5 text-[11px] text-[var(--color-text-secondary)]">
                          <Database className="h-3 w-3 flex-shrink-0" />
                          <span className="truncate">
                            {c.dataset[lang] || c.dataset.en || c.dataset.zh}
                            {c.recordRef ? ` · ${c.recordRef}` : ""}
                          </span>
                        </p>
                      )}
                    </div>
                    {/* 展开/折叠箭头 */}
                    <div className="pt-1">
                      {isExpanded ? (
                        <ChevronUp className="w-4 h-4 text-[var(--color-text-secondary)]" />
                      ) : (
                        <ChevronDown className="w-4 h-4 text-[var(--color-text-secondary)]" />
                      )}
                    </div>
                  </div>
                </div>

                {/* 展开内容 */}
                <AnimatePresence>
                  {isExpanded && (
                    <motion.div
                      initial={{ height: 0, opacity: 0 }}
                      animate={{ height: "auto", opacity: 1 }}
                      exit={{ height: 0, opacity: 0 }}
                      transition={{ duration: 0.32, ease: [0.22, 0.8, 0.22, 1] }}
                      className="overflow-hidden"
                    >
                      <div className="px-5 pb-5 space-y-6 border-t border-[var(--color-border)]">

                        {/* 详细描述 */}
                        <div className="pt-4">
                          <h4 className="text-xs font-bold text-[var(--color-text-secondary)] mb-2">{t("caseDetails")}</h4>
                          <p className="text-sm text-[var(--color-text-secondary)] leading-relaxed whitespace-pre-line">{details}</p>
                        </div>

                        {/* 信号质量 */}
                        <div>
                          <h4 className="text-xs font-bold text-[var(--color-text-secondary)] mb-2">{t("signalQualityScore")}</h4>
                          <div className="flex items-center gap-3">
                            <div className={`text-lg font-bold ${
                              c.signal_quality >= 80 ? "text-green-600" : c.signal_quality >= 60 ? "text-yellow-600" : "text-red-600"
                            }`}>{c.signal_quality}/100</div>
                            <div className="flex-1 h-2 bg-[var(--color-border)] rounded-full overflow-hidden">
                              <div
                                className={`h-full rounded-full ${
                                  c.signal_quality >= 80 ? "bg-green-500" : c.signal_quality >= 60 ? "bg-yellow-500" : "bg-red-500"
                                }`}
                                style={{ width: `${c.signal_quality}%` }}
                              />
                            </div>
                          </div>
                        </div>


                        {/* 三层 AI 解释 */}
                        <div>
                          <h4 className="text-xs font-bold text-[var(--color-text-secondary)] mb-3">{t("aiExplanation")}（{t("beginnerMode")} / {t("studentMode")} / {t("researchMode")}）</h4>
                          <div className="space-y-4">
                            {/* Beginner */}
                            <div className="bg-green-50/50 border border-green-200 rounded-xl p-4 dark:bg-green-950/30 dark:border-green-800">
                              <div className="flex items-center gap-2 mb-2">
                                <User className="w-4 h-4 text-green-600 dark:text-green-400" />
                                <span className="text-xs font-bold text-green-700 dark:text-green-400">{t("beginnerMode")}</span>
                              </div>
                              <p className="text-sm text-[var(--color-text-secondary)] leading-relaxed">{beginnerExp}</p>
                            </div>
                            {/* Student */}
                            <div className="bg-blue-50/50 border border-blue-200 rounded-xl p-4 dark:bg-blue-950/30 dark:border-blue-800">
                              <div className="flex items-center gap-2 mb-2">
                                <GraduationCap className="w-4 h-4 text-blue-600" />
                                <span className="text-xs font-bold text-blue-700 dark:text-blue-400">{t("studentMode")}</span>
                              </div>
                              <p className="text-sm text-[var(--color-text-secondary)] leading-relaxed">{studentExp}</p>
                            </div>
                            {/* Research */}
                            <div className="bg-purple-50/50 border border-purple-200 rounded-xl p-4 dark:bg-purple-950/30 dark:border-purple-800">
                              <div className="flex items-center gap-2 mb-2">
                                <Microscope className="w-4 h-4 text-purple-600" />
                                <span className="text-xs font-bold text-purple-700 dark:text-purple-400">{t("researchMode")}</span>
                              </div>
                              <p className="text-sm text-[var(--color-text-secondary)] leading-relaxed">{researchExp}</p>
                            </div>
                          </div>
                        </div>

                        {/* 局限与不可推断项（教育透明度：让读者知道这些数据不说明什么） */}
                        {(limitations.length > 0 || cannotTell.length > 0) && (
                          <div className="grid gap-4 sm:grid-cols-2">
                            {limitations.length > 0 && (
                              <div>
                                <h4 className="text-xs font-bold text-[var(--color-text-secondary)] mb-2">
                                  {src.limitationsTitle}
                                </h4>
                                <ul className="space-y-1.5">
                                  {limitations.map((x, k) => (
                                    <li
                                      key={k}
                                      className="flex gap-2 text-xs leading-relaxed text-[var(--color-text-secondary)]"
                                    >
                                      <span className="mt-1.5 h-1 w-1 flex-shrink-0 rounded-full bg-[var(--color-text-secondary)]" />
                                      <span>{x}</span>
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            )}
                            {cannotTell.length > 0 && (
                              <div>
                                <h4 className="text-xs font-bold text-[var(--color-text-secondary)] mb-2">
                                  {src.cannotTellTitle}
                                </h4>
                                <ul className="space-y-1.5">
                                  {cannotTell.map((x, k) => (
                                    <li
                                      key={k}
                                      className="flex gap-2 text-xs leading-relaxed text-[var(--color-text-secondary)]"
                                    >
                                      <span className="mt-1.5 h-1 w-1 flex-shrink-0 rounded-full bg-[var(--color-text-secondary)]" />
                                      <span>{x}</span>
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            )}
                          </div>
                        )}

                        {/* 2026-10-18：原始波形 —— 让用户能对着波形核对上面的频段结论，
                            而不是只看到"分析"。数据来自 /api/cases/waveform（读 EDF 抽点，零 AI 调用）。 */}
                        <EegCanvasViewer caseId={c.id} height={320} />

                        {/* 标签 */}
                        <div className="flex flex-wrap gap-1.5">
                          {c.tags.map((tag) => (
                            <button
                              key={tag}
                              onClick={(e) => { e.stopPropagation(); setSelectedTag(tag === selectedTag ? null : tag); }}
                              className={`text-xs px-2 py-0.5 rounded-md transition-all ${
                                selectedTag === tag
                                  ? "bg-blue-100 text-blue-700 dark:bg-blue-950/50 dark:text-blue-400"
                                  : "bg-[var(--color-border)] text-[var(--color-text-secondary)] hover:bg-[var(--color-text)]/10"
                              }`}
                            >
                              {t("tag" + tag.charAt(0).toUpperCase() + tag.slice(1)) || tag}
                            </button>
                          ))}
                        </div>

                        {/* Source Information（统一来源区域，置于案例详情底部） */}
                        <div>
                          <h4 className="text-xs font-bold text-[var(--color-text-secondary)] mb-2">{src.heading}</h4>
                          {sourceNote && (
                            <p className="mb-2 text-xs leading-relaxed text-[var(--color-text-secondary)]">{sourceNote}</p>
                          )}
                          <dl className="divide-y divide-[var(--color-border)] rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)]">
                            {[
                              { label: src.labelSourceType, value: sourceTypeText(c.sourceType), emphasis: true },
                              // 数据集来源：c1–c4 绑定 CHB-MIT Scalp EEG Database（PhysioNet，ODC-By 1.0），
                              //   c5–c8 绑定 OpenNeuro ds004504（CC0 1.0）。全部为公开、可下载、可核实的数据集。
                              //   注意：新增案例必须提供真实可核实的 dataset 字段并在此声明许可与出处，
                              //   严禁编造数据集名称；缺失时按下方逻辑回退为“暂缺”。
                              {
                                label: src.labelDataset,
                                value: c.dataset
                                  ? c.dataset[lang] || c.dataset.en || c.dataset.zh || src.unavailable
                                  : src.unavailable,
                              },
                              // 文献引用：各案例均给出可核实的原始论文 / DOI（Guttag 2010 doi:10.13026/C2K01R；
                              //   Miltiadous et al. 2023 doi:10.3390/data8060095）。新增案例必须附真实文献，
                              //   严禁编造引用；缺失时回退为“待核实”。
                              {
                                label: src.labelCitation,
                                value: c.citation
                                  ? c.citation[lang] || c.citation.en || c.citation.zh || src.pending
                                  : src.pending,
                              },
                              // 许可：CHB-MIT 为 ODC-By 1.0（要求署名），ds004504 为 CC0。
                              // ODC-By 的核心义务就是署名，因此许可必须显式展示。
                              {
                                label: src.labelLicense,
                                value: c.license || src.unavailable,
                              },
                              {
                                label: src.labelRecordingType,
                                value: c.recordingType
                                  ? c.recordingType[lang] || c.recordingType.en || c.recordingType.zh || src.rtIllustrative
                                  : src.rtIllustrative,
                              },
                              { label: src.labelDataStatus, value: dataStatusText(c.dataKind) },
                            ].map((row) => (
                              <div
                                key={row.label}
                                className="flex flex-col gap-1 px-3 py-2 sm:flex-row sm:items-baseline sm:gap-3"
                              >
                                <dt className="w-28 flex-shrink-0 text-xs font-medium text-[var(--color-text-secondary)]">
                                  {row.label}
                                </dt>
                                <dd
                                  className={`text-xs leading-relaxed ${
                                    row.emphasis
                                      ? "font-semibold text-[var(--color-text)]"
                                      : "text-[var(--color-text-secondary)]"
                                  }`}
                                >
                                  {row.value}
                                </dd>
                              </div>
                            ))}
                          </dl>
                        </div>

                        </div>
                      </motion.div>
                    )}
                </AnimatePresence>
              </motion.div>
            );
          })}
        </div>

        {/* 空状态 */}
        {filtered.length === 0 && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            className="bg-[var(--color-surface)] rounded-2xl border border-[var(--color-border)] p-16 text-center"
          >
            <Stethoscope className="w-12 h-12 text-[var(--color-border)] mx-auto mb-4" />
            <p className="text-[var(--color-text-secondary)]">{t("noFilesSelected")}</p>
          </motion.div>
        )}
      </section>
    </motion.div>
  );
}
