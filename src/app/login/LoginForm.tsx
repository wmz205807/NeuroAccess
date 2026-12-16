"use client";

import { useState, useRef, useEffect } from "react";
import { motion } from "framer-motion";
import { useRouter } from "next/navigation";
import { useAuth } from "@/lib/auth-context";
import { useLang } from "@/lib/language-context";
import Link from "next/link";
import FloatingField from "@/components/ui/FloatingField";
import CodeInput from "@/components/ui/CodeInput";
import { translations } from "@/lib/translations";
import AuthSettingsBar from "@/components/AuthSettingsBar";
import TurnstileModal from "@/components/TurnstileModal";
import DownloadDataButton from "@/components/DownloadDataButton";
import { Loader2, HelpCircle } from "lucide-react";

interface LoginFormProps {
  lang: string;
}

export default function LoginForm({ lang }: LoginFormProps) {
  const router = useRouter();
  const { login, sendLoginCode, loginWithCode, token } = useAuth();
  const { lang: ctxLang } = useLang();
  const effectiveLang = ctxLang || lang;

  // 已登录则重定向到首页：token 一旦由 login() 设置即触发跳转，
  // 不等 login() 内部的同步对账（await syncReportsOnLogin）跑完——
  // 移动端慢网络下若等对账完成再跳，用户会感觉"人机验证通过后没跳转"。
  useEffect(() => {
    if (token) {
      router.push("/");
    }
  }, [token]);

  // ── Password mode state ──
  const [usernameOrEmail, setUsernameOrEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);

  // ── Code mode state ──
  const [useCode, setUseCode] = useState(false);
  const [codeEmail, setCodeEmail] = useState("");
  const [code, setCode] = useState("");
  const [codeCountdown, setCodeCountdown] = useState(0);
  const [codeSending, setCodeSending] = useState(false);
  const countdownRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const sendingRef = useRef(false);

  // ── Shared state ──
  const [error, setError] = useState("");
  const [codeSentMsg, setCodeSentMsg] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  // ── Turnstile 人机验证 ──
  const [turnstileOpen, setTurnstileOpen] = useState(false);
  const turnstileSiteKey = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY || "";
  const pendingLoginRef = useRef<{ type: "password" | "code"; args: Record<string, string> } | null>(null);
  const turnstileRetryRef = useRef(0);

  // Cleanup countdown
  useEffect(() => {
    return () => {
      if (countdownRef.current) {
        clearInterval(countdownRef.current);
        countdownRef.current = null;
      }
    };
  }, []);

  // ── Helper ──
  const tf = (key: string, fallback: string) => {
    const val = translations[effectiveLang as keyof typeof translations]?.[key];
    return val || fallback;
  };

  // ── Password submit ──
  const handlePasswordSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const result = await login(usernameOrEmail, password);
      if (result.success) {
        router.push("/");
      } else if (result.needsCaptcha) {
        pendingLoginRef.current = { type: "password", args: { usernameOrEmail, password } };
        turnstileRetryRef.current = 0;
        setTurnstileOpen(true);
      } else {
        setError(result.error || tf("loginFailed", "Login failed"));
      }
    } catch (err: any) {
      setError(err.message || tf("networkErrorMsg", "Network error"));
    } finally {
      setSubmitting(false);
    }
  };

  // ── Code submit ──
  const handleCodeSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setSubmitting(true);
    try {
      const result = await loginWithCode(codeEmail, code);
      if (result.success) {
        router.push("/");
      } else if (result.needsCaptcha) {
        pendingLoginRef.current = { type: "code", args: { codeEmail, code } };
        turnstileRetryRef.current = 0;
        setTurnstileOpen(true);
      } else {
        setError(result.error || tf("verificationCodeFailed", "Verification failed"));
      }
    } catch (err: any) {
      setError(err.message || tf("networkErrorMsg", "Network error"));
    } finally {
      setSubmitting(false);
    }
  };

  // ── Send login code ──
  const handleSendCode = async () => {
    if (!codeEmail.trim() || codeCountdown > 0 || sendingRef.current) return;
    // 发送前先校验邮箱格式，非法则本地提示，不发请求
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(codeEmail.trim())) {
      setError(tf("invalidEmail", "Please enter a valid email address") || "Please enter a valid email address");
      return;
    }
    sendingRef.current = true;
    setCodeSending(true);
    setError("");
    try {
      const result = await sendLoginCode(codeEmail.trim());
      if (result.success) {
        setCodeCountdown(60);
        // email_sent 才是「邮件是否真的发出」的真源：SMTP 未配置/发送失败时后端仍返回
        // success=true（验证码已生成入库），但绝不能提示「验证码已发送到你的邮箱」。
        const sentOk = !result.emailSent || result.emailSent === "sent";
        setCodeSentMsg(sentOk);
        if (!sentOk) setError(tf("sendCodeFailed", "Failed to send verification code"));
        if (countdownRef.current) clearInterval(countdownRef.current);
        countdownRef.current = setInterval(() => {
          setCodeCountdown((prev) => {
            if (prev <= 1) {
              if (countdownRef.current) clearInterval(countdownRef.current);
              countdownRef.current = null;
              return 0;
            }
            return prev - 1;
          });
        }, 1000);
      } else {
        setCodeSentMsg(false);
        setError(result.error || tf("sendCodeFailed", "Failed to send code"));
      }
    } catch (err: any) {
      setCodeSentMsg(false);
      setError(err.message || tf("networkErrorMsg", "Network error"));
    } finally {
      sendingRef.current = false;
      setCodeSending(false);
    }
  };

  // ── Turnstile 人机验证回调 ──
  const handleTurnstileVerify = async (cfToken: string) => {
    try {
      const pending = pendingLoginRef.current;
      if (!pending) { setTurnstileOpen(false); return; }
      let result: { success: boolean; error?: string; needsCaptcha?: boolean; termsAccepted?: boolean; needsUsernameSetup?: boolean };
      if (pending.type === "password") {
        result = await login(pending.args.usernameOrEmail, pending.args.password, cfToken);
      } else {
        result = await loginWithCode(pending.args.codeEmail, pending.args.code, cfToken);
      }
      if (result.success) { turnstileRetryRef.current = 0; window.location.replace("/"); }
      else if (result.needsCaptcha) {
        // token 无效/过期：保留 pending，重开验证弹窗重试；超过 3 次停止，避免无限闪烁
        turnstileRetryRef.current += 1;
        if (turnstileRetryRef.current >= 3) {
          pendingLoginRef.current = null;
          setTurnstileOpen(false);
          setError(tf("verificationFailed", "Human verification failed, please try again") || "Human verification failed, please try again");
          return;
        }
        pendingLoginRef.current = pending;
        setTurnstileOpen(false);
        setTimeout(function(){ setTurnstileOpen(true); }, 60);
        return;
      }
      else { setTurnstileOpen(false); setError(result.error || tf("loginFailed", "Login failed")); }
      pendingLoginRef.current = null;
    } catch (err: any) {
      pendingLoginRef.current = null;
      setTurnstileOpen(false);
      setError(err.message || tf("networkErrorMsg", "Network error"));
    }
  };

  // ── Switch modes ──
  const switchToCodeMode = () => {
    setUseCode(true);
    setError("");
    setCodeSentMsg(false);
    // 仅当输入看起来像邮箱时才预填（用户名不是邮箱，不能拿去收验证码）
    setCodeEmail(/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(usernameOrEmail.trim()) ? usernameOrEmail.trim() : "");
    setCode("");
  };
  const switchToPasswordMode = () => {
    setUseCode(false);
    setError("");
    setCodeSentMsg(false);
    setCode("");
  };

  return (
    <motion.div
      className="h-full overflow-y-auto overscroll-contain flex flex-col lg:min-h-[calc(100dvh-9rem)] bg-[var(--color-bg)] relative z-10 pb-16"
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.32, ease: [0.22, 0.8, 0.22, 1] }}
    >
      <div className="absolute top-4 right-4 z-20 hidden sm:block">
        <AuthSettingsBar />
      </div>

      {/* 2026-11-05（用户要求）：桌面端改双栏 —— 左品牌/介绍，右登录表单；移动端仍是单列。 */}
      <div className="w-full max-w-6xl mx-auto my-auto px-4 py-10 sm:px-6 lg:px-10 lg:py-14 flex items-center justify-center gap-10 lg:gap-16">

        {/* 左栏：桌面端专用品牌区 */}
        <aside className="hidden lg:flex flex-1 flex-col justify-center max-w-md">
          <img src="/neuroaccess-logo.png?v=5" alt="NeuroAccess" width={72} height={72} className="w-[72px] h-[72px] rounded-2xl object-cover mb-6" />
          <h1 className="text-4xl font-bold tracking-tight text-[var(--color-text)]">NeuroAccess</h1>
          <p className="mt-5 text-sm leading-7 text-[var(--color-text-secondary)]">{tf("siteIntro", "")}</p>
          <p className="mt-4 inline-flex w-fit items-center rounded-full border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-1.5 text-[11px] font-semibold text-[var(--color-primary)]">
            {tf("freePlatform", "")}
          </p>

          {/* 2026-11-19 用户要求：把「没有 EEG 文件？」提示卡挪到左边介绍栏下方 */}
          <div className="mt-7 w-full rounded-xl border border-[var(--color-border)] bg-[var(--color-surface)] p-3.5">
            <div className="flex items-start gap-2.5">
              <HelpCircle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-accent)]" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <div className="text-xs font-semibold text-[var(--color-text)]">
                  {tf("noEegFileTitle", "No EEG file?")}
                </div>
                <p className="mt-1 text-[11px] leading-5 text-[var(--color-text-secondary)]">
                  {tf("noEegFileBody", "Don't have an EEG file? Don't worry — sample files are included. Download one?")}
                </p>
                <div className="mt-2.5">
                  <DownloadDataButton />
                </div>
              </div>
            </div>
          </div>
        </aside>

      {/* 2026-10-18：小屏上卡片原来会被右上角「设置」浮标压住（浮标是 absolute top-4）。
          这里给卡片留出顶部空间；sm 以上布局不变。 */}
      <div className="w-full max-w-md lg:w-[440px] lg:max-w-none mt-12 sm:mt-0 p-5 sm:p-8 rounded-2xl bg-[var(--color-surface)] border border-[var(--color-border)] mx-3 sm:mx-auto lg:mx-0 shrink-0">
        {/* 桌面双栏时这段介绍已在左侧显示，避免重复 */}
        <div className="lg:hidden mb-6 p-3 rounded-xl bg-gradient-to-r from-blue-50/80 to-cyan-50/80 dark:from-blue-950/30 dark:to-cyan-950/30 border border-blue-200/50 dark:border-blue-800/30 text-xs leading-relaxed text-[var(--color-text)]">
          {tf("siteIntro", "")}
          <span className="mt-2 block font-semibold text-blue-600 dark:text-blue-400 text-[11px]">{tf("freePlatform", "")}</span>
        </div>

        <div className="text-center mb-8">
          <img src="/neuroaccess-logo.png?v=5" alt="NeuroAccess" width={48} height={48} className="w-12 h-12 rounded-xl mx-auto mb-3 object-cover lg:hidden" />
          <h1 className="text-2xl font-bold text-[var(--color-text)] lg:hidden">NeuroAccess</h1>
          <p className="mt-2 text-sm text-[var(--color-text-secondary)]">{tf("login", "Log in")}</p>
        </div>

        {!useCode ? (
          <form onSubmit={handlePasswordSubmit} className="space-y-4">
            <FloatingField
              id="login-account"
              label={`${tf("username", "Username")} / ${tf("email", "Email")}`}
              value={usernameOrEmail}
              onChange={setUsernameOrEmail}
              autoComplete="username"
              required
            />
            <div>
              <FloatingField
                id="login-password"
                label={tf("password", "Password")}
                type={showPassword ? "text" : "password"}
                value={password}
                onChange={setPassword}
                autoComplete="current-password"
                required
                right={
                  <button type="button" onClick={() => setShowPassword(!showPassword)}
                    className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg text-[var(--color-text-secondary)] hover:text-[var(--color-text)] transition-colors" tabIndex={0}
                    aria-label={showPassword ? "Hide password" : "Show password"}>
                    {showPassword ? (
                      <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/><path d="m3 3 18 18"/></svg>
                    ) : (
                      <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>
                    )}
                  </button>
                }
              />
                <button type="button" onClick={switchToCodeMode} className="mt-1.5 inline-flex min-h-[44px] items-center text-xs text-[var(--color-primary)] hover:opacity-80 transition-opacity">
                  {tf("useCodeLogin", "Log in with code")}
                </button>
            </div>

            {error && (
              <div role="alert" aria-live="assertive" className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-500 dark:text-red-400 text-sm">
                {error}
              </div>
            )}

            <button type="submit" disabled={submitting} aria-busy={submitting}
              className="w-full min-h-[44px] py-2.5 px-4 rounded-2xl bg-[var(--color-primary)] text-[var(--color-bg)] font-semibold text-sm hover:opacity-90 disabled:opacity-40 transition-opacity">
              {submitting ? (
                <Loader2 className="mx-auto h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                tf("loginButton", "Login")
              )}
            </button>
          </form>
        ) : (
          <form onSubmit={handleCodeSubmit} className="space-y-4">
            <FloatingField
              id="login-email"
              label={tf("email", "Email")}
              type="email"
              value={codeEmail}
              onChange={setCodeEmail}
              autoComplete="email"
              inputMode="email"
              required
            />
            <div>
              <label className="block text-xs text-[var(--color-text-secondary)] mb-1.5">{tf("verificationCode", "Verification Code")}</label>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                <div className="flex-1 min-w-0">
                  <CodeInput
                    value={code}
                    onChange={setCode}
                    label={tf("verificationCode", "Verification Code")}
                  />
                </div>
                <button type="button" onClick={handleSendCode} disabled={codeCountdown > 0 || codeSending}
                  className="min-h-[40px] w-full shrink-0 rounded-xl bg-[var(--color-primary)]/10 px-3 py-2.5 text-xs font-medium text-[var(--color-primary)] transition-colors hover:bg-[var(--color-primary)]/20 disabled:opacity-40 whitespace-nowrap sm:w-auto">
                  {codeCountdown > 0 ? `${codeCountdown}s` : tf("getCode", "Get Code")}
                </button>
              </div>
            </div>

            {codeSentMsg && (
              <div className="p-3 rounded-xl bg-green-500/10 border border-green-500/20 text-green-600 dark:text-green-400 text-sm">
                {tf("codeSentToEmail", "Verification code sent to your email, valid for 10 minutes")}
              </div>
            )}

            {error && (
              <div role="alert" aria-live="assertive" className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-500 dark:text-red-400 text-sm">
                {error}
              </div>
            )}

            <button type="submit" disabled={submitting} aria-busy={submitting}
              className="w-full min-h-[44px] py-2.5 px-4 rounded-2xl bg-[var(--color-primary)] text-[var(--color-bg)] font-semibold text-sm hover:opacity-90 disabled:opacity-40 transition-opacity">
              {submitting ? (
                <Loader2 className="mx-auto h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                tf("loginButton", "Login")
              )}
            </button>

            <button type="button" onClick={switchToPasswordMode}
              className="w-full text-center text-xs text-[var(--color-text-secondary)] hover:text-[var(--color-text)] transition-colors">
              {tf("backToPasswordLogin", "Back to password login")}
            </button>
          </form>
        )}

        {/* 小屏（lg 以下）保留一份：左侧介绍栏在小屏是隐藏的 */}
        <div className="lg:hidden mt-6 rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] p-3.5">
          <div className="flex items-start gap-2.5">
            <HelpCircle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--color-accent)]" aria-hidden="true" />
            <div className="min-w-0 flex-1">
              <div className="text-xs font-semibold text-[var(--color-text)]">
                {tf("noEegFileTitle", "No EEG file?")}
              </div>
              <p className="mt-1 text-[11px] leading-5 text-[var(--color-text-secondary)]">
                {tf("noEegFileBody", "Don't have an EEG file? / 没有 EEG 文件？")}
              </p>
              <div className="mt-2.5">
                <DownloadDataButton />
              </div>
            </div>
          </div>
        </div>

        <div className="mt-6 text-center text-sm text-[var(--color-text-secondary)]">
          {tf("noAccount", "No account?")}{" "}
          <Link href="/register" className="inline-block py-3 -my-3 font-medium underline underline-offset-2 hover:opacity-70 transition-opacity">
            {tf("register", "Register")}
          </Link>
        </div>
        <p className="mt-3 text-center text-xs text-[var(--color-text-secondary)]">
          {tf("loginHint", "You will be redirected after login.")}
        </p>

        {/* 游客模式：不登录直接进入，布局与登录态一致 */}
        <div className="mt-6 pt-5 border-t border-[var(--color-border)]">
          <button
            type="button"
            onClick={() => {
              // 2026-10-25：点「以游客身份浏览」= 一次新的进入
              // ⇒ 清掉上一次进入的验证/勾选记录（刷新不重来，但重新进入必重来），
              //   并标记本次已选择游客身份（否则会被守卫送回登录页）。
              try {
                sessionStorage.removeItem("na-guest-verified");
                sessionStorage.removeItem("na-guest-consent");
                sessionStorage.setItem("na-guest-entry", "1");
              } catch {}
              // 服务端中间件据此放行游客页面；会话级 cookie（无 max-age）⇒ 关浏览器即失效
              try { document.cookie = "na-guest-entry=1; path=/; SameSite=Lax"; } catch {}
              // 整页跳转：确保请求携带游客 cookie（SPA 预取可能在 cookie 生效前被判未登录）
              window.location.href = "/";
            }}
            className="w-full min-h-[44px] py-2.5 px-4 rounded-2xl border border-[var(--color-border)] bg-[var(--color-surface)] text-sm font-medium text-[var(--color-text)] hover:border-[var(--color-text-secondary)] transition-colors"
          >
            {tf("continueAsGuest", "Continue as guest")}
          </button>
          <p className="mt-2 text-center text-xs leading-5 text-[var(--color-text-secondary)]">
            {tf("continueAsGuestHint", "Guests can browse analysis and learning content; reports require an account.")}
          </p>
        </div>
        </div>
      </div>
      <TurnstileModal siteKey={turnstileSiteKey} open={turnstileOpen} onVerify={handleTurnstileVerify} onClose={() => { setTurnstileOpen(false); pendingLoginRef.current = null; }} />
      </motion.div>
  );
}
