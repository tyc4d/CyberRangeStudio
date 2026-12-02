import { useState, type FormEvent } from "react";
import { useAuth } from "../lib/auth";
import { toApiError } from "../lib/api";
import { Notice } from "../components/ui";
import { useT } from "../i18n";

export function LoginPage() {
  const t = useT();
  const { login } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) { setError(t("login.missing")); return; }
    setBusy(true);
    setError(null);
    try {
      await login(username.trim(), password);
    } catch (err) {
      const ae = toApiError(err);
      setError(ae.kind === "auth" ? t("login.bad") : ae.kind === "offline" ? t("login.offline") : t("login.failed"));
      setBusy(false);
    }
  };

  return (
    <div className="page login-page">
      <form className="card login-card" onSubmit={submit} noValidate>
        <h1>{t("login.title")}</h1>
        <p className="muted">{t("login.desc")}</p>
        <label className="field">
          <span>{t("login.username")}</span>
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoFocus disabled={busy} />
        </label>
        <label className="field">
          <span>{t("login.password")}</span>
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" disabled={busy} />
        </label>
        {error && <Notice kind="err">{error}</Notice>}
        <button className="primary" type="submit" disabled={busy}>{busy ? t("login.busy") : t("login.submit")}</button>
      </form>
    </div>
  );
}
