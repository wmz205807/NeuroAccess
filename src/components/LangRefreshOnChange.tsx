"use client";

import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useLang } from "@/lib/language-context";

/** 服务端渲染的页面上，语言切换后自动刷新，让 SSR 文案跟着变。 */
export default function LangRefreshOnChange({ serverLang }: { serverLang: string }) {
  const { lang } = useLang();
  const router = useRouter();

  useEffect(() => {
    if (lang && lang !== serverLang) {
      try {
        document.cookie = `lang=${lang}; path=/; max-age=2592000`;
      } catch {}
      router.refresh();
    }
  }, [lang, serverLang, router]);

  return null;
}
