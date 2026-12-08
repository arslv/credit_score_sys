import { Fragment } from "react";
import { Link } from "react-router-dom";

// «Что сделать дальше» (решение владельца 08.12.2026): полоса шагов над
// «Проверками» — что осталось пройти, чтобы проверить человека до конца, по
// порядку, с кнопкой, которая ведёт к самой проверке. Коротко, без пояснений
// (отзыв 08.12.2026: «слишком много текста»). Шаги считает страница заявки.

export type StepState = "todo" | "wait" | "done";

export type Step = {
  key: string;
  title: string;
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
  void el.offsetWidth; // перезапуск подсветки при повторном нажатии
  el.classList.add("is-flash");
  window.setTimeout(() => el.classList.remove("is-flash"), 1800);
}

export function NextSteps({ steps }: { steps: Step[] }) {
  if (steps.length === 0) return null;
  const done = steps.filter((s) => s.state === "done").length;
  const current = steps.find((s) => s.state === "todo")?.key;
  const allDone = done === steps.length;

  return (
    <section className="nx" aria-labelledby="nx-title" data-testid="next-steps">
      <header className="nx__head">
        <h3 id="nx-title" className="chk__group-title">
          {allDone ? "Всё проверено" : "Что сделать дальше"}
        </h3>
        <span className={`chk__group-stat chk__group-stat--${allDone ? "ok" : "none"}`}>
          {done} из {steps.length}
        </span>
        <span className="nx__bar" aria-hidden="true">
          <span className="nx__bar-fill" style={{ width: `${Math.round((done / steps.length) * 100)}%` }} />
        </span>
      </header>
      <ol className="nx__list">
        {steps.map((step, i) => (
          <Fragment key={step.key}>
            {i > 0 && (
              <li className="nx__sep" aria-hidden="true">
                ›
              </li>
            )}
            <li className={`nx__step nx__step--${step.state}${step.key === current ? " nx__step--current" : ""}`}>
              <span className={`nx__mark nx__mark--${step.state}`} aria-hidden="true">
                {step.state === "done" ? <Check /> : step.state === "wait" ? <Clock /> : i + 1}
              </span>
              <span className="nx__title">{step.title}</span>
              {step.state !== "done" && step.actionLabel && (step.target || step.to) &&
                (step.to ? (
                  <Link className={`btn btn-small${step.key === current ? " btn-primary" : ""}`} to={step.to}>
                    {step.actionLabel}
                  </Link>
                ) : (
                  <button
                    type="button"
                    className={`btn btn-small${step.key === current ? " btn-primary" : ""}`}
                    onClick={() => goTo(step.target!)}
                  >
                    {step.actionLabel}
                  </button>
                ))}
            </li>
          </Fragment>
        ))}
      </ol>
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
