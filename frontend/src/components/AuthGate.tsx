import { useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { Activity, AlertTriangle, Eye, EyeOff } from 'lucide-react';
import { ShimmerText, ThinkingStatus } from './sen/ThinkingStatus';

export function AuthGate({ children }: { children: ReactNode }) {
  const [ok, setOk] = useState<boolean | null>(null);
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    fetch('/api/auth/status')
      .then((r) => {
        if (!r.ok) throw new Error('API unavailable');
        return r.json();
      })
      .then((s: { required: boolean; authenticated: boolean }) =>
        setOk(!s.required || s.authenticated),
      )
      .catch(() => {
        setError('Không kết nối được API. Thử lại sau.');
        setOk(false);
      });
  }, []);
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password }),
      });
      if (response.ok) {
        setPassword('');
        setOk(true);
      } else
        setError(
          response.status === 429
            ? 'Thử quá nhiều lần. Đợi một phút.'
            : 'Không đăng nhập được. Kiểm tra mật khẩu.',
        );
    } catch {
      setError('Không kết nối được API. Thử lại sau.');
    } finally {
      setBusy(false);
    }
  }
  if (ok === null) {
    return (
      <main className="auth-screen grid min-h-dvh place-items-center px-4 py-10">
        <div className="sen-border-beam-wrap is-active w-full max-w-sm shadow-md">
          <div className="relative z-10 rounded-[11px] bg-surface-1 p-6">
            <div className="mb-4 flex items-center gap-2 font-display text-2xl text-bull">
              <Activity size={24} aria-hidden="true" />
              <span>
                signal<span className="font-normal text-text-muted">desk</span>
              </span>
            </div>
            <div role="status" aria-live="polite">
              <ThinkingStatus active activeText="Đang kiểm tra phiên đăng nhập…" />
            </div>
          </div>
        </div>
      </main>
    );
  }
  if (ok) return <>{children}</>;
  return (
    <main className="auth-screen grid min-h-dvh place-items-center px-4 py-10">
      <div className={`sen-border-beam-wrap w-full max-w-[380px] ${busy ? 'is-active' : ''}`}>
        <form
          className="auth-card relative z-10 flex w-full min-w-0 flex-col gap-3 rounded-[11px] bg-surface-1 p-5 [&_input]:w-full [&_label]:block"
          onSubmit={submit}
        >
          <div className="auth-brand flex items-center gap-2 font-display text-base font-extrabold tracking-tight text-text-primary">
            <span
              aria-hidden="true"
              className="inline-flex size-7 shrink-0 items-center justify-center rounded-md border border-bull-border bg-bull-bg text-bull"
            >
              <Activity size={16} />
            </span>
            <span>
              signal<span className="brand-light font-medium text-text-muted">desk</span>
            </span>
          </div>
          <h1 className="m-0 font-display text-xl font-bold text-text-primary">Đăng nhập</h1>
          <p className="auth-sub m-0 text-[11px] leading-relaxed text-text-muted">
            Workspace giao dịch nội bộ · nhập mật khẩu ứng dụng.
          </p>
          <div className="flex flex-col gap-1.5">
            <label
              htmlFor="auth-password"
              className="text-[13px] font-semibold text-text-secondary"
            >
              Mật khẩu ứng dụng
            </label>
            <div className="relative flex items-center">
              <input
                id="auth-password"
                type={showPassword ? 'text' : 'password'}
                placeholder="Nhập mật khẩu..."
                className={`min-h-[44px] w-full rounded-lg border bg-surface-2 py-2 pr-12 pl-3 text-base text-text-primary placeholder:text-text-muted focus-visible:border-info focus-visible:outline-none focus-visible:shadow-[0_0_0_3px_rgba(56,189,248,0.22)] ${
                  error ? 'border-bear' : 'border-border-base'
                }`}
                required
                maxLength={256}
                autoComplete="current-password"
                autoFocus
                value={password}
                aria-invalid={!!error || undefined}
                aria-describedby={error ? 'auth-error' : undefined}
                onChange={(e) => setPassword(e.target.value)}
              />
              <button
                type="button"
                aria-label={showPassword ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'}
                aria-pressed={showPassword}
                onClick={() => setShowPassword(!showPassword)}
                className="absolute right-0 top-0 inline-flex h-[44px] w-[44px] items-center justify-center rounded-r-lg text-text-muted hover:text-text-primary"
              >
                {showPassword ? <EyeOff size={16} aria-hidden="true" /> : <Eye size={16} aria-hidden="true" />}
              </button>
            </div>
          </div>
          {error && (
            <p
              id="auth-error"
              role="alert"
              className="auth-error m-0 flex items-start gap-2 rounded-lg border border-bear-border bg-bear-bg px-3 py-2.5 text-xs text-[var(--bear-text)]"
            >
              <AlertTriangle size={15} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>{error}</span>
            </p>
          )}
          <button
            type="submit"
            className="primary inline-flex min-h-[44px] w-full items-center justify-center gap-2 rounded-lg bg-bull px-4 py-2 text-sm font-bold text-[var(--text-inverse)] hover:opacity-95 disabled:opacity-60"
            disabled={busy}
          >
            {busy ? <ShimmerText active>Đang kiểm tra…</ShimmerText> : 'Vào workspace'}
          </button>
        </form>
      </div>
    </main>
  );
}
