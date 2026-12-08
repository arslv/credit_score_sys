import { Link } from "react-router-dom";

// «Что сделать дальше» (решение владельца 08.12.2026): шаги над «Проверками»
// — что осталось пройти, чтобы проверить человека до конца. Степпер: кружок
// и линия между шагами, под названием — состояние в одно-два слова, у
// невыполненных — кнопка к самой проверке. Текущий шаг (первый невыполненный)
// выделен, кнопка у него главная. Шаги считает страница заявки.

export type StepState = "todo" | "wait" | "done";

export type Step = {
  key: string;
  title: string;
  state: StepState;
  /** Состояние словами («Не проверено», «Ждём ответ»). По умолчанию — по state. */
  status?: string;
  /** id элемента на странице (строка проверки, плитка БКИ) — прокрутить к нему и подсветить. */
  target?: string;
  /** Или переход на другую страницу. */
  to?: string;
  actionLabel?: string;
};

const DEFAULT_STATUS: Record<StepState, string> = {
  todo: "Не проверено",
  wait: "Ждём ответ",
  done: "Готово",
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
  const left = steps.length - done;
  const current = steps.find((s) => s.state === "todo")?.key;
  const allDone = left === 0;

  return (
    <section className={`nx${allDone ? " nx--done" : ""}`} aria-labelledby="nx-title" data-testid="next-steps">
      <header className="nx__head">
        <h3 id="nx-title" className="nx__heading">
          {allDone ? "Всё проверено" : "Что сделать дальше"}
        </h3>
        <span className="nx__count">
          {allDone ? `${steps.length} из ${steps.length}` : `осталось ${left} из ${steps.length}`}
        </span>
        <span className="nx__bar" aria-hidden="true">
          <span className="nx__bar-fill" style={{ width: `${Math.round((done / steps.length) * 100)}%` }} />
        </span>
      </header>
      <ol className="nx__list" style={{ gridTemplateColumns: `repeat(${steps.length}, minmax(0, 1fr))` }}>
        {steps.map((step, i) => {
          const isCurrent = step.key === current;
          const next = steps[i + 1];
          return (
            <li
              key={step.key}
              className={`nx__step nx__step--${step.state}${isCurrent ? " nx__step--current" : ""}`}
              aria-current={isCurrent ? "step" : undefined}
            >
              <div className="nx__rail">
                <span className="nx__mark" aria-hidden="true">
                  {step.state === "done" ? <Check /> : step.state === "wait" ? <Clock /> : i + 1}
                </span>
                {next && <span className={`nx__line${step.state === "done" ? " nx__line--done" : ""}`} aria-hidden="true" />}
              </div>
              <div className="nx__body">
                <span className="nx__title">{step.title}</span>
                <span className="nx__status">{step.status ?? DEFAULT_STATUS[step.state]}</span>
                {step.state !== "done" && step.actionLabel && (step.target || step.to) && (
                  <span className="nx__action">
                    {step.to ? (
                      <Link className={`btn btn-small${isCurrent ? " btn-primary" : ""}`} to={step.to}>
                        {step.actionLabel}
                      </Link>
                    ) : (
                      <button
                        type="button"
                        className={`btn btn-small${isCurrent ? " btn-primary" : ""}`}
                        onClick={() => goTo(step.target!)}
                      >
                        {step.actionLabel}
                      </button>
                    )}
                  </span>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function Check() {
  return (
    <svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3.5 8.5l3 3 6-7" />
    </svg>
  );
}

function Clock() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 5v3.2l2 1.3" />
    </svg>
  );
}
