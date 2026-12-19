import { useQuery } from "@tanstack/react-query";
import Logo from "../components/Logo";
import { type FormEvent, useState } from "react";
import { Button, ErrorBox, Field, Input, Spinner } from "../components/ui";
import { api, errorMessage } from "../lib/api";
import { useAuth } from "../lib/context";

export default function Login() {
  const { login, register } = useAuth();
  const { data: status, isLoading, error: statusError } = useQuery({ queryKey: ["auth-status"], queryFn: () => api.get("/auth/status"), retry: false });
  const [mode, setMode] = useState<"login" | "register" | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (isLoading) return <Spinner label="Connecting…" />;
  const firstRun = status && !status.has_users;
  const active = mode ?? (firstRun ? "register" : "login");

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await (active === "register" ? register(email, password) : login(email, password));
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid min-h-screen bg-slate-50 dark:bg-slate-950 lg:grid-cols-[1.05fr_1fr]">
      <aside className="relative hidden overflow-hidden bg-navy-950 p-10 text-white lg:flex lg:flex-col lg:justify-between">
        <div className="pointer-events-none absolute -right-24 -top-24 h-80 w-80 rounded-full bg-brand-600/25 blur-3xl" aria-hidden />
        <div className="pointer-events-none absolute -bottom-32 -left-16 h-80 w-80 rounded-full bg-accent-600/20 blur-3xl" aria-hidden />
        <div className="relative flex items-center gap-2.5">
          <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-white/10 ring-1 ring-inset ring-white/15"><Logo className="h-5 w-5" /></span>
          <span className="text-sm font-semibold tracking-tight">QRM SEO Platform</span>
        </div>
        <div className="relative max-w-md">
          <h2 className="text-3xl font-semibold leading-tight tracking-tight">SEO decisions backed by your own data.</h2>
          <p className="mt-3 text-sm leading-relaxed text-slate-300">Audits, Search Console, Analytics, competitor crawls and AI recommendations in one workspace. Every change waits for your approval.</p>
          <ul className="mt-6 space-y-2 text-sm text-slate-200">
            {["Technical audits and page speed", "Keyword, SERP and competitor research", "Evidence-based AI recommendations"].map((t) => (
              <li key={t} className="flex items-center gap-2"><span className="h-1.5 w-1.5 rounded-full bg-accent-400" />{t}</li>
            ))}
          </ul>
        </div>
        <p className="relative text-xs text-slate-400">Free and open source. Your data stays on this machine.</p>
      </aside>
      <main className="flex items-center justify-center p-4 sm:p-8">
        <div className="w-full max-w-sm animate-fade-in">
          <div className="mb-6">
            <span className="mb-4 flex h-11 w-11 items-center justify-center rounded-xl bg-navy-950 text-white lg:hidden"><Logo className="h-5 w-5" /></span>
            <h1 className="text-2xl font-semibold tracking-tight text-ink dark:text-slate-50">{firstRun ? "Set up your workspace" : active === "register" ? "Create an account" : "Welcome back"}</h1>
            <p className="mt-1 text-sm text-slate-500 dark:text-slate-400">
              {firstRun ? "Welcome. Create the administrator account for this installation." : active === "register" ? "Create an account" : "Sign in to your workspace"}
            </p>
          </div>
          <form onSubmit={submit} className="space-y-4 rounded-xl border border-slate-200/90 bg-white p-6 shadow-card dark:border-slate-800 dark:bg-slate-900">
            {statusError ? <ErrorBox error={statusError} /> : null}
            {error && <ErrorBox error={error} />}
            <Field label="Email">
              <Input type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" />
            </Field>
            <Field label="Password" hint={active === "register" ? "At least 8 characters. Stored as an Argon2id hash." : undefined}>
              <Input type="password" autoComplete={active === "register" ? "new-password" : "current-password"} required
                minLength={active === "register" ? 8 : 1} value={password} onChange={(e) => setPassword(e.target.value)} />
            </Field>
            <Button type="submit" variant="primary" loading={busy} className="h-10 w-full">{active === "register" ? "Create account" : "Sign in"}</Button>
            {!firstRun && status?.registration_open && (
              <button type="button" className="block w-full text-center text-xs text-brand-700 hover:underline dark:text-brand-300"
                onClick={() => { setMode(active === "login" ? "register" : "login"); setError(null); }}>
                {active === "login" ? "Need an account? Register" : "Already registered? Sign in"}
              </button>
            )}
          </form>
          <p className="mt-4 text-center text-xs text-slate-500 dark:text-slate-400 lg:hidden">Free and open source. Your data stays on this machine.</p>
        </div>
      </main>
    </div>
  );
}
