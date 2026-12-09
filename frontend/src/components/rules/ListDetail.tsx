// «Список + карточка» для категорий работы и групп прописки (09.12.2026).
// Слева — все группы одной колонкой: номер (порядок проверки), название,
// баллы и сколько в группе слов; внизу — «Добавить». Справа — выбранная
// группа целиком (выше/ниже, удалить) и «Проверка»: вводите место работы
// или адрес — видно, какая группа сработает. Сверху — поиск по словам.
// Плитки в две колонки на длинных списках мест читались плохо: метки
// переносились в узкие столбцы, группы было не сравнить.
import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { matchKey, useReportInvalid } from "./fields";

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

// Как на сервере (engine/client_rating.py: _words, _contains_phrase):
// регистр, ё/е, знаки — не важны; prefix — слово совпадает началом.
function words(text: string): string[] {
  return matchKey(text).split(" ").filter(Boolean);
}

export function containsPhrase(text: string, phrase: string, prefix: boolean): boolean {
  const haystack = words(text);
  const target = words(phrase);
  if (target.length === 0) return false;
  for (let start = 0; start + target.length <= haystack.length; start += 1) {
    if (target.every((t, k) => (prefix ? haystack[start + k]!.startsWith(t) : haystack[start + k] === t))) return true;
  }
  return false;
}

export function ListDetail({
  label,
  items,
  kind,
  kindAccusative,
  wordForms,
  searchPlaceholder,
  addLabel,
  requireWords = false,
  prefixMatch,
  testLabel,
  testPlaceholder,
  noMatch,
  initialSample,
  onAdd,
  onRemove,
  onMove,
  renderDetail,
}: {
  /** Для доступного имени списка: «Категории работы». */
  label: string;
  items: ListDetailItem[];
  /** «Категория» / «Группа» — для подписей и кнопок. */
  kind: string;
  /** «категорию» / «группу» — для «Удалить …». */
  kindAccusative: string;
  wordForms: [string, string, string];
  searchPlaceholder: string;
  addLabel: string;
  /** Группа без слов — ошибка (у прописки места обязательны). */
  requireWords?: boolean;
  /** Работа — по началу слова, прописка — целым словом. */
  prefixMatch: boolean;
  testLabel: string;
  testPlaceholder: string;
  /** Что получит клиент, если ни одна группа не подошла. */
  noMatch: string;
  /** Пришли из карточки заявки («Нет в правилах») — текст в «Проверку». */
  initialSample?: string;
  onAdd: () => void;
  onRemove: (index: number) => void;
  onMove: (index: number, delta: -1 | 1) => void;
  /** Карточка выбранной группы; query — что ищут (для подсветки слов). */
  renderDetail: (index: number, query: string) => ReactNode;
}) {
  const [selected, setSelected] = useState(0);
  const [query, setQuery] = useState("");
  const [sample, setSample] = useState(initialSample ?? "");
  const rootRef = useRef<HTMLDivElement>(null);
  const testRef = useRef<HTMLDivElement>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const listId = useId();
  const key = matchKey(query);
  const hits = key ? items.map((item) => item.words.filter((w) => matchKey(w).includes(key)).length) : null;
  const found = hits ? hits.filter((n) => n > 0).length : 0;
  const current = Math.min(selected, Math.max(items.length - 1, 0));
  const lower = kind.toLowerCase();

  useReportInvalid(requireWords && items.some((item) => item.words.length === 0));

  // Ищут слово — сразу открываем первую группу, где оно есть.
  useEffect(() => {
    if (!hits) return;
    const first = hits.findIndex((n) => n > 0);
    if (first >= 0) setSelected(first);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  useEffect(() => setConfirmRemove(false), [current, items.length]);

  // Из карточки: показываем раздел и подсвечиваем «Проверку».
  useEffect(() => {
    if (!initialSample) return;
    rootRef.current?.closest(".re-group")?.scrollIntoView({ block: "start" });
    testRef.current?.classList.add("re-ld__test--from-card");
  }, [initialSample]);

  // Проверка: первая подошедшая группа сверху, как на сервере.
  let tested: { index: number; word: string } | null = null;
  if (words(sample).length > 0) {
    for (let i = 0; i < items.length && !tested; i += 1) {
      const word = items[i]!.words.find((w) => containsPhrase(sample, w, prefixMatch));
      if (word !== undefined) tested = { index: i, word };
    }
  }

  function select(index: number) {
    setSelected(index);
    document.getElementById(`${listId}-${index}`)?.focus();
  }

  function onListKey(e: KeyboardEvent, index: number) {
    const delta = e.key === "ArrowDown" ? 1 : e.key === "ArrowUp" ? -1 : 0;
    if (!delta) return;
    e.preventDefault();
    select((index + delta + items.length) % items.length);
  }

  function move(delta: -1 | 1) {
    onMove(current, delta);
    setSelected(current + delta);
  }

  function add() {
    onAdd();
    setQuery("");
    setSelected(items.length);
  }

  const addButton = (
    <button type="button" className="re-ld__add" onClick={add}>
      + {addLabel}
    </button>
  );

  if (items.length === 0) {
    return (
      <div className="re-ld">
        <p className="re-missing">Пока пусто.</p>
        {addButton}
      </div>
    );
  }

  const item = items[current]!;

  return (
    <div className="re-ld" ref={rootRef}>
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
            {found === 0
              ? "Нигде нет — добавьте в нужную группу"
              : `Есть в ${found} ${plural(found, ["группе", "группах", "группах"])}`}
          </span>
        )}
      </div>
      <div className="re-ld__body">
        <div className="re-ld__side">
          <ol className="re-ld__list" aria-label={label}>
            {items.map((it, i) => {
              const dim = hits !== null && hits[i] === 0;
              const empty = requireWords && it.words.length === 0;
              return (
                <li key={i}>
                  <button
                    type="button"
                    id={`${listId}-${i}`}
                    className={`re-ld__item ${it.tone}${dim ? " re-ld__item--dim" : ""}`}
                    aria-current={i === current ? "true" : undefined}
                    tabIndex={i === current ? 0 : -1}
                    onClick={() => setSelected(i)}
                    onKeyDown={(e) => onListKey(e, i)}
                  >
                    <span className="re-ld__n">{i + 1}</span>
                    <span className="re-ld__text">
                      <span className="re-ld__title">{it.title || "Без названия"}</span>
                      <span className={empty ? "re-ld__meta re-ld__meta--bad" : "re-ld__meta"}>
                        {hits && hits[i]! > 0
                          ? `найдено: ${hits[i]}`
                          : empty
                            ? `пусто — добавьте ${wordForms[0]}`
                            : `${it.words.length} ${plural(it.words.length, wordForms)}`}
                      </span>
                    </span>
                    <span className="re-ld__value">{it.value}</span>
                  </button>
                </li>
              );
            })}
          </ol>
          {addButton}
        </div>

        <div className="re-ld__main">
          <div className={`re-ld__detail ${item.tone}`}>
            {renderDetail(current, query)}
            <div className="re-ld__tools">
              <button
                type="button"
                className="btn btn-small"
                disabled={current === 0}
                onClick={() => move(-1)}
                aria-label={`${kind} ${current + 1}: выше`}
              >
                ↑ Выше
              </button>
              <button
                type="button"
                className="btn btn-small"
                disabled={current === items.length - 1}
                onClick={() => move(1)}
                aria-label={`${kind} ${current + 1}: ниже`}
              >
                ↓ Ниже
              </button>
              <span className="re-ld__tools-gap" />
              {confirmRemove ? (
                <span className="re-ld__confirm">
                  <span>Удалить «{item.title || "без названия"}»?</span>
                  <button
                    type="button"
                    className="btn btn-small btn-danger"
                    onClick={() => {
                      onRemove(current);
                      setSelected(Math.max(current - 1, 0));
                    }}
                  >
                    Удалить
                  </button>
                  <button type="button" className="btn btn-small" onClick={() => setConfirmRemove(false)}>
                    Отмена
                  </button>
                </span>
              ) : (
                <button type="button" className="btn btn-small re-ld__remove" onClick={() => setConfirmRemove(true)}>
                  Удалить {kindAccusative}
                </button>
              )}
            </div>
          </div>

          <div className="re-ld__test" ref={testRef}>
            <p className="re-ld__label">Проверка</p>
            <input
              type="text"
              value={sample}
              onChange={(e) => setSample(e.target.value)}
              placeholder={testPlaceholder}
              aria-label={testLabel}
            />
            {words(sample).length > 0 && (
              <p className="re-ld__result" role="status">
                {tested ? (
                  <>
                    Сработает{" "}
                    <button type="button" className="re-ld__jump" onClick={() => select(tested!.index)}>
                      {lower} {tested.index + 1} «{items[tested.index]!.title}»
                    </button>
                    : {items[tested.index]!.value} по слову «{tested.word}».
                  </>
                ) : (
                  noMatch
                )}
              </p>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
