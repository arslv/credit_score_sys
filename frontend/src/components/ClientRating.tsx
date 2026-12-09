import { useState } from "react";
import { useNavigate } from "react-router-dom";
import type { components } from "../api/schema";

type Rating = components["schemas"]["ClientRatingOut"];

function signed(points: number): string {
  return points > 0 ? `+${points}` : points < 0 ? `−${Math.abs(points)}` : "0";
}

function tone(points: number | null | undefined): "up" | "down" | "zero" | "none" {
  if (points == null) return "none";
  return points > 0 ? "up" : points < 0 ? "down" : "zero";
}

// Значение из анкеты CRM — как читается, а не как пришло (08.12.2026):
// лишние пробелы убираем, «ВСЁ ЗАГЛАВНЫМИ» — в обычный регистр (короткие
// слова до 3 букв — аббревиатуры: ИП, ООО, МВД — оставляем, кроме предлогов
// и союзов), первая буква — заглавная.
const SMALL_WORDS = new Set(["в", "во", "на", "с", "со", "и", "по", "за", "от", "до", "из", "у", "к", "ко", "о", "об", "при", "под", "над", "для", "без"]);

function readable(text: string): string {
  let t = text.replace(/\s+/g, " ").replace(/\s+,/g, ",").trim();
  const letters = t.replace(/[^A-Za-zА-Яа-яЁё]/g, "");
  if (letters.length > 3 && letters === letters.toUpperCase()) {
    t = t
      .split(" ")
      .map((w) => {
        const bare = w.replace(/[^A-Za-zА-Яа-яЁё]/g, "");
        return bare.length <= 3 && !SMALL_WORDS.has(bare.toLowerCase()) ? w : w.toLowerCase();
      })
      .join(" ");
  }
  return t.charAt(0).toUpperCase() + t.slice(1);
}

// Сколько плиток видно сразу; остальные — по кнопке. Критериев станет
// больше, когда CRM пришлёт полную скоркарту.
const VISIBLE_ITEMS = 8;

// T23: рейтинг клиента по скоркарте («Рейтинг клиента.docx») — баллы по
// критериям складываются. Сумма и плитка на критерий: название, баллы и что
// учтено. Плитка одна на любой критерий — без шкал и порогов, они у
// критериев разные; правило начисления — в подсказке при наведении.
// Плитки — по силе влияния, без данных — в конце.
// Место работы или район есть, а в правилах их нет (09.12.2026) — плитка
// жёлтая, «Нет в правилах» и кнопка прямо в нужный раздел правил: там
// «Проверка» уже заполнена этим текстом, остаётся выбрать категорию и
// добавить слово. Текст передаём в состоянии перехода, не в адресе (ПД).
export type RatingCheckState = { ratingCheck: { criterion: string; text: string } };

export function ClientRatingPanel({ rating, canEditRules }: { rating: Rating; canEditRules: boolean }) {
  const [showAll, setShowAll] = useState(false);
  const navigate = useNavigate();
  const ordered = [
    ...rating.items.filter((i) => i.points != null).sort((a, b) => Math.abs(b.points!) - Math.abs(a.points!)),
    ...rating.items.filter((i) => i.points == null),
  ];
  const visible = showAll ? ordered : ordered.slice(0, VISIBLE_ITEMS);

  return (
    <section className="cr" id="client-rating" data-testid="client-rating" aria-labelledby="client-rating-title">
      <div className="cr__summary">
        <h2 id="client-rating-title" className="cr__title">
          Рейтинг клиента
        </h2>
        <div className="cr__total">
          <span className={`cr__number cr__number--${tone(rating.total)}`}>
            {rating.total < 0 ? `−${Math.abs(rating.total)}` : rating.total}
          </span>
          <span className="cr__unit">из {rating.max_total}</span>
        </div>
        <RatingScale value={rating.total} max={rating.max_total} tone={tone(rating.total)} />
      </div>

      <div className="cr__items">
        <ul className="cr__grid">
          {visible.map((item) => (
            <li
              key={item.criterion}
              className={`cr-item cr-item--${tone(item.points)}${item.missing_in_rules ? " cr-item--missing" : ""}`}
              title={item.label}
            >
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
              <span className="cr-item__value">
                {(item.points != null || item.missing_in_rules) && item.value != null ? readable(item.value) : "—"}
              </span>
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
              {item.missing_in_rules && (
                <span className="cr-item__missing">
                  <span>Нет в правилах</span>
                  {canEditRules && item.value != null ? (
                    <button
                      type="button"
                      className="cr-item__fix"
                      aria-label={`${item.title}: добавить в правила`}
                      onClick={() =>
                        navigate("/rulesets?tab=rating", {
                          state: { ratingCheck: { criterion: item.criterion, text: item.value! } } satisfies RatingCheckState,
                        })
                      }
                    >
                      Добавить →
                    </button>
                  ) : (
                    <span className="cr-item__fix-note">добавит администратор</span>
                  )}
                </span>
              )}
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

// Итог — сама сумма баллов скоркарты (решение владельца 08.12.2026): «160 из
// 600», без пересчёта в другую шкалу; порог поручителя — в тех же баллах.
// Полоса — от 0 до лучшего возможного; ниже нуля (штрафы за возраст,
// прописку…) — маркер у левого края, красным.
function RatingScale({ value, max, tone: t }: { value: number; max: number; tone: ReturnType<typeof tone> }) {
  const at = max > 0 ? Math.min(100, Math.max(0, (value / max) * 100)) : 0;
  return (
    <div className="cr-scale" aria-label={`Рейтинг ${value} из ${max}`}>
      <div className="cr-scale__track">
        <span className={`cr-scale__fill cr-scale__fill--${t === "down" ? "down" : "up"}`} style={{ left: 0, width: `${at}%` }} />
        <span className={`cr-scale__marker cr-scale__marker--${t}`} style={{ left: `${at}%` }} />
      </div>
      <div className="cr-scale__labels">
        <span>0</span>
        <span title="лучший возможный">{max}</span>
      </div>
      <div className="cr-scale__hint">
        <span>← хуже</span>
        <span>надёжнее →</span>
      </div>
    </div>
  );
}
