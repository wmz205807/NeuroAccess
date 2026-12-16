import { cases } from "@/lib/cases-data";
import { buildWaveformSvg } from "@/lib/waveform-svg";

const CACHE = new Map<string, string>();

export async function GET(
  _req: Request,
  { params }: { params: Promise<{ id: string }> },
) {
  const { id } = await params;
  if (!cases.find((c) => c.id === id)) {
    return new Response("not found", { status: 404 });
  }
  const hit = CACHE.get(id);
  if (hit) {
    return new Response(hit, {
      headers: { "Content-Type": "image/svg+xml", "Cache-Control": "public, max-age=86400, immutable" },
    });
  }
  try {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    const j: any = await fetch(
      `http://127.0.0.1:8000/api/cases/waveform?case_id=${id}&page=0`,
      { cache: "no-store" },
    ).then((r) => r.json());
    const wp = j?.waveform_preview || (j?.channels ? j : null);
    if (!wp) return new Response("no data", { status: 502 });

    let svg = buildWaveformSvg({ waveform_preview: wp }, 0);
    if (svg && !svg.includes("viewBox")) {
      svg = svg.replace("<svg", '<svg viewBox="0 0 1380 874" preserveAspectRatio="xMidYMid meet"');
    }
    CACHE.set(id, svg);
    return new Response(svg, {
      headers: { "Content-Type": "image/svg+xml", "Cache-Control": "public, max-age=86400, immutable" },
    });
  } catch {
    return new Response("error", { status: 500 });
  }
}
