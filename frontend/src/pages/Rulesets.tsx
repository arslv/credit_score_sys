import { useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import * as yaml from "js-yaml";
import { api } from "../api/client";
import { ErrorState, LoadingState, PageHeader } from "../components/ui";
import { RulesetReference } from "../components/RulesetReference";
import { RulesEditor } from "../components/rules/RulesEditor";
import { formatDateTime, formatPersonName } from "../lib/format";
import { locateInYaml } from "../lib/yamlLocate";
import { reasonCodeLabel } from "../lib/labels";

// Ответы этих эндпоинтов не типизированы в схеме (обычные dict, не Pydantic
// response_model — не было смысла заводить отдельные схемы под каждый ответ
// этого экрана) — формы описаны здесь локально и соответствуют
// app/api/rulesets.py построчно.

interface ApplicationRow {
  application_id: string;
  external_id: string;
  client_name: string | null;
  active_outcome: string;
  active_reason_code: string | null;
  candidate_outcome: string;
  candidate_reason_code: string | null;
  actual_decision_outcome: string | null;
  actual_decision_reason_code: string | null;
}

interface NotComputableRule {
  rule_id: string;
  count: number;
  application_ids: string[];
}

interface SimulationSummary {
  sample_size_requested: number;
  sample_size_actual: number;
  changed_count: number;
  approval_rate_active: number | null;
  approval_rate_candidate: number | null;
  known_denominator: number;
  swap_in: ApplicationRow[];
  swap_out: ApplicationRow[];
  unknown_after_stage_a_pass: ApplicationRow[];
  unknown_after_stage_a_pass_total: number;
  insufficient_data_count: number;
  not_computable: NotComputableRule[];
  defaultness_by_known_outcome:
    | { available: false; note: string }
    | {
        available: true;
        by_active_outcome: Record<string, { known: number; bad: number; bad_rate: number }>;
        by_candidate_outcome: Record<string, { known: number; bad: number; bad_rate: number }>;
      };
}

interface SimulateResponse {
  simulation_id: string;
  active_version: number;
  expires_at: string;
  summary: SimulationSummary;
}

interface VersionRow {
  id: string;
  version: number;
  comment: string | null;
  author_id: string | null;
  effective_from: string;
  created_at: string;
  is_active: boolean;
  changes: string[];
}

interface VersionsResponse {
  versions: VersionRow[];
  file_conflict: { conflict: boolean; file_valid: boolean; error: string | null; new_paths?: string[] };
}

const OUTCOME_LABELS: Record<string, string> = {
  rejected_a: "отказ",
  rejected_b: "отказ",
  manual_review: "серая зона",
  approved: "одобрено",
  no_data: "нет данных",
};

function outcomeLabel(outcome: string): string {
  return OUTCOME_LABELS[outcome] ?? outcome;
}

function formatRate(rate: number | null): string {
  return rate == null ? "—" : `${(rate * 100).toFixed(1)}%`;
}

// Склонение «заявка» — два разных ряда форм, т.к. русский требует разного
// падежа в зависимости от позиции в предложении (ваше замечание: «для 2
// заявок», «для 1 заявки» — после предлога ВСЕГДА родительный падеж, и там
// единственное число только при 1/21/31..., а не 1-4 как в именительном).
function pluralForCount(n: number, one: string, few: string, many: string): string {
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 14) return many;
  if (mod10 === 1) return one;
  if (mod10 >= 2 && mod10 <= 4) return few;
  return many;
}

// Именительный, считая: «1 заявка», «2 заявки», «5 заявок».
function countWord(n: number): string {
  return pluralForCount(n, "заявка", "заявки", "заявок");
}

// Родительный после предлога («для»/«из»): «для 1 заявки», «для 2 заявок».
function ofWord(n: number): string {
  const mod10 = n % 10;
  const mod100 = n % 100;
  return mod10 === 1 && mod100 !== 11 ? "заявки" : "заявок";
}

// История версий: сразу видно последние, остальные — по кнопке.
const VERSIONS_SHOWN = 6;

function OutcomeWithReason({ outcome, reason }: { outcome: string; reason: string | null }) {
  return (
    <>
      {outcomeLabel(outcome)}
      {reason && <span className="cell-secondary">{reasonCodeLabel(reason)}</span>}
    </>
  );
}

function ApplicationRowView({ row }: { row: ApplicationRow }) {
  return (
    <tr>
      <td className="cell-top">
        <Link to={`/applications/${row.application_id}`}>{row.external_id}</Link>
        {row.client_name && <span className="cell-secondary">{formatPersonName(row.client_name)}</span>}
      </td>
      <td className="cell-top">
        <OutcomeWithReason outcome={row.active_outcome} reason={row.active_reason_code} />
      </td>
      <td className="cell-top sim-arrow">→</td>
      <td className="cell-top">
        <OutcomeWithReason outcome={row.candidate_outcome} reason={row.candidate_reason_code} />
      </td>
    </tr>
  );
}

function ApplicationsTable({ title, rows }: { title: string; rows: ApplicationRow[] }) {
  return (
    <div className="sim-block">
      {title && (
        <h3>
          {title} <span className="muted">· {rows.length}</span>
        </h3>
      )}
      <table className="table table--compact">
        <thead>
          <tr>
            <th>Заявка</th>
            <th>Сейчас</th>
            <th />
            <th>По новым правилам</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <ApplicationRowView key={r.application_id} row={r} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

// T23 (правка по скриншоту): сверху — главный вывод крупно и три показателя
// карточками; списки заявок — только непустые; всё, что объясняет, ПОЧЕМУ
// часть заявок не сравнивалась, — в свёрнутых «Подробностях». Данные те же.
function SimulationResult({ simulation }: { simulation: SimulateResponse }) {
  const s = simulation.summary;
  const notCompared = s.unknown_after_stage_a_pass_total + s.insufficient_data_count;
  const rateDelta =
    s.approval_rate_active != null && s.approval_rate_candidate != null
      ? s.approval_rate_candidate - s.approval_rate_active
      : null;
  const tone = s.changed_count === 0 ? "same" : s.swap_out.length > s.swap_in.length ? "down" : "up";
  const defaults = s.defaultness_by_known_outcome;
  const approvedBad = defaults.available
    ? { active: defaults.by_active_outcome.approved, candidate: defaults.by_candidate_outcome.approved }
    : null;

  return (
    <div className="sim">
      <div className={`sim-headline sim-headline--${tone}`}>
        <div className="sim-headline__value">
          {s.changed_count === 0 ? "Без изменений" : `${s.changed_count} из ${s.known_denominator}`}
        </div>
        <div className="sim-headline__label">
          {s.changed_count === 0
            ? `ни одно из ${s.known_denominator} сравненных решений не поменяется`
            : `${countWord(s.changed_count)} получили бы другое решение по новым правилам`}
        </div>
      </div>

      <div className="kpi-row">
        <div className="kpi">
          <div className="kpi__label">Доля одобрений</div>
          <div className="kpi__value">
            {formatRate(s.approval_rate_active)} <span className="kpi__arrow">→</span>{" "}
            {formatRate(s.approval_rate_candidate)}
          </div>
          <div className={`kpi__delta${rateDelta && rateDelta < 0 ? " kpi__delta--down" : rateDelta ? " kpi__delta--up" : ""}`}>
            {rateDelta == null || Math.abs(rateDelta) < 0.0005
              ? "не меняется"
              : `${rateDelta > 0 ? "+" : "−"}${Math.abs(rateDelta * 100).toFixed(1)} п.п.`}
          </div>
        </div>
        <div className="kpi">
          <div className="kpi__label">Станут одобрены</div>
          <div className="kpi__value">{s.swap_in.length}</div>
          <div className="kpi__delta">{s.swap_in.length ? "см. список ниже" : "никто"}</div>
        </div>
        <div className="kpi">
          <div className="kpi__label">Перестанут одобряться</div>
          <div className="kpi__value">{s.swap_out.length}</div>
          <div className="kpi__delta">{s.swap_out.length ? "см. список ниже" : "никто"}</div>
        </div>
        {approvedBad && (approvedBad.active || approvedBad.candidate) && (
          <div className="kpi">
            <div className="kpi__label">Плохой исход у одобренных</div>
            <div className="kpi__value">
              {approvedBad.active ? formatRate(approvedBad.active.bad_rate) : "—"} <span className="kpi__arrow">→</span>{" "}
              {approvedBad.candidate ? formatRate(approvedBad.candidate.bad_rate) : "—"}
            </div>
            <div className="kpi__delta">
              по {approvedBad.active?.known ?? 0} зрелым договорам
            </div>
          </div>
        )}
      </div>

      <p className="hint">
        В выборке {s.sample_size_actual} {countWord(s.sample_size_actual)}, сравнили {s.known_denominator}
        {notCompared > 0 && `, ещё ${notCompared} сравнить нельзя (см. подробности)`}. Результат действует до{" "}
        {formatDateTime(simulation.expires_at)}.
      </p>

      {s.swap_in.length > 0 && <ApplicationsTable title="Станут одобрены" rows={s.swap_in} />}
      {s.swap_out.length > 0 && <ApplicationsTable title="Перестанут одобряться" rows={s.swap_out} />}

      <details className="disclosure">
        <summary>Подробности: что не вошло в сравнение</summary>
        <ul className="sim-notes">
          <li>
            Запрошено {s.sample_size_requested}, в выборке {s.sample_size_actual}{" "}
            {countWord(s.sample_size_actual)}; обе версии дают известный исход у {s.known_denominator}.
          </li>
          {s.insufficient_data_count > 0 && (
            <li>
              {s.insufficient_data_count} {countWord(s.insufficient_data_count)} ещё ждут сделку из CRM — до
              кредитной истории не дошли, рано сравнивать.
            </li>
          )}
          {s.unknown_after_stage_a_pass_total > 0 && (
            <li>
              {s.unknown_after_stage_a_pass_total} {countWord(s.unknown_after_stage_a_pass_total)} по новым правилам
              прошли бы первые проверки, но в реальности отклонены на них — дальнейшее решение предсказать нельзя.
            </li>
          )}
          {s.not_computable.map((r) => (
            <li key={r.rule_id}>
              Правило «{r.rule_id}» нельзя посчитать для {r.count} {ofWord(r.count)}: в старых снимках нет нужного
              признака (правило появилось позже). Это не значит, что оно бы не сработало.
            </li>
          ))}
          {!defaults.available && <li>Плохие исходы: {defaults.note}</li>}
        </ul>
        {s.unknown_after_stage_a_pass.length > 0 && (
          <ApplicationsTable title="Прошли бы первые проверки" rows={s.unknown_after_stage_a_pass} />
        )}
      </details>
    </div>
  );
}

export function RulesetsPage() {
  const queryClient = useQueryClient();
  const [yamlText, setYamlText] = useState("");
  const [simulation, setSimulation] = useState<SimulateResponse | null>(null);
  const [simulateError, setSimulateError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState<string | null>(null);
  const [rollbackTarget, setRollbackTarget] = useState<number | null>(null);
  const [rollbackReason, setRollbackReason] = useState("");
  const [rollbackError, setRollbackError] = useState<string | null>(null);
  const [publishComment, setPublishComment] = useState("");
  const [showAllVersions, setShowAllVersions] = useState(false);
  // Поля визуального редактора с неверным вводом — пока есть, проверять и публиковать нельзя.
  const [invalidCount, setInvalidCount] = useState(0);
  // Версия, от которой начали править: без проверки на истории сервер по ней
  // понимает, не опубликовал ли кто-то другой правила, пока мы правили.
  const [baseVersion, setBaseVersion] = useState<number | null>(null);
  // Блок YAML для разработчиков скрыт, пока его не откроют кнопкой.
  const [showYaml, setShowYaml] = useState(false);
  const yamlRef = useRef<HTMLTextAreaElement>(null);

  // Справочник → место в YAML: выделяем строку и прокручиваем её в верхнюю треть.
  function locateInEditor(path: string): boolean {
    const textarea = yamlRef.current;
    const spot = locateInYaml(yamlText, path);
    if (!textarea || !spot) return false;
    const lineHeight = parseFloat(getComputedStyle(textarea).lineHeight) || 20;
    textarea.focus({ preventScroll: true });
    textarea.setSelectionRange(spot.start, spot.end);
    textarea.scrollTop = Math.max(0, spot.line * lineHeight - textarea.clientHeight / 3);
    return true;
  }

  // Симуляция относится к конкретному тексту конфига: любая правка сбрасывает её,
  // иначе «Опубликовать» отправило бы устаревший прогон (бэкенд всё равно отклонит).
  useEffect(() => {
    setSimulation(null);
  }, [yamlText]);

  const activeQuery = useQuery({
    queryKey: ["ruleset-active"],
    queryFn: async () => {
      const { data, error, response } = await api.GET("/api/rulesets/active");
      if (response.status === 403) throw new Error("FORBIDDEN");
      if (error) throw error;
      return data as unknown as { version: number; comment: string | null; effective_from: string; yaml: string };
    },
    retry: false,
  });

  useEffect(() => {
    if (activeQuery.data && !yamlText) {
      setYamlText(activeQuery.data.yaml);
      setBaseVersion(activeQuery.data.version);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeQuery.data]);

  const versionsQuery = useQuery({
    queryKey: ["ruleset-versions"],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/rulesets/versions");
      if (error) throw error;
      return data as unknown as VersionsResponse;
    },
  });

  let parsed: any = null;
  let parseError: string | null = null;
  try {
    parsed = yaml.load(yamlText);
  } catch (e) {
    parseError = e instanceof Error ? e.message : String(e);
  }

  const hasInputErrors = !!parseError || invalidCount > 0;
  const unchanged = !!activeQuery.data && yamlText === activeQuery.data.yaml;
  const yamlVisible = showYaml || !!parseError;

  // Визуальный редактор правит объект конфига — превращаем его обратно в текст
  // YAML: текст остаётся единственным, что уходит на проверку и публикацию.
  const applyConfig = useCallback((next: unknown) => setYamlText(yaml.dump(next, { sortKeys: false })), []);

  const simulateMutation = useMutation({
    mutationFn: async () => {
      const { data, error } = await api.POST("/api/rulesets/simulate", { body: { yaml: yamlText } });
      if (error) throw new Error(typeof (error as any).detail === "string" ? (error as any).detail : "не удалось посчитать симуляцию");
      return data as unknown as SimulateResponse;
    },
    onSuccess: (data) => {
      setSimulateError(null);
      setSaveSuccess(null);
      setSimulation(data);
    },
    onError: (error: Error) => setSimulateError(error.message),
  });

  const saveMutation = useMutation({
    mutationFn: async () => {
      // Проверка на истории — по желанию: если была, сервер сверит её, иначе — версию, от которой правили.
      const { data, error } = await api.POST("/api/rulesets/save", {
        body: simulation
          ? { yaml: yamlText, simulation_id: simulation.simulation_id, comment: publishComment.trim() }
          : { yaml: yamlText, base_version: baseVersion, comment: publishComment.trim() },
      });
      if (error) throw new Error(typeof (error as any).detail === "string" ? (error as any).detail : "не удалось сохранить");
      return data as unknown as { version: number };
    },
    onSuccess: (data) => {
      setSaveError(null);
      setSaveSuccess(`Опубликовано как версия ${data.version}.`);
      setBaseVersion(data.version);
      setSimulation(null);
      setPublishComment("");
      void queryClient.invalidateQueries({ queryKey: ["ruleset-versions"] });
      void queryClient.invalidateQueries({ queryKey: ["ruleset-active"] });
    },
    onError: (error: Error) => setSaveError(error.message),
  });

  const rollbackMutation = useMutation({
    mutationFn: async (input: { version: number; reason: string }) => {
      const { data, error } = await api.POST("/api/rulesets/rollback", {
        body: { version: input.version, reason: input.reason },
      });
      if (error) throw new Error(typeof (error as any).detail === "string" ? (error as any).detail : "не удалось откатить");
      return data as unknown as { version: number };
    },
    onSuccess: (data) => {
      setRollbackError(null);
      setRollbackTarget(null);
      setRollbackReason("");
      setSaveSuccess(`Откат сохранён как версия ${data.version}.`);
      void queryClient.invalidateQueries({ queryKey: ["ruleset-versions"] });
      void queryClient.invalidateQueries({ queryKey: ["ruleset-active"] });
    },
    onError: (error: Error) => setRollbackError(error.message),
  });

  const acceptFileMutation = useMutation({
    mutationFn: async () => {
      const { data, error } = await api.POST("/api/rulesets/accept-file");
      if (error) throw new Error(typeof (error as any).detail === "string" ? (error as any).detail : "не удалось принять файл");
      return data as unknown as { version: number; created: boolean };
    },
    onSuccess: (data) => {
      setSaveSuccess(
        data.created ? `Версия из файла принята как версия ${data.version}.` : "Активная версия уже совпадает с файлом.",
      );
      void queryClient.invalidateQueries({ queryKey: ["ruleset-versions"] });
      void queryClient.invalidateQueries({ queryKey: ["ruleset-active"] });
    },
  });

  if (activeQuery.isLoading) return <LoadingState />;
  if (activeQuery.isError || !activeQuery.data) {
    const forbidden = activeQuery.error instanceof Error && activeQuery.error.message === "FORBIDDEN";
    return <ErrorState message={forbidden ? "Недостаточно прав." : "Не удалось загрузить активную версию правил."} />;
  }

  const fileConflict = versionsQuery.data?.file_conflict;

  return (
    <section className="rules-page">
      <PageHeader
        title="Правила и пороги"
        description={
          <>
            Активная версия: {activeQuery.data.version}
            {activeQuery.data.comment && ` — ${activeQuery.data.comment}`}
          </>
        }
      />

      {fileConflict?.conflict && (
        <div className="alert" role="alert">
          <p>
            В файле правил на сервере есть изменения, которых нет в активной версии. Сами они не применятся — чтобы
            применить, нажмите «Принять версию из файла» (правки, сделанные здесь, заменятся правилами из файла).
          </p>
          {fileConflict.new_paths && fileConflict.new_paths.length > 0 && (
            <p>
              Новое в файле: <code>{fileConflict.new_paths.join(", ")}</code>. Можно и не принимать файл, а поменять
              эти настройки здесь — тогда плашка пропадёт.
            </p>
          )}
          <button className="btn btn-small" disabled={acceptFileMutation.isPending} onClick={() => acceptFileMutation.mutate()}>
            Принять версию из файла
          </button>
        </div>
      )}
      {fileConflict && !fileConflict.file_valid && (
        <p role="alert" className="alert">Файл конфига на диске не проходит схему: {fileConflict.error}</p>
      )}

      {/* T23 (по отзыву): компактно. Слева — типовые пороги строками «название ·
          подсказка · значение»; справа — шаги проверки и публикации с результатом
          симуляции; ниже — экспертный режим: YAML и справочник полей рядом. */}
      <div className="rules-grid">
        <div className="rules-form">
          {parsed && typeof parsed === "object" ? (
            <RulesEditor config={parsed} onChange={applyConfig} onInvalidChange={setInvalidCount} />
          ) : (
            <p role="alert" className="alert">
              Текст правил не читается — исправьте его в блоке YAML ниже.
            </p>
          )}
          {invalidCount > 0 && (
            <p role="alert" className="alert rules-invalid">
              Исправьте поля, подсвеченные красным, — до этого проверить и опубликовать правила нельзя.
            </p>
          )}
        </div>

        <aside className="rules-publish">
          <div className="rules-step">
            <div className="rules-step__head">
              <span className="rules-step__n">1</span>Проверьте на истории заявок
              <span className="rules-step__optional">необязательно</span>
            </div>
            <button
              className="btn"
              disabled={simulateMutation.isPending || hasInputErrors || unchanged}
              onClick={() => simulateMutation.mutate()}
            >
              {simulateMutation.isPending ? "Считаем…" : "Проверить на истории"}
            </button>
            {simulateError && <p role="alert" className="alert">{simulateError}</p>}
            {!simulation && (
              <p className="rules-step__hint">
                Покажет, сколько прошлых решений поменялось бы с новыми правилами.
              </p>
            )}
            {simulation && <SimulationResult simulation={simulation} />}
          </div>
          <div className="rules-step">
            <div className="rules-step__head">
              <span className="rules-step__n">2</span>Опишите, что и зачем меняете
            </div>
            <label className="field">
              Комментарий к версии (обязательно)
              <input
                type="text"
                value={publishComment}
                onChange={(e) => setPublishComment(e.target.value)}
                placeholder="например: порог одобрения 720 → 700 по итогам пилота"
              />
            </label>
          </div>
          <div className="rules-step">
            <div className="rules-step__head">
              <span className="rules-step__n">3</span>Опубликуйте
            </div>
            <button
              className="btn btn-primary"
              disabled={unchanged || hasInputErrors || !publishComment.trim() || saveMutation.isPending}
              onClick={() => saveMutation.mutate()}
            >
              {saveMutation.isPending ? "Публикуем…" : "Опубликовать"}
            </button>
            {unchanged && !saveSuccess && <p className="rules-step__hint">Измените правила — пока публиковать нечего.</p>}
            {saveError && <p role="alert" className="alert">{saveError}</p>}
            {saveSuccess && <p className="badge badge-success">{saveSuccess}</p>}
          </div>
        </aside>
      </div>

      <div className="rules-yaml-toggle">
        <button
          type="button"
          className="btn btn-small"
          aria-expanded={yamlVisible}
          aria-controls="rules-yaml"
          disabled={!!parseError}
          onClick={() => setShowYaml((v) => !v)}
        >
          {yamlVisible ? "Скрыть YAML" : "Показать YAML"}
        </button>
        <span className="muted">для разработчиков: новые виды правил и технические настройки</span>
      </div>
      {yamlVisible && (
      <section className="rules-expert" id="rules-yaml" aria-label="Правила текстом (YAML)">
        <div className="rules-expert__body">
          <div className="rules-expert__editor">
            <textarea
              ref={yamlRef}
              value={yamlText}
              onChange={(e) => setYamlText(e.target.value)}
              spellCheck={false}
              aria-label="YAML конфига правил"
              className="code-input"
            />
            {parseError && <p role="alert" className="alert">YAML не читается: {parseError}</p>}
            <p className="rules-step__hint">
              Правки здесь и в разделах выше — одно и то же: разделы просто меняют этот текст. Проверка на истории
              и публикация — те же шаги справа вверху.
            </p>
          </div>
          <RulesetReference onLocate={locateInEditor} />
        </div>
      </section>
      )}

      <h2 className="rules-history-title">История версий</h2>
      {versionsQuery.isLoading && <LoadingState />}
      {versionsQuery.data && (
        <>
          <table className="table table--compact rules-history">
            <thead>
              <tr>
                <th>Версия</th>
                <th>Комментарий</th>
                <th>Вступила в силу</th>
                <th>Что изменилось</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {(showAllVersions ? versionsQuery.data.versions : versionsQuery.data.versions.slice(0, VERSIONS_SHOWN)).map(
                (v) => (
                  <tr key={v.id} className={v.is_active ? "rules-history__active" : undefined}>
                    <td>{v.version}</td>
                    <td>
                      {v.comment ?? "—"}
                      {v.is_active && <span className="badge badge-success rules-history__badge">активна</span>}
                    </td>
                    <td className="muted">{formatDateTime(v.effective_from)}</td>
                    <td className="muted">{v.changes.length > 0 ? v.changes.join("; ") : "—"}</td>
                    <td className="cell-actions">
                      {!v.is_active && (
                        <button className="btn btn-small" onClick={() => setRollbackTarget(v.version)}>
                          Откатить
                        </button>
                      )}
                    </td>
                  </tr>
                ),
              )}
            </tbody>
          </table>
          {versionsQuery.data.versions.length > VERSIONS_SHOWN && (
            <button type="button" className="btn-link rules-history__more" onClick={() => setShowAllVersions((v) => !v)}>
              {showAllVersions ? "Свернуть" : `Показать все версии (${versionsQuery.data.versions.length})`}
            </button>
          )}
        </>
      )}

      {rollbackTarget != null && (
        <div className="card">
          <p>Откат к версии {rollbackTarget}. Причина обязательна.</p>
          <label className="field">
            Причина
            <input value={rollbackReason} onChange={(e) => setRollbackReason(e.target.value)} />
          </label>
          {rollbackError && <p role="alert" className="alert">{rollbackError}</p>}
          <div className="row stack">
            <button
              className="btn btn-primary btn-small"
              disabled={rollbackMutation.isPending || !rollbackReason.trim()}
              onClick={() => rollbackMutation.mutate({ version: rollbackTarget, reason: rollbackReason })}
            >
              Подтвердить откат
            </button>
            <button className="btn btn-small" onClick={() => setRollbackTarget(null)}>
              Отмена
            </button>
          </div>
        </div>
      )}
    </section>
  );
}
