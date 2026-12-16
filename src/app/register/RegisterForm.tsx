"use client";

import { useState, useEffect, useRef } from "react";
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
import { Loader2, HelpCircle } from "lucide-react";
import DownloadDataButton from "@/components/DownloadDataButton";

interface RegisterFormProps {
  lang: string;
}

export default function RegisterForm({ lang }: RegisterFormProps) {
  const router = useRouter();
  const { register, token } = useAuth();
  const { lang: ctxLang } = useLang();
  const effectiveLang = ctxLang || lang;

  // 已登录则重定向到首页：token 一旦设置即跳转，不等人机验证/对账流程完成。
  useEffect(() => {
    if (token) {
      router.push("/");
    }
  }, [token]);

  const tf = (key: string, fallback: string) => {
    const val = translations[effectiveLang as keyof typeof translations]?.[key];
    return val || fallback;
  };

  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [code, setCode] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");
  const [codeSentMsg, setCodeSentMsg] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [countdown, setCountdown] = useState(0);
  const [sending, setSending] = useState(false);
  // ── Turnstile 人机验证 ──
  const [turnstileOpen, setTurnstileOpen] = useState(false);
  const turnstileSiteKey = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY || "";
  const pendingRegRef = useRef<{ username: string; email: string; password: string; code: string } | null>(null);
  const turnstileRetryRef = useRef(0);
  const [devCode, setDevCode] = useState("");
  const countdownRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const sendingRef = useRef(false);

  useEffect(() => {
    return () => {
      if (countdownRef.current) { clearInterval(countdownRef.current); countdownRef.current = null; }
    };
  }, []);

  const handleSendCode = async () => {
    if (!email || countdown > 0 || sendingRef.current) return;
    // 发送前先校验邮箱格式，非法则本地提示，不发请求
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim())) {
      setError(tf("invalidEmail", "Please enter a valid email address") || "Please enter a valid email address");
      return;
    }
    sendingRef.current = true;
    setSending(true);
    setError("");
    setCodeSentMsg(false);
    setDevCode("");
    try {
      const resp = await fetch(`${process.env.NEXT_PUBLIC_API_URL || ""}/api/auth/register-verification-code`, {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: new URLSearchParams({ email }),
      });
      let data: any;
      try { data = await resp.json(); } catch { data = { detail: tf("sendCodeFailed", "Failed to send verification code") }; }
      if (resp.ok && data.success) {
        setCountdown(60);
        // email_sent 才是「邮件是否真的发出」的真源：SMTP 未配置/发送失败时后端仍返回
        // success=true（验证码已生成入库），但绝不能提示「验证码已发送到你的邮箱」。
        // 字段缺失视为已发送，兼容旧后端。
        const sentOk = !data.email_sent || data.email_sent === "sent";
        setCodeSentMsg(sentOk);
        if (!sentOk) setError(tf("sendCodeFailed", "Failed to send verification code"));
        if (countdownRef.current) clearInterval(countdownRef.current);
        countdownRef.current = setInterval(() => {
          setCountdown(prev => { if (prev <= 1) { clearInterval(countdownRef.current!); countdownRef.current = null; return 0; } return prev - 1; });
        }, 1000);
        if (process.env.NODE_ENV === "development" && data.dev_code) { setDevCode(data.dev_code); }
      } else {
        setCodeSentMsg(false);
        setError(data.detail || data.error || tf("sendCodeFailed", "Failed to send verification code"));
      }
    } catch (err: any) {
      setError(err.message || tf("networkErrorMsg", "Network error"));
    } finally { sendingRef.current = false; setSending(false); }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    if (password !== confirmPassword) { setError(tf("passwordMismatch", "Passwords do not match")); return; }
    setSubmitting(true);
    try {
      const result = await register(username, email, password, code);
      if (result.success) { router.push("/"); }
      else if (result.needsCaptcha) {
        pendingRegRef.current = { username, email, password, code };
        setTurnstileOpen(true);
      }
      else { setError(result.error || tf("registerFailed", "Registration failed")); }
    } catch (err: any) { setError(err.message || tf("networkErrorMsg", "Network error")); }
    finally { setSubmitting(false); }
  };

  // ── Turnstile 人机验证回调 ──
  const handleTurnstileVerify = async (cfToken: string) => {
    try {
      const pending = pendingRegRef.current;
      if (!pending) { setError(tf("verificationStateLost", "Verification state lost, please register again")); setTurnstileOpen(false); return; }
      const result = await register(pending.username, pending.email, pending.password, pending.code, cfToken);
      if (result.success) { turnstileRetryRef.current = 0; window.location.assign("/"); }
      else if (result.needsCaptcha) {
        // token 无效/过期：保留 pending，重开验证弹窗重试；超过 3 次停止，避免无限闪烁
        turnstileRetryRef.current += 1;
        if (turnstileRetryRef.current >= 3) {
          pendingRegRef.current = null;
          setTurnstileOpen(false);
          setError(tf("verificationFailed", "Human verification failed, please try again"));
          return;
        }
        pendingRegRef.current = pending;
        setTurnstileOpen(false);
        setTimeout(function(){ setTurnstileOpen(true); }, 60);
        return;
      }
      else { setTurnstileOpen(false); setError(result.error || tf("registerFailed", "Registration failed")); }
      pendingRegRef.current = null;
    } catch (err: any) {
      pendingRegRef.current = null;
      setTurnstileOpen(false);
      setError(err.message || tf("networkErrorMsg", "Network error"));
    }
  };

  return (
    <motion.div className="h-full overflow-y-auto overscroll-contain flex flex-col lg:min-h-[calc(100dvh-9rem)] bg-[var(--color-bg)] relative z-10 pb-16" initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.32, ease: [0.22, 0.8, 0.22, 1] }}>
      <div className="absolute top-4 right-4 z-20 hidden sm:block"><AuthSettingsBar /></div>
      {/* 2026-11-05：桌面端双栏（与登录页一致）—— 左品牌/介绍，右注册表单；移动端单列 */}
      <div className="w-full max-w-6xl mx-auto my-auto px-4 py-10 sm:px-6 lg:px-10 lg:py-14 flex items-center justify-center gap-10 lg:gap-16">

        <aside className="hidden lg:flex flex-1 flex-col justify-center max-w-md">
          <img src="/neuroaccess-logo.png?v=5" alt="NeuroAccess" width={72} height={72} className="w-[72px] h-[72px] rounded-2xl object-cover mb-6" />
          <h1 className="text-4xl font-bold tracking-tight text-[var(--color-text)]">NeuroAccess</h1>
          <p className="mt-5 text-sm leading-7 text-[var(--color-text-secondary)]">{tf("siteIntro", "")}</p>
          <p className="mt-4 inline-flex w-fit items-center rounded-full border border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-1.5 text-[11px] font-semibold text-[var(--color-primary)]">
            {tf("freePlatform", "")}
          </p>

          {/* 2026-11-19 用户要求：与登录页一致，把「没有 EEG 文件？」提示卡放在左侧介绍栏下方 */}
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

      <div className="w-full max-w-md lg:w-[440px] lg:max-w-none p-5 sm:p-8 rounded-2xl bg-[var(--color-surface)] border border-[var(--color-border)] mx-3 sm:mx-auto lg:mx-0 shrink-0">
        <div className="lg:hidden mb-6 p-3 rounded-xl bg-gradient-to-r from-blue-50/80 to-cyan-50/80 dark:from-blue-950/30 dark:to-cyan-950/30 border border-blue-200/50 dark:border-blue-800/30 text-xs leading-relaxed text-[var(--color-text)]">
          {tf("siteIntro", "")}
          <span className="mt-2 block font-semibold text-blue-600 dark:text-blue-400 text-[11px]">{tf("freePlatform", "")}</span>
        </div>
        <div className="text-center mb-8">
          <img src="/neuroaccess-logo.png?v=5" alt="NeuroAccess" width={48} height={48} className="w-12 h-12 rounded-xl mx-auto mb-3 object-cover lg:hidden" />
          <h1 className="text-2xl font-bold text-[var(--color-text)] lg:hidden">NeuroAccess</h1>
          <p className="mt-2 text-sm text-[var(--color-text-secondary)]">{tf("register", "Register")}</p>
        </div>
        {/* 小屏（lg 以下）保留一份：左侧介绍栏在小屏是隐藏的 */}
        <div className="lg:hidden mt-5 mb-4 rounded-xl border border-[var(--color-border)] bg-[var(--color-bg)] p-3.5">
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

        <form onSubmit={handleSubmit} className="space-y-4">
          <FloatingField
            id="reg-username"
            label={tf("username", "Username")}
            value={username}
            onChange={(v) => {
              setUsername(v); // 始终同步 state，避免显示值与提交值不一致
              if (v === "") { setError(tf("usernameRequired", "Please enter a username")); return; }
              const firstChar = Array.from(v)[0]||"";
              const isLetterStart = /^\p{L}/u.test(firstChar);
              if (!isLetterStart) { setError(tf("usernameMustStartWithLetter", "Username must start with a letter")); return; }
              if (/[!@#$%^&*()+\=\[\]{}|\\;:'"`/<>?~.,。]/.test(v)) { setError(tf("usernameNoSpecialChars", "Username cannot contain special characters")); return; }
              if (/\s{2,}/.test(v)) { setError(tf("noConsecutiveSpaces", "Username cannot have consecutive spaces")); return; }
              const vlen = Array.from(v).filter(ch => !/[\u0300-\u036f\u0483-\u0489]/.test(ch)).length;
              if (vlen >= 2 && vlen <= 20) { setError(""); }
              else if (vlen === 1) { setError(tf("usernameTooShort", "Username must be at least 2 characters")); }
              else if (vlen > 20) { setError(tf("usernameTooLong", "Username must be at most 20 characters")); }
            }}
            autoComplete="username"
            required
            minLength={2}
            maxLength={20}
          />
          <div className="flex gap-2">
            <FloatingField
              id="reg-email"
              label={tf("email", "Email")}
              type="email"
              value={email}
              onChange={setEmail}
              autoComplete="email"
              inputMode="email"
              className="flex-1"
              required
            />
            <button type="button" onClick={handleSendCode} disabled={!email || countdown > 0 || sending}
              className="self-stretch px-4 rounded-xl bg-[var(--color-primary)] text-[var(--color-bg)] text-sm font-medium hover:opacity-90 disabled:opacity-40 transition-opacity whitespace-nowrap">
              {countdown > 0 ? `${countdown}s` : tf("sendCode", "Get code")}
            </button>
          </div>
          <div>
            <CodeInput
              value={code}
              onChange={setCode}
              label={tf("verificationCode", "Verification code")}
            />
            {process.env.NODE_ENV === "development" && devCode && (
              <p className="mt-2 text-xs text-amber-600 dark:text-amber-400 bg-amber-50 dark:bg-amber-950/30 rounded-lg px-3 py-2">
                {tf("emailNotConfigured", "Email service not configured, dev code")}: <code className="font-mono font-bold text-base">{devCode}</code>
              </p>)}
            {codeSentMsg && (
              <p className="mt-2 text-xs text-green-600 dark:text-green-400 bg-green-50 dark:bg-green-950/30 rounded-lg px-3 py-2">
                {tf("codeSentToEmail", "Verification code sent to your email, valid for 10 minutes")}
              </p>
            )}
          </div>
          <FloatingField
            id="reg-password"
            label={tf("password", "Password")}
            type={showPassword ? "text" : "password"}
            value={password}
            onChange={setPassword}
            autoComplete="new-password"
            required
            minLength={6}
            right={
              <button type="button" onClick={() => setShowPassword(!showPassword)} className="flex min-h-[44px] min-w-[44px] items-center justify-center rounded-lg text-[var(--color-text-secondary)] hover:text-[var(--color-text)] transition-colors" tabIndex={0} aria-label={showPassword ? "Hide password" : "Show password"}>
                {showPassword ? (
                  <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/><path d="m3 3 18 18"/></svg>
                ) : (
                  <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>
                )}
              </button>
            }
          />
          <FloatingField
            id="reg-confirm"
            label={tf("confirmPassword", "Confirm Password")}
            type={showPassword ? "text" : "password"}
            value={confirmPassword}
            onChange={setConfirmPassword}
            autoComplete="new-password"
            required
          />
          {error && (<div role="alert" aria-live="assertive" className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-500 dark:text-red-400 text-sm">{error}</div>)}
          <button type="submit" disabled={submitting} aria-busy={submitting} className="w-full min-h-[44px] py-2.5 px-4 rounded-2xl bg-[var(--color-primary)] text-[var(--color-bg)] font-semibold text-sm hover:opacity-90 disabled:opacity-40 transition-opacity">
            {submitting ? (
              <Loader2 className="mx-auto h-4 w-4 animate-spin" aria-hidden="true" />
            ) : (
              tf("registerButton", "Register")
            )}
          </button>
        </form>
        <div className="mt-6 text-center text-sm text-[var(--color-text-secondary)]">
          {tf("hasAccount", "Already have an account?")}{" "}
          <Link href="/login" className="inline-block py-3 -my-3 font-medium underline underline-offset-2 hover:opacity-70 transition-opacity">{tf("login", "Login")}</Link>
        </div>
      </div>
      </div>
      <TurnstileModal siteKey={turnstileSiteKey} open={turnstileOpen} onVerify={handleTurnstileVerify} onClose={() => { setTurnstileOpen(false); pendingRegRef.current = null; }} />
    </motion.div>
  );
}
