// Визуальный редактор правил (решение владельца 09.12.2026): разделы
// вкладками, в каждом — переключатели, числа с единицами и списки слов вместо
// текста YAML. Сотрудник только меняет значения уже существующих правил;
// новые виды правил добавляет разработчик в YAML («Для разработчиков» внизу
// страницы). Редактор правит тот же объект конфига, что и YAML: любое
// изменение здесь сразу видно в тексте, и наоборот.
import { useCallback, useEffect, useId, useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import type { RatingCheckState } from "../ClientRating";
import { employmentLabel, reasonCodeLabel } from "../../lib/labels";
import {
  FieldRow,
  InvalidContext,
  NumberInput,
  NumberRow,
  TagList,
  TextInput,
  Switch,
  ToggleRow,
  type NumberSpec,
} from "./fields";
import { ListDetail } from "./ListDetail";

/* eslint-disable @typescript-eslint/no-explicit-any -- конфиг правил приходит
   из YAML как есть; форма его проверяет схема на бэкенде при симуляции. */
type Config = any;

const SECTIONS = [
  { id: "decision", title: "Решение по баллу" },
  { id: "limits", title: "Лимиты и ПДН" },
  { id: "stops", title: "Стоп-факторы" },
  { id: "manual", title: "Ручная проверка" },
  { id: "rating", title: "Рейтинг клиента" },
  { id: "checks", title: "Проверки и БКИ" },
] as const;

type SectionId = (typeof SECTIONS)[number]["id"];

const MONEY: NumberSpec = { unit: "₽", min: 0, integer: true };
const PERCENT: NumberSpec = { unit: "%", percent: true, min: 0, max: 100 };
const SCORE: NumberSpec = { unit: "балл", min: 0, max: 999, integer: true };
const DAYS: NumberSpec = { unit: "дн.", min: 0, max: 3650, integer: true };
const POINTS: NumberSpec = { unit: "балл.", integer: true, min: -1000, max: 1000 };

// Правила из hard_stops / stage_b_pre_bki / soft_rules: понятное название
// по id. Неизвестное правило — по коду причины.
interface RuleMeta {
  label: string;
  hint?: string;
  spec?: NumberSpec;
}

const RULES: Record<string, RuleMeta> = {
  sanctions: { label: "Клиент в перечне Росфинмониторинга", hint: "Клиент заморожен до проверки по перечням" },
  blacklist: { label: "Клиент в чёрном списке" },
  passport_invalid: { label: "Паспорт недействителен по базе МВД" },
  age_min: { label: "Возраст клиента меньше", spec: { unit: "лет", min: 14, max: 100, integer: true } },
  passport_format_invalid: { label: "Паспорт не прошёл проверку формата" },
  passport_expired: { label: "Паспорт пора менять по возрасту" },
  passport_issue_date_invalid: { label: "Неверная дата выдачи паспорта" },
  passport_blank_year_future: { label: "Год бланка паспорта в будущем" },
  fssp_credit_debt: { label: "Долг по кредитам в ФССП больше", spec: MONEY },
  declared_pti_too_high: {
    label: "ПДН со слов клиента выше порога отказа",
    hint: "Порог — «ПДН: отказ выше» в разделе «Лимиты и ПДН»",
  },
  pti_high: { label: "ПДН по кредитной истории выше", spec: PERCENT },
  fssp_minor: { label: "Долги в ФССП в диапазоне", hint: "Включительно, в рублях", spec: MONEY },
};

function ruleMeta(rule: Config): RuleMeta {
  return RULES[rule?.id] ?? { label: rule?.reason ? reasonCodeLabel(rule.reason) : String(rule?.id ?? "Правило") };
}

// Матрица особых условий: условия и что меняется.
const MATRIX_WHEN: Record<string, { label: string; kind: "number" | "bool"; spec?: NumberSpec }> = {
  amount_gt: { label: "Сумма больше", kind: "number", spec: MONEY },
  is_repeat: { label: "Повторный клиент", kind: "bool" },
  prior_defaults: { label: "Просрочек было", kind: "number", spec: { min: 0, integer: true } },
};

const MATRIX_OVERRIDE: Record<string, { label: string; spec: NumberSpec }> = {
  auto_approve_above: { label: "Одобрение с балла", spec: SCORE },
  auto_reject_below: { label: "Отказ ниже балла", spec: SCORE },
  require_down_payment: { label: "Первый взнос не меньше", spec: PERCENT },
};

const FSSP_CATEGORIES: Record<string, { label: string; hint: string }> = {
  credit_debt: { label: "Кредитный долг", hint: "Сильный сигнал: идёт в стоп-фактор «Долг по кредитам в ФССП»" },
  noise: { label: "Не учитываем", hint: "Штрафы ГИБДД и похожие мелочи — в суммы долгов не входят" },
  other: { label: "Прочие долги", hint: "Учитываются в общей сумме долгов («Долги в ФССП в диапазоне»)" },
};

const RANGE_BOUNDS: Record<string, string> = {
  lower: "нижнюю — смелее",
  middle: "середину",
  upper: "верхнюю — осторожнее",
};

function moveItem(list: Config[], index: number, delta: -1 | 1) {
  const [item] = list.splice(index, 1);
  list.splice(index + delta, 0, item);
}

function formatPoints(points: unknown): string {
  const n = Number(points);
  if (!Number.isFinite(n)) return "—";
  return n > 0 ? `+${n}` : n < 0 ? `−${Math.abs(n)}` : "0";
}

/** Карточка выбранной группы справа в «список + карточка». */
function DetailCard({
  n,
  kind,
  title,
  titleLabel,
  onTitle,
  points,
  children,
}: {
  n: number;
  kind: string;
  title: string;
  titleLabel: string;
  onTitle: (v: string) => void;
  points: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="re-ld__card">
      <p className="re-ld__label">
        {kind} {n}
      </p>
      <div className="re-ld__head">
        <TextInput label={titleLabel} value={title} className="re-ld__name" multiline onCommit={onTitle} />
        <span className="re-ld__pts">{points}</span>
      </div>
      {children}
    </div>
  );
}

/** Цвет плитки по баллам: много — зелёный, немного — синий, ноль — серый, минус — красный. */
function pointsTone(points: unknown): string {
  const n = Number(points);
  if (!Number.isFinite(n) || n === 0) return "re-tone--zero";
  if (n < 0) return "re-tone--neg";
  return n >= 150 ? "re-tone--hi" : "re-tone--mid";
}

function asList(value: unknown): Config[] {
  return Array.isArray(value) ? value : [];
}

export function RulesEditor({
  config,
  onChange,
  onInvalidChange,
}: {
  config: Config;
  onChange: (next: Config) => void;
  onInvalidChange: (count: number) => void;
}) {
  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab");
  const active: SectionId = SECTIONS.some((s) => s.id === tabParam) ? (tabParam as SectionId) : "decision";
  const tabsId = useId();

  // Поля с ошибкой ввода — по id; наружу отдаём только количество.
  const [invalid, setInvalid] = useState<Set<string>>(() => new Set());
  const report = useCallback((id: string, bad: boolean) => {
    setInvalid((prev) => {
      if (prev.has(id) === bad) return prev;
      const next = new Set(prev);
      if (bad) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  useEffect(() => onInvalidChange(invalid.size), [invalid, onInvalidChange]);

  const edit = useCallback(
    (mutate: (draft: Config) => void) => {
      const next = structuredClone(config);
      mutate(next);
      onChange(next);
    },
    [config, onChange],
  );

  function selectTab(id: SectionId) {
    const next = new URLSearchParams(params);
    next.set("tab", id);
    setParams(next, { replace: true });
  }

  function onTabKey(e: KeyboardEvent, index: number) {
    const delta = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!delta) return;
    e.preventDefault();
    const target = SECTIONS[(index + delta + SECTIONS.length) % SECTIONS.length]!;
    selectTab(target.id);
    document.getElementById(`${tabsId}-${target.id}`)?.focus();
  }

  return (
    <InvalidContext.Provider value={report}>
      <div className="re">
        <div className="re-tabs" role="tablist" aria-label="Разделы правил">
          {SECTIONS.map((s, i) => (
            <button
              key={s.id}
              id={`${tabsId}-${s.id}`}
              type="button"
              role="tab"
              aria-selected={active === s.id}
              aria-controls={`${tabsId}-panel`}
              tabIndex={active === s.id ? 0 : -1}
              className="re-tab"
              onClick={() => selectTab(s.id)}
              onKeyDown={(e) => onTabKey(e, i)}
            >
              {s.title}
            </button>
          ))}
        </div>
        <div id={`${tabsId}-panel`} role="tabpanel" aria-labelledby={`${tabsId}-${active}`} className="re-panel">
          {active === "decision" && <DecisionSection config={config} edit={edit} />}
          {active === "limits" && <LimitsSection config={config} edit={edit} />}
          {active === "stops" && <StopsSection config={config} edit={edit} />}
          {active === "manual" && <ManualSection config={config} edit={edit} />}
          {active === "rating" && <RatingSection config={config} edit={edit} />}
          {active === "checks" && <ChecksSection config={config} edit={edit} />}
        </div>
      </div>
    </InvalidContext.Provider>
  );
}

type SectionProps = { config: Config; edit: (mutate: (draft: Config) => void) => void };

function Group({ title, intro, children }: { title: string; intro?: ReactNode; children: ReactNode }) {
  return (
    <section className="re-group">
      <h3 className="re-group__title">{title}</h3>
      {intro && <p className="re-group__intro">{intro}</p>}
      {children}
    </section>
  );
}

function Missing({ what }: { what: string }) {
  return <p className="re-missing">В этой версии правил нет раздела «{what}». Добавить его может разработчик.</p>;
}

/* ---------- Решение по баллу ---------- */

function DecisionSection({ config, edit }: SectionProps) {
  const t = config?.score_thresholds ?? {};
  const orderError =
    typeof t.auto_reject_below === "number" &&
    typeof t.auto_approve_above === "number" &&
    t.auto_reject_below >= t.auto_approve_above
      ? "Должен быть ниже порога одобрения"
      : null;
  const shownMatrix = visibleMatrix(asList(config?.matrix));
  return (
    <>
      <Group
        title="Пороги по баллу БКИ"
        intro="Между порогами — серая зона: решение за оператором."
      >
        <NumberRow
          label="Автоодобрение выше"
          hint="С этого балла — одобрение, если нет стоп-факторов и ФССП пройдена."
          value={t.auto_approve_above}
          spec={SCORE}
          onCommit={(v) => edit((c) => void (c.score_thresholds.auto_approve_above = v))}
        />
        <NumberRow
          label="Автоотказ ниже"
          hint="Ниже этого балла — отказ."
          value={t.auto_reject_below}
          spec={SCORE}
          error={orderError}
          onCommit={(v) => edit((c) => void (c.score_thresholds.auto_reject_below = v))}
        />
        <ToggleRow
          label="Решать по баллу БКИ"
          hint="Выключено — балл только показывается, решение за оператором."
          checked={t.enabled !== false}
          onChange={(v) => edit((c) => void (c.score_thresholds.enabled = v))}
        />
      </Group>

      <Group
        title="Особые условия"
        intro={
          <>
            Обычный порог одобрения — <b className="num">{t.auto_approve_above ?? "—"}</b>. Подошло несколько условий —
            действуют все, а где расходятся, главнее карточка с большим номером.
          </>
        }
      >
        {shownMatrix.length === 0 && <p className="re-missing">Особых условий нет.</p>}
        <ol className="re-tcards">
          {shownMatrix.map(({ entry, index }, n) => (
            <MatrixCard
              key={index}
              n={n + 1}
              entry={entry}
              baseApprove={typeof t.auto_approve_above === "number" ? t.auto_approve_above : null}
              onWhen={(key, v) => edit((c) => void (c.matrix[index].when[key] = v))}
              onOverride={(key, v) => edit((c) => void (c.matrix[index].override[key] = v))}
            />
          ))}
        </ol>
      </Group>
    </>
  );
}

// Выключенные строки (enabled: false) не действуют и в карточках не
// показываются. Ликвидность товара не показываем вовсе, даже включённую
// (решение владельца 09.12.2026: вернёмся к ней позже).
const HIDDEN_WHEN = new Set(["goods_liquidity"]);

function visibleMatrix(matrix: Config[]): { entry: Config; index: number }[] {
  return matrix
    .map((entry, index) => ({ entry, index }))
    .filter(
      ({ entry }) =>
        entry?.enabled !== false && !Object.keys(entry?.when ?? {}).some((key) => HIDDEN_WHEN.has(key)),
    );
}

function MatrixCard({
  n,
  entry,
  baseApprove,
  onWhen,
  onOverride,
}: {
  n: number;
  entry: Config;
  baseApprove: number | null;
  onWhen: (key: string, v: unknown) => void;
  onOverride: (key: string, v: number) => void;
}) {
  const bigId = useId();
  const overrides = Object.entries(entry?.override ?? {});
  const approve = entry?.override?.auto_approve_above;
  const rest = overrides.filter(([key]) => key !== "auto_approve_above");
  const delta = typeof approve === "number" && baseApprove !== null ? approve - baseApprove : null;
  return (
    <li className="re-tcard">
      <div className="re-tcard__when">
        <p className="re-tcard__label">
          Когда <span aria-hidden>{n}</span>
        </p>
        <div className="re-tcard__rows">
          {Object.entries(entry?.when ?? {}).map(([key, value]) => (
            <MatrixWhen key={key} field={key} value={value} onCommit={(v) => onWhen(key, v)} />
          ))}
        </div>
      </div>
      <div className="re-tcard__then">
        {approve !== undefined && (
          <>
            <label className="re-tcard__label" htmlFor={bigId}>
              Тогда одобрение с
            </label>
            <div className="re-tcard__big">
              <NumberInput
                id={bigId}
                value={approve}
                spec={SCORE}
                width={112}
                onCommit={(v) => onOverride("auto_approve_above", v)}
              />
            </div>
            <p className="re-tcard__delta">
              {delta === null || delta === 0 ? (
                "как обычно"
              ) : delta > 0 ? (
                <>
                  <b className="re-up">+{delta}</b> к обычному · строже
                </>
              ) : (
                <>
                  <b className="re-down">−{Math.abs(delta)}</b> к обычному · мягче
                </>
              )}
            </p>
          </>
        )}
        {rest.length > 0 && (
          <div className={approve !== undefined ? "re-tcard__more" : "re-tcard__rows"}>
            {approve === undefined && <p className="re-tcard__label">Тогда</p>}
            {rest.map(([key, value]) => {
              const meta = MATRIX_OVERRIDE[key];
              return meta ? (
                <CondNumber key={key} label={meta.label} value={value} spec={meta.spec} onCommit={(v) => onOverride(key, v)} />
              ) : (
                <DevOnly key={key} name={key} value={value} />
              );
            })}
          </div>
        )}
      </div>
    </li>
  );
}

function CondRow({ label, htmlFor, children }: { label: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="re-tcard__row">
      {htmlFor ? <label htmlFor={htmlFor}>{label}</label> : <span>{label}</span>}
      {children}
    </div>
  );
}

function CondNumber({
  label,
  value,
  spec,
  onCommit,
}: {
  label: string;
  value: unknown;
  spec?: NumberSpec;
  onCommit: (v: number) => void;
}) {
  const id = useId();
  return (
    <CondRow label={label} htmlFor={id}>
      <NumberInput id={id} value={value} spec={spec} onCommit={onCommit} width={spec?.unit === "₽" ? 130 : 96} />
    </CondRow>
  );
}

/** Выбор из нескольких вариантов кнопками — все варианты видны сразу. */
function Segmented({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: string;
  options: { value: string; label: string }[];
  onChange: (v: string) => void;
}) {
  return (
    <div className="rf-seg" role="radiogroup" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          className="rf-seg__item"
          onClick={() => onChange(o.value)}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

function MatrixWhen({ field, value, onCommit }: { field: string; value: unknown; onCommit: (v: unknown) => void }) {
  const meta = MATRIX_WHEN[field];
  if (!meta) return <DevOnly name={field} value={value} />;
  if (meta.kind === "number") {
    return <CondNumber label={meta.label} value={value} spec={meta.spec} onCommit={onCommit} />;
  }
  return (
    <CondRow label={meta.label}>
      <Segmented
        label={meta.label}
        value={value ? "yes" : "no"}
        options={[
          { value: "yes", label: "да" },
          { value: "no", label: "нет" },
        ]}
        onChange={(v) => onCommit(v === "yes")}
      />
    </CondRow>
  );
}

/** Условие, которое нельзя поменять кнопками, — показываем как есть. */
function DevOnly({ name, value }: { name: string; value: unknown }) {
  return (
    <span className="re-inline re-inline--dev" title="Меняется только в YAML, у разработчика">
      <code>
        {name}: {JSON.stringify(value)}
      </code>
    </span>
  );
}

/* ---------- Лимиты и ПДН ---------- */

function LimitsSection({ config, edit }: SectionProps) {
  const l = config?.limits ?? {};
  if (!config?.limits) return <Missing what="Лимиты" />;
  const amountError =
    Number(l.amount_min) >= Number(l.amount_max) ? "Должна быть меньше максимальной суммы" : null;
  const termError = Number(l.term_min) >= Number(l.term_max) ? "Должен быть меньше максимального срока" : null;
  const set = (key: string) => (v: number) => edit((c) => void (c.limits[key] = v));
  return (
    <>
      <Group title="Сделка" intro="Сумма рассрочки — цена минус первый взнос. Вне лимитов — отказ.">
        <NumberRow label="Мин. сумма" value={l.amount_min} spec={MONEY} error={amountError} onCommit={set("amount_min")} />
        <NumberRow label="Макс. сумма" value={l.amount_max} spec={MONEY} onCommit={set("amount_max")} />
        <NumberRow
          label="Мин. срок"
          value={l.term_min}
          spec={{ unit: "мес.", min: 1, max: 120, integer: true }}
          error={termError}
          onCommit={set("term_min")}
        />
        <NumberRow
          label="Макс. срок"
          value={l.term_max}
          spec={{ unit: "мес.", min: 1, max: 120, integer: true }}
          onCommit={set("term_max")}
        />
      </Group>
      <Group title="Долговая нагрузка (ПДН)" intro="Доля дохода на все платежи по долгам вместе с нашей рассрочкой.">
        <NumberRow
          label="ПДН (заявленный до БКИ и по КИ): отказ выше"
          hint="Один порог и для слов клиента, и для кредитной истории."
          value={l.pti_max}
          spec={PERCENT}
          onCommit={set("pti_max")}
        />
        <ToggleRow
          label="Порог отказа действует и для ПДН по кредитной истории"
          hint="Выключено — по кредитной истории только ручная проверка."
          checked={Boolean(l.pti_max_applies_to_credit_history)}
          onChange={(v) => edit((c) => void (c.limits.pti_max_applies_to_credit_history = v))}
        />
        <NumberRow
          label="Наценка для расчёта платежа"
          hint="Только если CRM не прислала платёж: тогда платёж для ПДН считаем сами."
          value={l.fallback_markup_pct ?? 0}
          spec={{ unit: "%", percent: true, min: 0, max: 200 }}
          onCommit={set("fallback_markup_pct")}
        />
      </Group>
    </>
  );
}

/* ---------- Стоп-факторы и ручная проверка ---------- */

function RuleValue({ rule, onCommit }: { rule: Config; onCommit: (v: unknown) => void }) {
  const meta = ruleMeta(rule);
  const value = rule?.value;
  if (rule?.op === "between" && Array.isArray(value) && value.length === 2) {
    return (
      <span className="re-range">
        <NumberInput
          label={`${meta.label}: от`}
          value={value[0]}
          spec={meta.spec}
          error={Number(value[0]) > Number(value[1]) ? "Начало больше конца" : null}
          onCommit={(v) => onCommit([v, value[1]])}
          width={140}
        />
        <span aria-hidden="true">—</span>
        <NumberInput
          label={`${meta.label}: до`}
          value={value[1]}
          spec={meta.spec}
          onCommit={(v) => onCommit([value[0], v])}
          width={140}
        />
      </span>
    );
  }
  if (typeof value === "number") {
    return <NumberInput label={meta.label} value={value} spec={meta.spec} onCommit={onCommit} width={150} />;
  }
  return null;
}

function RuleList({
  rules,
  path,
  edit,
  ordered,
  outcome,
}: {
  rules: Config[];
  path: "hard_stops" | "stage_b_pre_bki" | "soft_rules";
  edit: SectionProps["edit"];
  ordered?: boolean;
  outcome: (rule: Config) => string;
}) {
  function move(index: number, delta: number) {
    edit((c) => {
      const list = c[path];
      const [item] = list.splice(index, 1);
      list.splice(index + delta, 0, item);
    });
  }
  if (rules.length === 0) return <p className="re-missing">Правил нет.</p>;
  return (
    <ol className="re-rules">
      {rules.map((rule, index) => {
        const meta = ruleMeta(rule);
        return (
          <li key={rule?.id ?? index} className="re-rule">
            {ordered && <span className="re-rule__n">{index + 1}</span>}
            <div className="re-rule__text">
              <span className="re-rule__label">{meta.label}</span>
              <span className="re-rule__hint">
                {outcome(rule)}
                {meta.hint ? ` · ${meta.hint}` : ""}
              </span>
            </div>
            <div className="re-rule__value">
              <RuleValue rule={rule} onCommit={(v) => edit((c) => void (c[path][index].value = v))} />
            </div>
            {ordered && (
              <div className="re-rule__order">
                <button
                  type="button"
                  className="re-icon-btn"
                  aria-label={`Поднять «${meta.label}» выше`}
                  disabled={index === 0}
                  onClick={() => move(index, -1)}
                >
                  ↑
                </button>
                <button
                  type="button"
                  className="re-icon-btn"
                  aria-label={`Опустить «${meta.label}» ниже`}
                  disabled={index === rules.length - 1}
                  onClick={() => move(index, 1)}
                >
                  ↓
                </button>
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function StopsSection({ config, edit }: SectionProps) {
  return (
    <>
      <Group
        title="Сразу после подачи"
        intro="Сработал — отказ. Сработало несколько — в решение идёт причина того, что выше в списке; порядок меняется стрелками."
      >
        <RuleList
          rules={asList(config?.hard_stops)}
          path="hard_stops"
          edit={edit}
          ordered
          outcome={() => "Отказ"}
        />
      </Group>
      <p className="re-note">Включить, выключить или добавить новое правило может разработчик.</p>
    </>
  );
}

function ManualSection({ config, edit }: SectionProps) {
  return (
    <>
      <Group
        title="После кредитной истории"
        intro="Сработало — заявка уходит в серую зону, решение за оператором."
      >
        <RuleList
          rules={asList(config?.soft_rules)}
          path="soft_rules"
          edit={edit}
          outcome={(r) => (r?.action === "manual_review" ? "Серая зона" : "Сигнал оператору")}
        />
      </Group>
      <p className="re-note">Включить, выключить или добавить новое правило может разработчик.</p>
    </>
  );
}

/* ---------- Рейтинг клиента ---------- */

function RatingSection({ config, edit }: SectionProps) {
  const r = config?.client_rating;
  // «Нет в правилах» → «Добавить» в карточке заявки: место работы или адрес
  // приходят сюда и сразу стоят в «Проверке» нужного раздела.
  const fromCard = (useLocation().state as RatingCheckState | null)?.ratingCheck;
  const relations: Record<string, string> = r?.contact_relations ?? {};
  const relationList = useCallback(
    (codes: unknown) =>
      asList(codes)
        .map((code) => relations[code] ?? String(code))
        .join(", "),
    [relations],
  );
  if (!r) return <Missing what="Рейтинг клиента" />;
  const set = (mutate: (rating: Config) => void) => edit((c) => mutate(c.client_rating));

  return (
    <>
      <Group title="Поручитель" intro="Рейтинг — сумма баллов по критериям ниже, как в карточке заявки.">
        {r.guarantor_required_below == null ? (
          <FieldRow label="Нужен поручитель, если рейтинг ниже" hint="Порог задаёт разработчик.">
            <span className="re-auto">по рейтингу не требуется</span>
          </FieldRow>
        ) : (
          <NumberRow
            label="Нужен поручитель, если рейтинг ниже"
            value={r.guarantor_required_below}
            spec={{ unit: "балл.", integer: true, min: -2000, max: 2000 }}
            onCommit={(v) => set((x) => void (x.guarantor_required_below = v))}
          />
        )}
        <ToggleRow
          label="Без поручителя не одобрять автоматически"
          hint="Поручитель нужен (рейтинг, возраст, прописка), а его нет — решение за оператором."
          checked={Boolean(r.guarantor_required_for_approval)}
          onChange={(v) => set((x) => void (x.guarantor_required_for_approval = v))}
        />
      </Group>

      <Group title="Возраст">
        <div className="re-table-wrap">
          <table className="re-table">
            <thead>
              <tr>
                <th scope="col">Возраст</th>
                <th scope="col">Баллы</th>
                <th scope="col">С поручителем</th>
                <th scope="col">Нужен поручитель</th>
              </tr>
            </thead>
            <tbody>
              {asList(r.age_bands).map((band, i) => {
                const name = `${band.min}–${band.max} лет`;
                return (
                  <tr key={i}>
                    <th scope="row">{name}</th>
                    <td>
                      <NumberInput
                        label={`${name}: баллы`}
                        value={band.points}
                        spec={POINTS}
                        width={110}
                        onCommit={(v) => set((x) => void (x.age_bands[i].points = v))}
                      />
                    </td>
                    <td>
                      {band.points_with_guarantor == null ? (
                        <span className="re-auto">как без поручителя</span>
                      ) : (
                        <NumberInput
                          label={`${name}: баллы с поручителем`}
                          value={band.points_with_guarantor}
                          spec={POINTS}
                          width={110}
                          onCommit={(v) => set((x) => void (x.age_bands[i].points_with_guarantor = v))}
                        />
                      )}
                    </td>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`${name}: нужен поручитель`}
                        checked={Boolean(band.requires_guarantor)}
                        onChange={(e) => set((x) => void (x.age_bands[i].requires_guarantor = e.target.checked))}
                      />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </Group>

      <Group title="Контакты" intro="Кого клиент указал в анкете. Считается первое подошедшее правило сверху.">
        <ol className="re-rules">
          {asList(r.contact_rules).map((rule, i) => {
            const conditions = [
              rule.age_min != null && rule.age_max != null
                ? `возраст ${rule.age_min}–${rule.age_max}`
                : rule.age_min != null
                  ? `возраст от ${rule.age_min}`
                  : rule.age_max != null
                    ? `возраст до ${rule.age_max}`
                    : null,
              asList(rule.has_all).length ? `есть все: ${relationList(rule.has_all)}` : null,
              asList(rule.has_any).length ? `есть хотя бы один: ${relationList(rule.has_any)}` : null,
              asList(rule.lacks).length ? `нет: ${relationList(rule.lacks)}` : null,
              asList(rule.only).length ? `только: ${relationList(rule.only)}` : null,
            ].filter(Boolean);
            return (
              <li key={rule.id ?? i} className="re-rule">
                <div className="re-rule__text">
                  <span className="re-rule__label">{rule.label}</span>
                  <span className="re-rule__hint">{conditions.join(" · ")}</span>
                </div>
                <div className="re-rule__value">
                  <NumberInput
                    label={`${rule.label}: баллы`}
                    value={rule.points}
                    spec={POINTS}
                    width={130}
                    onCommit={(v) => set((x) => void (x.contact_rules[i].points = v))}
                  />
                </div>
              </li>
            );
          })}
        </ol>
      </Group>

      <Group
        title="Работа"
        intro="Слово совпадает с началом слова в месте работы или должности: «учител» найдёт «учитель» и «учительница». Большие и маленькие буквы, ё и е, точки, дефисы и лишние пробелы не важны. Считается первая подошедшая категория сверху."
      >
        <ListDetail
          label="Категории работы"
          kind="Категория"
          kindAccusative="категорию"
          wordForms={["слово", "слова", "слов"]}
          searchPlaceholder="Найти слово, например: учител"
          addLabel="Добавить категорию"
          prefixMatch
          testLabel="Проверка: место работы или должность"
          testPlaceholder="Место работы или должность, как в анкете"
          noMatch="Ни одна категория не подошла: 0 баллов. Выберите категорию слева и добавьте в неё слово."
          initialSample={fromCard?.criterion === "work" ? fromCard.text : undefined}
          onAdd={() =>
            set((x) => {
              const list = (x.work_categories ??= []);
              const ids = new Set(list.map((c: Config) => c.id));
              let n = list.length + 1;
              while (ids.has(`custom_${n}`)) n += 1;
              list.push({ id: `custom_${n}`, label: "Новая категория", points: 0, keywords: [] });
            })
          }
          onRemove={(i) => set((x) => void x.work_categories.splice(i, 1))}
          onMove={(i, d) => set((x) => moveItem(x.work_categories, i, d))}
          items={asList(r.work_categories).map((cat) => ({
            title: String(cat.label ?? ""),
            value: <span className="pts">{formatPoints(cat.points)}</span>,
            tone: pointsTone(cat.points),
            words: asList(cat.keywords).map(String),
          }))}
          renderDetail={(i, query) => {
            const cat = asList(r.work_categories)[i]!;
            return (
              <DetailCard
                key={i}
                n={i + 1}
                kind="Категория"
                title={String(cat.label ?? "")}
                titleLabel="Название категории"
                onTitle={(v) => set((x) => void (x.work_categories[i].label = v))}
                points={
                  <NumberInput
                    label={`${cat.label}: баллы`}
                    value={cat.points}
                    spec={POINTS}
                    width={120}
                    onCommit={(v) => set((x) => void (x.work_categories[i].points = v))}
                  />
                }
              >
                <p className="re-ld__label">Слова</p>
                <TagList
                  label={`${cat.label}: слова`}
                  values={asList(cat.keywords).map(String)}
                  highlight={query}
                  onChange={(next) => set((x) => void (x.work_categories[i].keywords = next))}
                />
                {asList(cat.employment_types).length > 0 && (
                  <p className="re-tile__note">
                    И тип занятости: {asList(cat.employment_types).map((t) => employmentLabel(t).toLowerCase()).join(", ")}
                  </p>
                )}
              </DetailCard>
            );
          }}
        />
      </Group>

      <Group
        title="Прописка"
        intro="Место ищется в адресе прописки целым словом: «кизляр» не найдёт «кизлярский». Пишите только название, без «район», «р-н», «г.». Большие и маленькие буквы, ё и е, точки, дефисы и лишние пробелы не важны. Считается первая подошедшая группа сверху."
      >
        <ListDetail
          label="Группы прописки"
          kind="Группа"
          kindAccusative="группу"
          wordForms={["место", "места", "мест"]}
          searchPlaceholder="Найти место, например: кизляр"
          addLabel="Добавить группу"
          requireWords
          prefixMatch={false}
          testLabel="Проверка: адрес прописки"
          testPlaceholder="Адрес прописки, как в паспорте"
          noMatch="Ни одна группа не подошла: баллов за прописку нет. Выберите группу слева и добавьте в неё место."
          initialSample={fromCard?.criterion === "registration" ? fromCard.text : undefined}
          onAdd={() =>
            set((x) => void (x.registration_groups ??= []).push({ label: "Новая группа", points: 0, places: [] }))
          }
          onRemove={(i) => set((x) => void x.registration_groups.splice(i, 1))}
          onMove={(i, d) => set((x) => moveItem(x.registration_groups, i, d))}
          items={asList(r.registration_groups).map((group) => ({
            title: String(group.label ?? ""),
            value: group.refused ? (
              <span className="re-badge re-badge--danger">отказ</span>
            ) : (
              <span className="pts">{formatPoints(group.points ?? 0)}</span>
            ),
            tone: group.refused ? "re-tone--neg" : pointsTone(group.points ?? 0),
            words: asList(group.places).map(String),
          }))}
          renderDetail={(i, query) => {
            const group = asList(r.registration_groups)[i]!;
            return (
              <DetailCard
                key={i}
                n={i + 1}
                kind="Группа"
                title={String(group.label ?? "")}
                titleLabel="Название группы"
                onTitle={(v) => set((x) => void (x.registration_groups[i].label = v))}
                points={
                  group.refused ? (
                    <span className="re-badge re-badge--danger">отказ</span>
                  ) : (
                    <NumberInput
                      label={`${group.label}: баллы`}
                      value={group.points ?? 0}
                      spec={POINTS}
                      width={120}
                      onCommit={(v) => set((x) => void (x.registration_groups[i].points = v))}
                    />
                  )
                }
              >
                {!group.refused && (
                  <div className="re-ld__switch">
                    <span>Нужен поручитель</span>
                    <Switch
                      label={`${group.label}: нужен поручитель`}
                      checked={Boolean(group.requires_guarantor)}
                      onChange={(v) => set((x) => void (x.registration_groups[i].requires_guarantor = v))}
                    />
                  </div>
                )}
                <p className="re-ld__label">Места</p>
                <TagList
                  label={`${group.label}: места`}
                  required
                  placeholder="Добавить место"
                  values={asList(group.places).map(String)}
                  highlight={query}
                  onChange={(next) => set((x) => void (x.registration_groups[i].places = next))}
                />
              </DetailCard>
            );
          }}
        />
      </Group>
    </>
  );
}

/* ---------- Проверки и БКИ ---------- */

function ChecksSection({ config, edit }: SectionProps) {
  const bki = config?.bki ?? {};
  const stale = config?.person_checks?.stale_after_days ?? {};
  const passport = config?.sources?.passport ?? {};
  const classification = asList(config?.sources?.fssp?.classification);
  const reportTypes = useMemo(() => Object.entries(bki.report_types ?? {}) as [string, Config][], [bki.report_types]);
  const rangeId = useId();

  return (
    <>
      <Group title="ФССП и банкротство">
        <ToggleRow
          label="Без проверки ФССП не одобрять"
          hint="Клиент и поручитель. Не проверено — решение за оператором."
          checked={config?.fssp_required_for_approval !== false}
          onChange={(v) => edit((c) => void (c.fssp_required_for_approval = v))}
        />
        {config?.person_checks && (
          <>
            <NumberRow
              label="Проверка ФССП из прошлой заявки устаревает через"
              value={stale.fssp}
              spec={DAYS}
              onCommit={(v) => edit((c) => void (c.person_checks.stale_after_days.fssp = v))}
            />
            <NumberRow
              label="Проверка банкротства из прошлой заявки устаревает через"
              value={stale.fedresurs}
              spec={DAYS}
              onCommit={(v) => edit((c) => void (c.person_checks.stale_after_days.fedresurs = v))}
            />
          </>
        )}
      </Group>

      <Group
        title="Как разбираем долги ФССП"
        intro="Слово ищется в названии производства как часть текста: «кредит» найдёт «кредитному». Большие и маленькие буквы, ё и е, точки, дефисы и лишние пробелы не важны. Подошло под несколько — считается группа выше."
      >
        <ol className="re-cards re-cards--stack">
          {classification.map((rule, i) => {
            const meta = FSSP_CATEGORIES[rule.category] ?? { label: rule.category, hint: "" };
            return (
              <li key={i} className="re-card re-card--plain">
                <div className="re-card__head">
                  <span className="re-card__title-text">{meta.label}</span>
                </div>
                {meta.hint && <p className="re-card__note">{meta.hint}</p>}
                <TagList
                  label={`${meta.label}: слова`}
                  required
                  values={asList(rule.match).map(String)}
                  onChange={(next) => edit((c) => void (c.sources.fssp.classification[i].match = next))}
                />
              </li>
            );
          })}
        </ol>
      </Group>

      <Group title="Кредитная история (БКИ)">
        <NumberRow
          label="Отчёт БКИ годен"
          hint="Повторная проверка в этот срок берёт сохранённый отчёт — без нового платного запроса."
          value={bki.cache_days}
          spec={DAYS}
          onCommit={(v) => edit((c) => void (c.bki.cache_days = v))}
        />
        <NumberRow
          label="Согласие клиента на запрос КИ действует"
          value={bki.consent_max_age_days}
          spec={{ ...DAYS, min: 1 }}
          onCommit={(v) => edit((c) => void (c.bki.consent_max_age_days = v))}
        />
        <FieldRow
          label="Суммы диапазоном — какую границу брать"
          hint="Бюро отдаёт суммы диапазонами («100–150 тыс.»): от выбора зависит ПДН."
          htmlFor={rangeId}
        >
          <select
            id={rangeId}
            className="rf-select"
            value={bki.range_bound ?? "upper"}
            onChange={(e) => edit((c) => void (c.bki.range_bound = e.target.value))}
          >
            {Object.entries(RANGE_BOUNDS).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </FieldRow>
        {reportTypes.map(([code, type]) => (
          <ToggleRow
            key={code}
            label={`Можно одобрять по отчёту «${type.label ?? code}»`}
            checked={type.allows_approval !== false}
            onChange={(v) => edit((c) => void (c.bki.report_types[code].allows_approval = v))}
          />
        ))}
      </Group>

      <Group title="Паспорт и перечни">
        <ToggleRow
          label="Сверять код подразделения со справочником"
          checked={Boolean(passport.department_code_check_enabled)}
          onChange={(v) => edit((c) => void (c.sources.passport.department_code_check_enabled = v))}
        />
        <NumberRow
          label="Выдача позже года бланка — флаг, если больше чем на"
          value={passport.blank_year_max_issue_offset_years}
          spec={{ unit: "лет", min: 0, max: 50, integer: true }}
          onCommit={(v) => edit((c) => void (c.sources.passport.blank_year_max_issue_offset_years = v))}
        />
        <NumberRow
          label="Совпадение ФИО с перечнем Росфинмониторинга от"
          hint="Ниже — не совпадение. Выше порог — меньше ложных заморозок, но можно пропустить человека."
          value={config?.sources?.rosfinmon?.name_match_min_similarity}
          spec={PERCENT}
          onCommit={(v) => edit((c) => void (c.sources.rosfinmon.name_match_min_similarity = v))}
        />
      </Group>
    </>
  );
}
