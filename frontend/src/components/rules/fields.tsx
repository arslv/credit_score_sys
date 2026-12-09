// Поля визуального редактора правил (09.12.2026): число с единицей, переключатель,
// текст и список слов-меток. Каждое поле правит одно значение конфига через
// onCommit; неверный ввод остаётся в поле с подсказкой и в конфиг не уходит —
// а форма знает, что есть ошибки (InvalidContext), и не даёт проверить
// и опубликовать правила.
import {
  createContext,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";

/** Регистрирует поле с ошибкой ввода: пока такие есть — публиковать нельзя. */
export const InvalidContext = createContext<(id: string, invalid: boolean) => void>(() => {});

export function useReportInvalid(invalid: boolean) {
  const id = useId();
  const report = useContext(InvalidContext);
  useEffect(() => {
    report(id, invalid);
    return () => report(id, false);
  }, [id, invalid, report]);
}

export interface NumberSpec {
  unit?: string;
  /** В конфиге доля (0.6), на экране проценты (60). */
  percent?: boolean;
  min?: number;
  max?: number;
  integer?: boolean;
}

const numberFormat = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2, useGrouping: true });

function toShown(value: unknown, spec: NumberSpec): number | null {
  if (value === null || value === undefined || value === "") return null;
  const n = Number(value);
  if (Number.isNaN(n)) return null;
  return spec.percent ? Math.round(n * 100 * 100) / 100 : n;
}

function formatShown(value: unknown, spec: NumberSpec): string {
  const shown = toShown(value, spec);
  if (shown === null) return "";
  // Группы разрядов только у больших сумм: «5 000 000», а не «2 026».
  return Math.abs(shown) >= 10000 ? numberFormat.format(shown) : String(shown).replace(".", ",");
}

/** Разбор ввода: пробелы между разрядами, запятая вместо точки, минус любого вида. */
function parseShown(text: string): number | null {
  const normalized = text.replace(/[\s  ]/g, "").replace(",", ".").replace(/^[−–]/, "-");
  if (normalized === "" || normalized === "-") return null;
  const n = Number(normalized);
  return Number.isNaN(n) ? null : n;
}

function checkNumber(text: string, spec: NumberSpec): { value: number | null; error: string | null } {
  const n = parseShown(text);
  if (n === null) return { value: null, error: "Введите число" };
  if (spec.integer && !Number.isInteger(n)) return { value: null, error: "Введите целое число" };
  if (spec.min !== undefined && n < spec.min) return { value: null, error: `Не меньше ${numberFormat.format(spec.min)}` };
  if (spec.max !== undefined && n > spec.max) return { value: null, error: `Не больше ${numberFormat.format(spec.max)}` };
  return { value: n, error: null };
}

/**
 * Переключатель: срабатывает только от нажатия на сам ползунок (замечание
 * владельца 09.12.2026: раньше переключало и нажатие на подпись «Да»).
 */
export function Switch({
  checked,
  onChange,
  label,
  labelledBy,
  describedBy,
}: {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label?: string;
  labelledBy?: string;
  describedBy?: string;
}) {
  return (
    <span className="rf-switch">
      <span className="rf-switch__control">
        <input
          type="checkbox"
          role="switch"
          checked={checked}
          aria-label={label}
          aria-labelledby={labelledBy}
          aria-describedby={describedBy}
          onChange={(e) => onChange(e.target.checked)}
        />
        <span className="rf-switch__track" aria-hidden="true" />
      </span>
      <span className="rf-switch__text" aria-hidden="true">
        {checked ? "Да" : "Нет"}
      </span>
    </span>
  );
}

/** Поле числа с единицей. Пустое или неверное значение не попадает в конфиг. */
export function NumberInput({
  value,
  onCommit,
  label,
  spec = {},
  error: outerError,
  id,
  width,
}: {
  value: unknown;
  onCommit: (value: number) => void;
  /** Доступное имя поля, если рядом нет <label for>. */
  label?: string;
  spec?: NumberSpec;
  /** Ошибка из сравнения с другими полями (отказ ниже одобрения и т. п.). */
  error?: string | null;
  id?: string;
  width?: number;
}) {
  const [text, setText] = useState(() => formatShown(value, spec));
  // Конфиг поменялся снаружи (YAML, откат) — показываем новое значение, если
  // оно отличается от того, что сейчас набрано в поле.
  useEffect(() => {
    const typed = parseShown(text);
    const shown = toShown(value, spec);
    if (typed !== shown) setText(formatShown(value, spec));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);

  const own = checkNumber(text, spec).error;
  const error = own ?? outerError ?? null;
  useReportInvalid(Boolean(error));
  const errorId = useId();

  return (
    <span className="rf-num-wrap">
      <span className={error ? "rf-num rf-num--error" : "rf-num"} style={width ? { width } : undefined}>
        <input
          id={id}
          type="text"
          inputMode="decimal"
          value={text}
          aria-label={label}
          aria-invalid={error ? true : undefined}
          aria-describedby={error ? errorId : undefined}
          onChange={(e) => {
            setText(e.target.value);
            const checked = checkNumber(e.target.value, spec);
            if (checked.value !== null) onCommit(spec.percent ? checked.value / 100 : checked.value);
          }}
          onBlur={() => {
            if (!checkNumber(text, spec).error) setText(formatShown(value, spec));
          }}
        />
        {spec.unit && <span className="rf-num__unit">{spec.unit}</span>}
      </span>
      {error && (
        <span id={errorId} className="rf-error">
          {error}
        </span>
      )}
    </span>
  );
}

/** Строка настройки: название и пояснение слева, поле справа. */
export function FieldRow({
  label,
  hint,
  htmlFor,
  children,
}: {
  label: ReactNode;
  hint?: ReactNode;
  htmlFor?: string;
  children: ReactNode;
}) {
  return (
    <div className="rf-row">
      <div className="rf-row__text">
        {htmlFor ? (
          <label htmlFor={htmlFor} className="rf-row__label">
            {label}
          </label>
        ) : (
          <span className="rf-row__label">{label}</span>
        )}
        {hint && <span className="rf-row__hint">{hint}</span>}
      </div>
      <div className="rf-row__control">{children}</div>
    </div>
  );
}

/** Число в строке настройки — самый частый случай. */
export function NumberRow({
  label,
  hint,
  value,
  onCommit,
  spec,
  error,
}: {
  label: string;
  hint?: ReactNode;
  value: unknown;
  onCommit: (value: number) => void;
  spec?: NumberSpec;
  error?: string | null;
}) {
  const id = useId();
  return (
    <FieldRow label={label} hint={hint} htmlFor={id}>
      <NumberInput id={id} value={value} onCommit={onCommit} spec={spec} error={error} />
    </FieldRow>
  );
}

/** Переключатель «включено / выключено». Подпись описывает включённое состояние. */
export function ToggleRow({
  label,
  hint,
  checked,
  onChange,
}: {
  label: string;
  hint?: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const labelId = useId();
  const hintId = useId();
  return (
    <div className="rf-row rf-row--toggle">
      <div className="rf-row__text">
        <span id={labelId} className="rf-row__label">
          {label}
        </span>
        {hint && (
          <span id={hintId} className="rf-row__hint">
            {hint}
          </span>
        )}
      </div>
      <div className="rf-row__control">
        <Switch
          checked={checked}
          onChange={onChange}
          labelledBy={labelId}
          describedBy={hint ? hintId : undefined}
        />
      </div>
    </div>
  );
}

/** Короткий текст (название группы или категории). Пустым быть не может. */
export function TextInput({
  value,
  onCommit,
  label,
  className,
  multiline = false,
}: {
  value: string;
  onCommit: (value: string) => void;
  label: string;
  className?: string;
  /** Длинное название переносится на новые строки, а не обрезается. Enter — закончить ввод. */
  multiline?: boolean;
}) {
  const [text, setText] = useState(value);
  const areaRef = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (text.trim() !== value) setText(value);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value]);
  // Высота по тексту: поле растёт вместе с названием.
  useLayoutEffect(() => {
    const el = areaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${el.scrollHeight}px`;
  }, [text]);
  const error = text.trim() === "" ? "Заполните название" : null;
  useReportInvalid(Boolean(error));
  const errorId = useId();
  const common = {
    className: ["rf-text", multiline ? "rf-text--multiline" : "", error ? "rf-text--error" : "", className ?? ""]
      .filter(Boolean)
      .join(" "),
    value: text,
    "aria-label": label,
    "aria-invalid": error ? true : undefined,
    "aria-describedby": error ? errorId : undefined,
    onChange: (e: ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => {
      const next = e.target.value.replace(/\s*\n\s*/g, " ");
      setText(next);
      if (next.trim()) onCommit(next.trim());
    },
  };
  return (
    <span className="rf-num-wrap">
      {multiline ? (
        <textarea
          ref={areaRef}
          rows={1}
          {...common}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              e.currentTarget.blur();
            }
          }}
        />
      ) : (
        <input type="text" {...common} />
      )}
      {error && (
        <span id={errorId} className="rf-error">
          {error}
        </span>
      )}
    </span>
  );
}

/**
 * Список слов-меток: ключевые слова работы, места прописки, слова ФССП.
 * Добавить — ввести и нажать Enter (или запятую); убрать — крестик на метке.
 * Слова хранятся строчными: сравнение в движке без учёта регистра.
 */
/** Как сервер сравнивает слова правил с текстом заявки (client_rating._words,
 *  fssp._normalize): регистр, ё/е, точки, дефисы и лишние пробелы не важны. */
export function matchKey(word: string): string {
  return word
    .toLowerCase()
    .replace(/ё/g, "е")
    .replace(/[^0-9a-zа-я]+/g, " ")
    .trim();
}

export function TagList({
  values,
  onChange,
  label,
  required = false,
  placeholder = "Добавить слово",
  highlight = "",
}: {
  values: string[];
  onChange: (values: string[]) => void;
  /** О чём список — для подписей кнопок и поля («место», «слово»). */
  label: string;
  /** Список не может быть пустым (схема правил). */
  required?: boolean;
  placeholder?: string;
  /** Что ищут — подходящие метки подсвечиваются. */
  highlight?: string;
}) {
  const [draft, setDraft] = useState("");
  const highlightKey = matchKey(highlight);
  const [note, setNote] = useState<string | null>(null);
  const noteId = useId();

  function add(raw: string) {
    const words = raw
      .split(",")
      .map((w) => w.trim().toLowerCase().replace(/\s+/g, " "))
      .filter(Boolean);
    if (words.length === 0) return;
    if (words.every((w) => !matchKey(w))) {
      setNote("Нужны буквы или цифры");
      return;
    }
    // Повтор ищем так же, как сервер сравнивает слова: «Заём» и «заем» — одно и то же.
    const known = new Set(values.map(matchKey));
    const fresh: string[] = [];
    for (const w of words) {
      const key = matchKey(w);
      if (key && !known.has(key)) {
        known.add(key);
        fresh.push(w);
      }
    }
    if (fresh.length === 0) {
      setNote(`«${words[0]}» уже есть в списке`);
    } else {
      onChange([...values, ...fresh]);
      setNote(null);
    }
    setDraft("");
  }

  function onKeyDown(e: KeyboardEvent<HTMLInputElement>) {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      add(draft);
    } else if (e.key === "Backspace" && draft === "" && values.length > 0 && !(required && values.length === 1)) {
      onChange(values.slice(0, -1));
    }
  }

  return (
    <div className="rf-tags">
      <ul className="rf-tags__list" aria-label={label}>
        {values.map((word) => {
          const last = required && values.length === 1;
          return (
            <li
              key={word}
              className={highlightKey && matchKey(word).includes(highlightKey) ? "rf-tag rf-tag--hit" : "rf-tag"}
            >
              <span>{word}</span>
              <button
                type="button"
                className="rf-tag__remove"
                aria-label={`Убрать «${word}»`}
                title={last ? "Последнее слово убрать нельзя — список не может быть пустым" : undefined}
                disabled={last}
                onClick={() => onChange(values.filter((v) => v !== word))}
              >
                ×
              </button>
            </li>
          );
        })}
        <li className="rf-tags__add">
          <input
            type="text"
            value={draft}
            placeholder={placeholder}
            aria-label={`${label}: добавить`}
            aria-describedby={note ? noteId : undefined}
            onChange={(e) => {
              setDraft(e.target.value);
              setNote(null);
            }}
            onKeyDown={onKeyDown}
            onBlur={() => add(draft)}
          />
        </li>
      </ul>
      {note && (
        <span id={noteId} className="rf-error" role="status">
          {note}
        </span>
      )}
    </div>
  );
}
