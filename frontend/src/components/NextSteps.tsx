import { Link } from "react-router-dom";

// «Что сделать дальше» (решение владельца 08.12.2026): по заявке — шаги,
// которые осталось пройти, чтобы проверить человека до конца, по порядку и с
// кнопкой, которая ведёт к самой проверке. Пройденные — внизу, приглушённо.
// Шаги считает страница заявки (ApplicationDetail) из того, что уже есть в
// карточке; здесь — только показ и переход.

export type StepState = "todo" | "wait" | "done";

export type Step = {
  key: string;
  title: string;
  hint?: string;
  state: StepState;
  /** id элемента на странице (строка проверки, плитка БКИ) — прокрутить к нему и подсветить. */
  target?: string;
  /** Или переход на другую страницу. */
  to?: string;
  actionLabel?: string;
};

function goTo(id: string) {
  const el = document.getElementById(id);
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("is-flash");
  // Перезапуск анимации подсветки при повторном нажатии.
  void el.offsetWidth;
  el.classList.add("is-flash");
  window.setTimeout(() => el.classList.remove("is-flash"), 1800);
}

export function NextSteps({ steps }: { steps: Step[] }) {
  if (steps.length === 0) return null;
  const open = steps.filter((s) => s.state !== "done");
  const done = steps.filter((s) => s.state === "done");
  const firstTodo = open.find((s) => s.state === "todo")?.key;
  const pct = Math.round((done.length / steps.length) * 100);

  return (
    <section className="chk__group nx chk__area--next" aria-labelledby="nx-title" data-testid="next-steps">
      <header className="chk__group-head">
        <h3 id="nx-title" className="chk__group-title">
          Что сделать дальше
        </h3>
        <span className={`chk__group-stat chk__group-stat--${open.length === 0 ? "ok" : "none"}`}>
          {done.length} из {steps.length}
        </span>
      </header>
      <div className="nx__bar" role="img" aria-label={`Сделано ${done.length} из ${steps.length}`}>
        <span className="nx__bar-fill" style={{ width: `${pct}%` }} />
      </div>

      {open.length === 0 ? (
        <p className="nx__all-done">
          <span className="nx__mark nx__mark--done" aria-hidden="true">
            <Check />
          </span>
          Всё проверено — по заявке больше ничего не нужно.
        </p>
      ) : (
        <ol className="nx__list">
          {open.map((step, i) => (
            <li
              key={step.key}
              className={`nx__step nx__step--${step.state}${step.key === firstTodo ? " nx__step--current" : ""}`}
            >
              <span className={`nx__mark nx__mark--${step.state}`} aria-hidden="true">
                {step.state === "wait" ? <Clock /> : i + 1}
              </span>
              <div className="nx__body">
                <div className="nx__title">{step.title}</div>
                {step.hint && <div className="nx__hint">{step.hint}</div>}
              </div>
              {step.actionLabel && (step.target || step.to) && (
                step.to ? (
                  <Link className={`btn btn-small${step.key === firstTodo ? " btn-primary" : ""} nx__btn`} to={step.to}>
                    {step.actionLabel}
                  </Link>
                ) : (
                  <button
                    type="button"
                    className={`btn btn-small${step.key === firstTodo ? " btn-primary" : ""} nx__btn`}
                    onClick={() => goTo(step.target!)}
                  >
                    {step.actionLabel}
                  </button>
                )
              )}
            </li>
          ))}
        </ol>
      )}

      {open.length > 0 && done.length > 0 && (
        <ul className="nx__done" aria-label="Сделано">
          {done.map((step) => (
            <li key={step.key} className="nx__done-item">
              <span className="nx__mark nx__mark--done nx__mark--small" aria-hidden="true">
                <Check />
              </span>
              {step.title}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Check() {
  return (
    <svg viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3.5 8.5l3 3 6-7" />
    </svg>
  );
}

function Clock() {
  return (
    <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 5v3.2l2 1.3" />
    </svg>
  );
}
