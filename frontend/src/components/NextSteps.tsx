import type { ReactNode } from "react";
import { Link } from "react-router-dom";

// «Что сделать дальше» (решение владельца 08.12.2026): над «Проверками» —
// крупно одно следующее действие с кнопкой, под ним все шаги до конца
// проверки чек-листом (пройдено / сейчас / впереди; любой шаг — переход к
// своей проверке). Шаги считает страница заявки.

export type StepState = "todo" | "wait" | "done";

export type Step = {
  key: string;
  /** Коротко — для чек-листа («ФССП»). */
  title: string;
  /** Действием — для крупной строки «Следующий шаг» («Проверить ФССП»). */
  cta?: string;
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

function StepLink({ step, className, children }: { step: Step; className: string; children: ReactNode }) {
  if (step.to) {
    return (
      <Link className={className} to={step.to}>
        {children}
      </Link>
    );
  }
  if (step.target) {
    return (
      <button type="button" className={className} onClick={() => goTo(step.target!)}>
        {children}
      </button>
    );
  }
  return <span className={className}>{children}</span>;
}

export function NextSteps({ steps }: { steps: Step[] }) {
  if (steps.length === 0) return null;
  const done = steps.filter((s) => s.state === "done").length;
  const next = steps.find((s) => s.state === "todo") ?? steps.find((s) => s.state === "wait");
  const allDone = next === undefined;

  return (
    <section className={`nx nx--${allDone ? "done" : next.state}`} aria-labelledby="nx-title" data-testid="next-steps">
      <div className="nx__hero">
        <span className="nx__icon" aria-hidden="true">
          {allDone ? <Check size={20} /> : next.state === "wait" ? <Clock size={20} /> : steps.indexOf(next) + 1}
        </span>
        <div className="nx__text">
          <span className="nx__eyebrow">
            {allDone ? "Проверка завершена" : next.state === "wait" ? "Ждём ответ" : "Следующий шаг"}
            <span className="nx__progress">
              готово {done} из {steps.length}
            </span>
          </span>
          <h3 id="nx-title" className="nx__headline">
            {allDone ? "Всё проверено" : (next.cta ?? next.title)}
          </h3>
        </div>
        {!allDone && next.state === "todo" && next.actionLabel && (next.target || next.to) && (
          <StepLink step={next} className="btn btn-primary nx__cta">
            {next.actionLabel}
            <Arrow />
          </StepLink>
        )}
      </div>

      <ol className="nx__list" aria-label="Все шаги">
        {steps.map((step) => (
          <li key={step.key}>
            <StepLink
              step={step}
              className={`nx__chip nx__chip--${step.state}${step.key === next?.key ? " nx__chip--next" : ""}`}
            >
              <span className="nx__chip-mark" aria-hidden="true">
                {step.state === "done" ? <Check size={11} /> : step.state === "wait" ? <Clock size={11} /> : null}
              </span>
              {step.title}
            </StepLink>
          </li>
        ))}
      </ol>
    </section>
  );
}

function Check({ size }: { size: number }) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3.5 8.5l3 3 6-7" />
    </svg>
  );
}

function Clock({ size }: { size: number }) {
  return (
    <svg viewBox="0 0 16 16" width={size} height={size} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
      <circle cx="8" cy="8" r="5.5" />
      <path d="M8 5v3.2l2 1.3" />
    </svg>
  );
}

function Arrow() {
  return (
    <svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M3 8h10M9 4l4 4-4 4" />
    </svg>
  );
}
