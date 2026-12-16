import type { Metadata, Viewport } from "next";
import { cookies, headers } from "next/headers";
import "./globals.css";
import Sidebar from "@/components/Sidebar";
import TopNav from "@/components/TopNav";
import { DisclaimerModal, PostLoginModals } from "@/components/LazyModals";
import ChunkReloadGuard from "@/components/ChunkReloadGuard";
import RoutePrefetcher from "@/components/RoutePrefetcher";
import ErrorBoundary from "@/components/ErrorBoundary";
import NotificationToast from "@/components/NotificationToast";
import PublicPreviewFooter from "@/components/PublicPreviewFooter";
import type { Lang } from "@/lib/translations";
import { LanguageProvider } from "@/lib/language-context";
import { ThemeProvider } from "@/lib/theme-context";
import { AuthProvider } from "@/lib/auth-context";
import { AnalysisProvider } from "@/lib/analysis-context";
import IntroProvider from "@/components/IntroProvider";
import { AppEventProvider } from "@/lib/app-events";

// Metadata in English (SEO default); client-side language handled by LanguageProvider
export const dynamic = "force-dynamic";

/** 站点基准信息（只写可核实的事实：免费、开源 MIT、教育用途） */
const SITE_URL = "https://neuroaccess.cloud";
const SITE_TITLE = "NeuroAccess — Free EEG Analysis & EEG Literacy Platform";
const SITE_DESCRIPTION =
  "NeuroAccess is a free, open-source EEG literacy platform for exploring EEG data, learning brainwave concepts, and understanding signal analysis through interactive tools.";
const OG_TITLE = "NeuroAccess — Understand EEG Without the Complexity";
const OG_DESCRIPTION =
  "Explore EEG data, brainwave concepts, simulations, and educational case studies through a free and open-source EEG literacy platform.";

/**
 * JSON-LD 结构化数据。只包含可验证信息：产品名、网址、免费、MIT 许可、公开仓库。
 * 刻意不写用户数量、评分、医疗认证、奖项、机构合作、科研认证等无法验证的字段。
 *
 * 注意：必须用 <script type="application/ld+json"> 输出。此前的写法是把它塞进
 * Metadata 的 other 字段，结果被输出成 <meta> 标签而不是 script —— 那是无效的，
 * 搜索引擎不会解析这些数据。
 */
const STRUCTURED_DATA = {
  "@context": "https://schema.org",
  "@graph": [
    {
      "@type": "WebSite",
      "@id": `${SITE_URL}/#website`,
      name: "NeuroAccess",
      url: `${SITE_URL}/`,
      description: SITE_DESCRIPTION,
      inLanguage: "en",
      isAccessibleForFree: true,
    },
    {
      "@type": "SoftwareApplication",
      "@id": `${SITE_URL}/#app`,
      name: "NeuroAccess",
      url: `${SITE_URL}/`,
      description: SITE_DESCRIPTION,
      applicationCategory: "EducationalApplication",
      operatingSystem: "Web",
      isAccessibleForFree: true,
      offers: { "@type": "Offer", price: "0", priceCurrency: "USD" },
      license: "https://opensource.org/licenses/MIT",
      codeRepository: "https://github.com/wmz205807/NeuroAccess",
    },
  ],
};

export async function generateMetadata(): Promise<Metadata> {
  const baseUrl = SITE_URL;

  return {
    metadataBase: new URL(SITE_URL),
    alternates: {
      canonical: "/",
      languages: {
        "zh-CN": "/?lang=zh",
        en: "/?lang=en",
        es: "/?lang=es",
        de: "/?lang=de",
        ja: "/?lang=ja",
        "x-default": "/?lang=en",
      },
    },
    // 具体页面（如首页 src/app/page.tsx）可覆盖；未覆盖的页面走 default
    title: { default: SITE_TITLE, template: "%s | NeuroAccess" },
    description: SITE_DESCRIPTION,
    applicationName: "NeuroAccess",
    // 这里刻意不再声明全站 canonical：旧写法让 /cases、/privacy、/terms 等页面
    // 都声明 canonical 指向首页，等于告诉搜索引擎这些页面是首页的重复内容。
    // 各页面应各自声明 canonical（首页已在 src/app/page.tsx 声明）。
    robots: {
      index: true,
      follow: true,
      googleBot: { index: true, follow: true, "max-image-preview": "large", "max-snippet": -1 },
    },
    openGraph: {
      title: OG_TITLE,
      description: OG_DESCRIPTION,
      url: baseUrl,
      siteName: "NeuroAccess",
      images: [
        {
          url: `${baseUrl}/neuroaccess-logo-512.png?v=5`,
          width: 512,
          height: 512,
          alt: "NeuroAccess",
        },
      ],
      locale: "en_US",
      type: "website",
    },
    twitter: {
      // 现有分享图是 1:1 的方形 logo，用 summary 才不会被裁切；
      // 若日后补一张 1.91:1（如 1200×630）的横幅图，再改回 summary_large_image。
      card: "summary",
      title: OG_TITLE,
      description: OG_DESCRIPTION,
      images: [`${baseUrl}/neuroaccess-logo-512.png?v=5`],
    },
    icons: {
      icon: [
        // 2026-12-11：换新文件名，绕开浏览器对 /favicon.ico 的顽固缓存
        { url: "/icon-mark-32.png?v=2", sizes: "32x32", type: "image/png" },
        { url: "/icon-mark.png?v=2", sizes: "512x512", type: "image/png" },
        { url: "/favicon.ico?v=5", sizes: "any" },
        { url: "/favicon.png?v=5", sizes: "32x32", type: "image/png" },
        { url: "/neuroaccess-logo-small.png?v=5", sizes: "128x128", type: "image/png" },
      ],
      apple: [
        { url: "/apple-touch-icon.png?v=5", sizes: "180x180", type: "image/png" },
        { url: "/neuroaccess-logo-512.png?v=5", sizes: "512x512", type: "image/png" },
      ],
    },
    manifest: "/manifest.json?v=5",
    appleWebApp: {
      capable: true,
      statusBarStyle: "default",
      title: "NeuroAccess",
    },
  };
}

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f4f7fc" },
    { media: "(prefers-color-scheme: dark)", color: "#060a12" },
  ],
  width: "device-width",
  initialScale: 1,
  // 2026-10-16 移动端适配：**必须加这条**，否则 body / main 上那些
  // env(safe-area-inset-*) 在刘海屏上一律为 0，等于白写。
  // 加了之后内容才会避让刘海与底部 Home Indicator。
  viewportFit: "cover",
};

export default async function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  // 从 cookie 读取用户语言偏好（SSR），无 cookie 则检测 Accept-Language
  let initialLang: Lang | undefined;
  try {
    const cookieStore = await cookies();
    const langCookie = cookieStore.get("lang");
    const LANGUAGES: Lang[] = ["zh", "en", "es", "fr", "de", "ja", "ko"];
    if (langCookie && LANGUAGES.includes(langCookie.value as Lang)) {
      initialLang = langCookie.value as Lang;
    }
  } catch {}
  if (!initialLang) {
    try {
      const headersList = await headers();
      const acceptLang = headersList.get("accept-language") || "";
      // Parse Accept-Language: "zh-CN,zh;q=0.9,en;q=0.8" → try to find best match
      const browserLangs = acceptLang.split(",").map(s => s.split(";")[0].trim().toLowerCase().split("-")[0].split("_")[0]);
      const LANGUAGES: Lang[] = ["zh", "en", "es", "fr", "de", "ja", "ko"];
      for (const bl of browserLangs) {
        if (LANGUAGES.includes(bl as Lang)) {
          initialLang = bl as Lang;
          break;
        }
      }
    } catch {}
  }
  // 默认英文
  initialLang = initialLang || "en";

  return (
    <html lang={initialLang} suppressHydrationWarning>
      <head>
        {/* 2026-11-20：提前建连 + 预取验证码脚本，减少人机验证弹窗的等待 */}
        <link rel="preconnect" href="https://challenges.cloudflare.com" crossOrigin="anonymous" />
        <link rel="dns-prefetch" href="https://challenges.cloudflare.com" />
        <link rel="preload" as="script" href="https://challenges.cloudflare.com/turnstile/v0/api.js" />
        <script dangerouslySetInnerHTML={{
          // 默认深色（对齐 BCI World 的深空科技蓝）：未存过 theme 时直接上 dark；
          // 用户显式选过 light/dark/system 则完全尊重其选择，不做任何覆盖。
          __html: `(function(){try{var t=localStorage.getItem("theme");var dark=t?(t==="dark"||(t==="system"&&window.matchMedia("(prefers-color-scheme: dark)").matches)):true;if(dark)document.documentElement.classList.add("dark");
// 2026-12-05：首访（还没播过开场）时先藏住正文，只显示品牌开场，
// 否则用户会先看到首页、再被开场盖上来（「首页卡一下」）。二次访问不加这个类。
if(sessionStorage.getItem("neuroaccess-intro-played")!=="true")document.documentElement.classList.add("na-intro-on")}catch(e){}})()`
        }} />
          <script
            dangerouslySetInnerHTML={{
              // 2026-10-18：游客「退出网站 = 退出登录」⇒ 下次进来必须重新勾选
              // 免责声明 / 隐私政策 / 服务条款。这里在 React 挂载**之前**跑，
              // 清掉同意标记（na-last-hide 由 analysis-context 自己消费，这里不删）。
              __html: `(function(){try{var h=Number(sessionStorage.getItem("na-last-hide")||0);if(h&&Date.now()-h>30000){localStorage.removeItem("neuroaccess-disclaimer-accepted");sessionStorage.removeItem("na-guest-consent");sessionStorage.removeItem("na-guest-verified");sessionStorage.removeItem("na-guest-entry");sessionStorage.removeItem("na-consent-privacy");sessionStorage.removeItem("na-consent-terms");sessionStorage.removeItem("na-consent-disclaimer");}}catch(e){}})()`,
            }}
          />
          <script
            dangerouslySetInnerHTML={{
              // 2026-11-05（用户要求）：游客「退出后再进入」必须**立刻**回登录页，
              // 不能先渲染主页面再被弹走。
              // 之所以会"呆一会儿"：游客身份 cookie 是会话级 cookie，浏览器恢复会话
              // 或同浏览器新标签时会残留，服务端中间件据此放行 ⇒ 主页面先渲染；
              // 而 sessionStorage（na-guest-entry）随标签页关闭已消失，前端守卫才把他踢走。
              // 这里在 React 挂载前、首屏绘制前判断：有 cookie 但没有本次进入标记 ⇒
              // 清 cookie 并 replace 到登录页（页面内容不会被看到）。
              __html: `(function(){try{
var p=location.pathname;
var skip=p.indexOf("/login")===0||p.indexOf("/register")===0||p.indexOf("/privacy")===0||p.indexOf("/terms")===0||p.indexOf("/disclaimer")===0;
if(skip)return;
var hasToken=!!localStorage.getItem("neuroaccess-token");
var entry=sessionStorage.getItem("na-guest-entry")==="1";
var ck=document.cookie||"";
var hasGuestCookie=ck.indexOf("na-guest-entry=1")>=0;
if(!hasToken&&hasGuestCookie&&!entry){
  // 2026-11-26：进站即游客。不再清 cookie / 跳登录页，只把本次会话标记补上。
  try{sessionStorage.setItem("na-guest-entry","1")}catch(e){}
}
}catch(e){}})()`,
            }}
          />
          <script
            type="application/ld+json"
            dangerouslySetInnerHTML={{ __html: JSON.stringify(STRUCTURED_DATA) }}
          />
        <link rel="shortcut icon" href="/icon-mark-32.png?v=2" />
        <link rel="apple-touch-icon" href="/apple-touch-icon.png?v=5" />
        <link rel="apple-touch-icon" sizes="180x180" href="/apple-touch-icon.png?v=5" />
        <link rel="apple-touch-icon" sizes="512x512" href="/neuroaccess-logo-512.png?v=5" />
      </head>
      <body className="bg-[var(--color-bg)] text-[var(--color-text)] antialiased" style={{ paddingBottom: "env(safe-area-inset-bottom, 0px)" }}>
        <AuthProvider>
          <ThemeProvider>
            <LanguageProvider initialLang={initialLang}>
              <AppEventProvider>
              <IntroProvider>
              <AnalysisProvider>
              <DisclaimerModal />
              <ChunkReloadGuard />
              <PostLoginModals />
              <NotificationToast />
              <RoutePrefetcher />
              <div className="flex app-shell overflow-hidden">
                <Sidebar />
                <div className="flex-1 flex flex-col overflow-hidden">
                  <TopNav />
                  <main className="flex-1 overflow-y-auto overflow-x-auto scroll-smooth transition-all duration-200">
                    {/* 2026-11-21（用户要求）：页脚放进滚动内容里，
                        跟着页面滚到底部出现，不再固定在屏幕底部。
                        内容不足一屏时仍靠底（min-h-full + mt-auto）。 */}
                    <div className="flex min-h-full flex-col">
                      <div className="flex-1">
                        <ErrorBoundary>
                          {children}
                        </ErrorBoundary>
                      </div>
                      <PublicPreviewFooter />
                    </div>
                  </main>
                </div>
              </div>
              </AnalysisProvider>
              </IntroProvider>
              </AppEventProvider>
            </LanguageProvider>
          </ThemeProvider>
        </AuthProvider>
      </body>
    </html>
  );
}
