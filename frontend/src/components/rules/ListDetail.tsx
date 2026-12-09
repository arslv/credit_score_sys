// «Список + карточка» для категорий работы и групп прописки (09.12.2026).
// Слева — все группы одной колонкой: номер (порядок проверки), название,
// баллы и сколько в группе слов; справа — выбранная группа целиком. Сверху —
// поиск по словам: показывает, в какой группе слово, и подсвечивает его.
// Плитки в две колонки на длинных списках мест читались плохо: метки
// переносились в узкие столбцы, группы было не сравнить.
import { useEffect, useId, useState, type KeyboardEvent, type ReactNode } from "react";
import { matchKey } from "./fields";

export type ListDetailItem = {
  title: string;
  /** Баллы или пометка вместо них («отказ»). */
  value: ReactNode;
  /** Цвет полоски: re-tone--hi / --mid / --zero / --neg. */
  tone: string;
  words: string[];
};

export function plural(n: number, forms: [string, string, string]): string {
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return forms[0];
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return forms[1];
  return forms[2];
}

export function ListDetail({
  label,
  items,
  wordForms,
  searchPlaceholder,
  renderDetail,
}: {
  /** Для доступного имени списка: «Категории работы». */
  label: string;
  items: ListDetailItem[];
  wordForms: [string, string, string];
  searchPlaceholder: string;
  /** Карточка выбранной группы; query — что ищут (для подсветки слов). */
  renderDetail: (index: number, query: string) => ReactNode;
}) {
  const [selected, setSelected] = useState(0);
  const [query, setQuery] = useState("");
  const listId = useId();
  const key = matchKey(query);
  const hits = key ? items.map((item) => item.words.filter((w) => matchKey(w).includes(key)).length) : null;
  const found = hits ? hits.filter((n) => n > 0).length : 0;
  const current = Math.min(selected, Math.max(items.length - 1, 0));

  // Ищут слово — сразу открываем первую группу, где оно есть.
  useEffect(() => {
    if (!hits) return;
    const first = hits.findIndex((n) => n > 0);
    if (first >= 0) setSelected(first);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  function onListKey(e: KeyboardEvent, index: number) {
    const delta = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
    if (!delta) return;
    e.preventDefault();
    const next = (index + delta + items.length) % items.length;
    setSelected(next);
    document.getElementById(`${listId}-${next}`)?.focus();
  }

  if (items.length === 0) return <p className="re-missing">Групп нет. Добавить их может разработчик.</p>;

  return (
    <div className="re-ld">
      <div className="re-ld__search">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={searchPlaceholder}
          aria-label={`${label}: поиск`}
        />
        {key && (
          <span className="re-ld__found" role="status">
            {found === 0 ? "Нигде нет — добавьте в нужную группу" : `Есть в ${found} ${plural(found, ["группе", "группах", "группах"])}`}
          </span>
        )}
      </div>
      <div className="re-ld__body">
        <ol className="re-ld__list" aria-label={label}>
          {items.map((item, i) => {
            const dim = hits !== null && hits[i] === 0;
            return (
              <li key={i}>
                <button
                  type="button"
                  id={`${listId}-${i}`}
                  className={`re-ld__item ${item.tone}${dim ? " re-ld__item--dim" : ""}`}
                  aria-current={i === current ? "true" : undefined}
                  tabIndex={i === current ? 0 : -1}
                  onClick={() => setSelected(i)}
                  onKeyDown={(e) => onListKey(e, i)}
                >
                  <span className="re-ld__n">{i + 1}</span>
                  <span className="re-ld__text">
                    <span className="re-ld__title">{item.title}</span>
                    <span className="re-ld__meta">
                      {hits && hits[i] > 0
                        ? `найдено: ${hits[i]}`
                        : `${item.words.length} ${plural(item.words.length, wordForms)}`}
                    </span>
                  </span>
                  <span className="re-ld__value">{item.value}</span>
                </button>
              </li>
            );
          })}
        </ol>
        <div className={`re-ld__detail ${items[current]!.tone}`}>{renderDetail(current, query)}</div>
      </div>
    </div>
  );
}
