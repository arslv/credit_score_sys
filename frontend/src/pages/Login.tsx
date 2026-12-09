import { useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { Icon } from "../components/icons";
import { useAuth } from "../auth/AuthProvider";
import { LogoMark } from "../components/Logo";
import { ErrorState } from "../components/ui";

const ERROR_ID = "login-error";

// Экран входа в закрытую систему: всегда тёмный, независимо от темы
// приложения. По центру знак и форма. Тени, радиусы, анимации и контраст —
// по правилам better-ui / better-motion / better-colors (jakubkrehel/skills),
// см. стили `.login` в index.css.
export function LoginPage() {
  const { employee, login } = useAuth();
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  if (employee) {
    const from = (location.state as { from?: string } | null)?.from ?? "/applications";
    return <Navigate to={from} replace />;
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setSubmitting(true);
    setError(null);
    const result = await login(email, password);
    setSubmitting(false);
    if (!result.ok) setError(result.error);
  }

  const invalid = error !== null;

  return (
    <main className="login">
      <div className="login__stage">
        <div className="login__brand login__enter">
          <LogoMark size={40} />
          <span className="login__wordmark">
            DIALOG <span>Scoring</span>
          </span>
        </div>

        <form className="login__card login__enter" onSubmit={handleSubmit}>
          <h1>Вход</h1>
          <p className="login__subtitle">Только для сотрудников.</p>

          <label className="login__field">
            <span className="login__label">Email</span>
            <span className="login__input">
              <Icon name="EnvelopeSimple" weight="regular" size={18} />
              <input
                type="email"
                name="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                autoFocus
                autoComplete="username"
                spellCheck={false}
                placeholder="name@company.ru"
                aria-invalid={invalid || undefined}
                aria-describedby={invalid ? ERROR_ID : undefined}
              />
            </span>
          </label>

          <label className="login__field">
            <span className="login__label">Пароль</span>
            <span className="login__input">
              <Icon name="LockSimple" weight="regular" size={18} />
              <input
                type={showPassword ? "text" : "password"}
                name="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                autoComplete="current-password"
                aria-invalid={invalid || undefined}
                aria-describedby={invalid ? ERROR_ID : undefined}
              />
              <button
                type="button"
                className="login__reveal"
                // Без слова «пароль» в подписи: getByLabel("Пароль") в тестах
                // должен находить ровно одно поле.
                aria-label={showPassword ? "Скрыть символы" : "Показать символы"}
                onClick={() => setShowPassword((v) => !v)}
              >
                {showPassword ? (
                  <Icon name="EyeSlash" weight="regular" size={18} />
                ) : (
                  <Icon name="Eye" weight="regular" size={18} />
                )}
              </button>
            </span>
          </label>

          {error && (
            <div id={ERROR_ID} className="login__error">
              <ErrorState message={error} />
            </div>
          )}

          <button type="submit" disabled={submitting} className="login__submit">
            {submitting ? "Входим…" : "Войти"}
          </button>
        </form>

        <p className="login__foot login__enter">
          <Icon name="ShieldCheck" weight="duotone" size={16} />
          Доступ по ролям. Действия записываются в журнал.
        </p>
      </div>
    </main>
  );
}
