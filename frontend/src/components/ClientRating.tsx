import { useState } from "react";
import type { components } from "../api/schema";

type Rating = components["schemas"]["ClientRatingOut"];

function signed(points: number): string {
  return points > 0 ? `+${points}` : points < 0 ? `−${Math.abs(points)}` : "0";
}

function tone(points: number | null | undefined): "up" | "down" | "zero" | "none" {
  if (points == null) return "none";
  return points > 0 ? "up" : points < 0 ? "down" : "zero";
}

// Сколько плиток видно сразу; остальные — по кнопке. Критериев станет
// больше, когда CRM пришлёт полную скоркарту.
const VISIBLE_ITEMS = 8;

// T23: рейтинг клиента по скоркарте («Рейтинг клиента.docx») — баллы по
// критериям складываются. Сумма и плитка на критерий: название, баллы и что
// учтено. Плитка одна на любой критерий — без шкал и порогов, они у
// критериев разные; правило начисления — в подсказке при наведении.
// Плитки — по силе влияния, без данных — в конце.
export function ClientRatingPanel({ rating }: { rating: Rating }) {
  const [showAll, setShowAll] = useState(false);
  const ordered = [
    ...rating.items.filter((i) => i.points != null).sort((a, b) => Math.abs(b.points!) - Math.abs(a.points!)),
    ...rating.items.filter((i) => i.points == null),
  ];
  const visible = showAll ? ordered : ordered.slice(0, VISIBLE_ITEMS);
  // Шкалу считает сервер (тот же порог «нужен поручитель», 07.12.2026).
  const scaled = rating.scaled;

  return (
    <section className="cr" id="client-rating" data-testid="client-rating" aria-labelledby="client-rating-title">
      <div className="cr__summary">
        <h2 id="client-rating-title" className="cr__title">
          Рейтинг клиента
        </h2>
        <div className="cr__total">
          <span className={`cr__number cr__number--${tone(rating.total)}`} title={`по скоркарте: ${signed(rating.total)}`}>
            {scaled}
          </span>
          <span className="cr__unit">из {RATING_SCALE_MAX}</span>
        </div>
        <RatingScale value={scaled} tone={tone(rating.total)} />
      </div>

      <div className="cr__items">
        <ul className="cr__grid">
          {visible.map((item) => (
            <li key={item.criterion} className={`cr-item cr-item--${tone(item.points)}`} title={item.label}>
              <span className="cr-item__title">{item.title}</span>
              <span className="cr-item__points">
                {item.points == null ? (
                  "нет данных"
                ) : (
                  <>
                    {signed(item.points)} <span className="cr-item__max">из {item.max_points}</span>
                  </>
                )}
              </span>
              <span className="cr-item__value">{item.points != null && item.value != null ? item.value : "—"}</span>
              {/* Сколько набрано из возможного по критерию — полоской. */}
              <span className="cr-item__bar" aria-hidden="true">
                {item.points != null && item.max_points > item.min_points && (
                  <span
                    className="cr-item__bar-fill"
                    style={{
                      width: `${Math.max(4, ((item.points - item.min_points) / (item.max_points - item.min_points)) * 100)}%`,
                    }}
                  />
                )}
              </span>
            </li>
          ))}
        </ul>
        {ordered.length > VISIBLE_ITEMS && (
          <button type="button" className="link-button" aria-expanded={showAll} onClick={() => setShowAll((v) => !v)}>
            {showAll ? "Свернуть" : `Ещё ${ordered.length - VISIBLE_ITEMS}`}
          </button>
        )}
      </div>
    </section>
  );
}

// Итог — по шкале 0–1000 (решение владельца 06–07.12.2026): доля от лучшего
// возможного по скоркарте. 0 баллов и меньше (штрафы за возраст, прописку…)
// — 0, максимум скоркарты — 1000. Не от худшего возможного: штрафы редкие и
// глубокие (до −850), и обычный клиент оказывался под 800. Считает сервер
// (app/engine/client_rating.py::scaled_total) — по нему же порог поручителя.
export const RATING_SCALE_MAX = 1000;

function RatingScale({ value, tone: t }: { value: number; tone: ReturnType<typeof tone> }) {
  const at = (value / RATING_SCALE_MAX) * 100;
  return (
    <div className="cr-scale" aria-label={`Рейтинг ${value} из ${RATING_SCALE_MAX}`}>
      <div className="cr-scale__track">
        <span className={`cr-scale__fill cr-scale__fill--${t === "down" ? "down" : "up"}`} style={{ left: 0, width: `${at}%` }} />
        <span className={`cr-scale__marker cr-scale__marker--${t}`} style={{ left: `${at}%` }} />
      </div>
      <div className="cr-scale__labels">
        <span title="худший возможный">0</span>
        <span title="лучший возможный">{RATING_SCALE_MAX}</span>
      </div>
      <div className="cr-scale__hint">
        <span>← хуже</span>
        <span>надёжнее →</span>
      </div>
    </div>
  );
}
