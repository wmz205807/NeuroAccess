import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { cookies } from "next/headers";
import { cases, SRC_L } from "@/lib/cases-data";
import CaseWaveform from "@/components/CaseWaveform";
import type { SrcL } from "@/lib/cases-data";
import { translations } from "@/lib/translations";
import type { Lang } from "@/lib/translations";
import LangRefreshOnChange from "@/components/LangRefreshOnChange";


const LBL: Record<string, Record<string, string>> = {
  zh: { dataset: "数据集", license: "许可", reading: "阅读时长", back: "返回案例库", upload: "上传自己的 EEG", cases: "案例库" },
  en: { dataset: "Dataset", license: "License", reading: "Reading time", back: "Back to cases", upload: "Upload your EEG", cases: "Cases" },
  es: { dataset: "Conjunto de datos", license: "Licencia", reading: "Tiempo de lectura", back: "Volver a casos", upload: "Subir tu EEG", cases: "Casos" },
  de: { dataset: "Datensatz", license: "Lizenz", reading: "Lesezeit", back: "Zurück zu Fällen", upload: "EEG hochladen", cases: "Fälle" },
  ja: { dataset: "データセット", license: "ライセンス", reading: "読了時間", back: "ケース一覧へ", upload: "EEG をアップロード", cases: "ケース" },
  ko: { dataset: "데이터셋", license: "라이선스", reading: "읽기 시간", back: "사례 목록", upload: "EEG 업로드", cases: "사례" },
  fr: { dataset: "Jeu de données", license: "Licence", reading: "Temps de lecture", back: "Retour aux cas", upload: "Téléverser un EEG", cases: "Cas" },
};

const TAG_LABEL: Record<string, Record<string, string>> = {
  seizure: { zh: "癫痫发作", en: "Seizure", es: "Crisis", de: "Anfall", ja: "発作", ko: "발작", fr: "Crise" },
  epilepsy: { zh: "癫痫", en: "Epilepsy", es: "Epilepsia", de: "Epilepsie", ja: "てんかん", ko: "간질", fr: "Épilepsie" },
  ictal: { zh: "发作期", en: "Ictal", es: "Ictal", de: "Iktal", ja: "発作期", ko: "발작기", fr: "Ictal" },
  "chb-mit": { zh: "CHB-MIT 数据集", en: "CHB-MIT dataset", es: "CHB-MIT", de: "CHB-MIT", ja: "CHB-MIT", ko: "CHB-MIT", fr: "CHB-MIT" },
  "real-data": { zh: "真实数据", en: "Real data", es: "Datos reales", de: "Echte Daten", ja: "実データ", ko: "실제 데이터", fr: "Données réelles" },
};

export const dynamic = "force-dynamic";

export function generateStaticParams() {
  return cases.map((c) => ({ id: c.id }));
}

function pick(v: any, lang: string): string {
  if (!v) return "";
  if (typeof v === "string") return v;
  return v[lang as keyof typeof v] || v.en || v.zh || "";
}

function pickArray(v: any, lang: string): string[] {
  if (!v) return [];
  const arr = v[lang as keyof typeof v] || v.en || v.zh;
  return Array.isArray(arr) ? arr : [];
}

async function currentLang(): Promise<Lang> {
  try {
    const v = (await cookies()).get("lang")?.value as Lang | undefined;
    if (v && translations[v]) return v;
  } catch {}
  return "zh";
}

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const { id } = await params;
  const lang = await currentLang();
  const c = cases.find((x) => x.id === id);
  if (!c) return { title: "Not found" };
  const title = `${pick(c.title, lang)} · ${c.id.toUpperCase()}`;
  const desc = pick(c.description, lang).slice(0, 150);
  return {
    title,
    description: desc,
    alternates: { canonical: `/cases/${c.id}` },
    openGraph: { title, description: desc, type: "article" },
  };
}

export default async function CaseDetailPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const lang = await currentLang();
  const T = translations[lang] || translations.zh;
  const src = SRC_L[(lang as SrcL)] || SRC_L.en;

  const c = cases.find((x) => x.id === id);
  if (!c) notFound();

  const rec: any = (c as any).recordingType || {};
  const channels = rec.channels ?? rec.channel_count ?? null;
  const rate = rec.sampling_rate ?? rec.samplingRate ?? null;
  const seconds = rec.duration ?? rec.duration_seconds ?? null;

  const details = pick((c as any).details, lang);
  const beginner = pick((c as any).beginner_explanation, lang);
  const student = pick((c as any).student_explanation, lang);
  const research = pick((c as any).research_explanation, lang);
  const limitations = pickArray((c as any).limitations, lang);
  const cannotTell = pickArray((c as any).what_this_data_cannot_tell, lang);
  const tags: string[] = Array.isArray((c as any).tags) ? (c as any).tags : [];

  return (
    <main className="mx-auto w-full max-w-5xl px-4 py-6 sm:px-6">
      <LangRefreshOnChange serverLang={lang} />

      <div className="na-enter rounded-2xl border border-[var(--color-border)] bg-[var(--color-bg)] p-5 sm:p-6">
        <div className="mb-3 flex items-center justify-between">
          <Link
            href="/cases"
            className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--color-border)] px-3 py-1.5 text-xs text-[var(--color-text-secondary)] hover:text-[var(--color-text)]"
          >
            <span aria-hidden="true">←</span> {(LBL[lang]||LBL.en).back}
          </Link>
          <span className="text-xs text-[var(--color-text-tertiary)]">{c.id.toUpperCase()}</span>
        </div>

        <h1 className="text-xl font-semibold tracking-tight text-[var(--color-text)]">
          {pick(c.title, lang)}
        </h1>

        <div className="mt-3 flex flex-wrap gap-2 text-xs text-[var(--color-text-secondary)]">
          {channels ? <span className="rounded-full border border-[var(--color-border)] px-2.5 py-1">{channels} {T.channelCount || "ch"}</span> : null}
          {rate ? <span className="rounded-full border border-[var(--color-border)] px-2.5 py-1">{rate} Hz</span> : null}
          {seconds ? <span className="rounded-full border border-[var(--color-border)] px-2.5 py-1">{seconds}s</span> : null}
        </div>

        <p className="mt-2 text-xs text-[var(--color-text-tertiary)]">
          {pick(c.dataset, lang)}{(c as any).recordRef ? ` · ${(c as any).recordRef}` : ""}
        </p>

        <section className="mt-8">
          <h2 className="mb-2 text-xs font-bold text-[var(--color-text-secondary)]">{T.caseDetails || "Details"}</h2>
          <p className="whitespace-pre-line text-sm leading-7 text-[var(--color-text-secondary)]">{details}</p>
        </section>

        <section className="mt-8">
          <h2 className="mb-2 text-xs font-bold text-[var(--color-text-secondary)]">{T.signalQualityScore || "Signal quality"}</h2>
          <div className="flex items-center gap-3">
            <span className={`text-lg font-bold ${Number(c.signal_quality) >= 80 ? "text-green-600 dark:text-green-400" : Number(c.signal_quality) >= 60 ? "text-yellow-600 dark:text-yellow-400" : "text-red-600 dark:text-red-400"}`}>
              {c.signal_quality}/100
            </span>
            <span className="h-2 flex-1 overflow-hidden rounded-full bg-[var(--color-border)]">
              <span
                className={`block h-full rounded-full ${Number(c.signal_quality) >= 80 ? "bg-green-500" : Number(c.signal_quality) >= 60 ? "bg-yellow-500" : "bg-red-500"}`}
                style={{ width: `${Number(c.signal_quality)}%` }}
              />
            </span>
          </div>
        </section>

        <section className="mt-8">
          <h2 className="mb-3 text-xs font-bold text-[var(--color-text-secondary)]">
            {T.aiExplanation || "AI explanation"}（{T.beginnerMode} / {T.studentMode} / {T.researchMode}）
          </h2>
          <div className="space-y-4">
            <div className="rounded-xl border border-green-200 bg-green-50/50 p-4 dark:border-green-800 dark:bg-green-950/30">
              <div className="mb-1 text-xs font-bold text-green-700 dark:text-green-400">{T.beginnerMode}</div>
              <p className="whitespace-pre-line text-sm leading-7 text-[var(--color-text-secondary)]">{beginner}</p>
            </div>
            <div className="rounded-xl border border-blue-200 bg-blue-50/50 p-4 dark:border-blue-800 dark:bg-blue-950/30">
              <div className="mb-1 text-xs font-bold text-blue-700 dark:text-blue-400">{T.studentMode}</div>
              <p className="whitespace-pre-line text-sm leading-7 text-[var(--color-text-secondary)]">{student}</p>
            </div>
            <div className="rounded-xl border border-purple-200 bg-purple-50/50 p-4 dark:border-purple-800 dark:bg-purple-950/30">
              <div className="mb-1 text-xs font-bold text-purple-700 dark:text-purple-400">{T.researchMode}</div>
              <p className="whitespace-pre-line text-sm leading-7 text-[var(--color-text-secondary)]">{research}</p>
            </div>
          </div>
        </section>

        {(limitations.length > 0 || cannotTell.length > 0) && (
          <section className="mt-8 space-y-6">
            {limitations.length > 0 && (
              <div>
                <h2 className="mb-2 text-xs font-bold text-[var(--color-text-secondary)]">{src.limitationsTitle}</h2>
                <ul className="list-disc space-y-1.5 pl-5 text-sm leading-7 text-[var(--color-text-secondary)]">
                  {limitations.map((x, i) => <li key={i}>{x}</li>)}
                </ul>
              </div>
            )}
            {cannotTell.length > 0 && (
              <div>
                <h2 className="mb-2 text-xs font-bold text-[var(--color-text-secondary)]">{src.cannotTellTitle}</h2>
                <ul className="list-disc space-y-1.5 pl-5 text-sm leading-7 text-[var(--color-text-secondary)]">
                  {cannotTell.map((x, i) => <li key={i}>{x}</li>)}
                </ul>
              </div>
            )}
          </section>
        )}

                <section className="mt-8 rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] p-3">
          <CaseWaveform caseId={c.id} />
        </section>

        {tags.length > 0 && (
          <div className="mt-6 flex flex-wrap gap-2">
            {tags.map((tag) => (
              <span key={tag} className="rounded-full border border-[var(--color-border)] px-2.5 py-1 text-xs text-[var(--color-text-secondary)]">
                {TAG_LABEL[tag]?.[lang] || tag}
              </span>
            ))}
          </div>
        )}

        <section className="mt-8 rounded-xl border border-[var(--color-border)] p-4">
          <h2 className="mb-2 text-xs font-bold text-[var(--color-text-secondary)]">{src.heading}</h2>
          <dl className="space-y-1.5 text-xs text-[var(--color-text-secondary)]">
            <div className="flex gap-2"><dt className="w-20 shrink-0">{(LBL[lang]||LBL.en).dataset}</dt><dd>{pick(c.dataset, lang)}</dd></div>
            <div className="flex gap-2"><dt className="w-20 shrink-0">{(LBL[lang]||LBL.en).license}</dt><dd>{c.license}</dd></div>
            <div className="flex gap-2"><dt className="w-20 shrink-0">{(LBL[lang]||LBL.en).reading}</dt><dd>{c.readTime || "-"}</dd></div>
          </dl>
        </section>
      </div>

    </main>
  );
}
