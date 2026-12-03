import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { DeleteApplicationDialog } from "../components/DeleteApplication";
import { useAuth } from "../auth/AuthProvider";
import { EmptyState, ErrorState, LoadingState, PageHeader, Pagination, SearchInput, useDebounced } from "../components/ui";
import { formatAmount, formatDateTime, formatShortDateTime } from "../lib/format";
import { applicationStatusLabel } from "../lib/labels";

const PAGE_SIZE = 25;

// Быстрые фильтры и их счётчики — с сервера. Решение владельца 03.12.2026:
// «Не решены» — CRM по заявке ещё не решила (есть работа), «Решены» — CRM
// одобрила или отказала (делать нечего), отдельно — «Все». Вкладку «Серая
// зона» убрали. Счётчик «Не решены» янтарный, пока там что-то есть, и
// зелёный, когда пусто: сразу видно, есть ли работа.
type View = "new" | "decided" | "all";

const VIEW_LABELS: Record<View, string> = {
  new: "Не решены",
  decided: "Решены",
  all: "Все",
};

function chipCountTone(view: View, count: number): string {
  if (view === "new") return count > 0 ? " chip-count--todo" : " chip-count--clear";
  if (view === "decided") return " chip-count--done";
  return "";
}

// Тон пилюли статуса: одобрено — зелёный, отказ — красный, серая зона — янтарный,
// всё «в процессе» — нейтральный серо-синий. Цвета — токены в index.css.
function statusTone(status: string): "progress" | "approve" | "gray" | "reject" {
  if (status === "approved" || status === "contracted") return "approve";
  if (status === "rejected_a" || status === "rejected_b" || status === "expired") return "reject";
  if (status === "gray_zone") return "gray";
  return "progress";
}

// Статус в списке (решение владельца 03.12.2026). Два разных по смыслу
// решения — два разных вида: решение CRM (итог) — прямоугольная плашка
// «CRM | ✕ Отказ», наше — круглая метка с точкой (под плашкой CRM —
// строка «Наше: …»). Сверху всегда итог:
// решила CRM — её плашка; не решила — наш статус. Наше под плашкой CRM —
// только если мы одобрили или дали серую зону, а CRM решила иначе.
// Подсказок «что сделать» в списке нет.
type Tone = ReturnType<typeof statusTone>;
type CrmDecision = "approve" | "reject";

function statusView(status: string, crmDecision: string | null | undefined): {
  stripe: Tone;
  crm: CrmDecision | null;
  ours: { tone: Tone; label: string } | null;
} {
  const ours = { tone: statusTone(status), label: applicationStatusLabel(status) };
  if (crmDecision !== "approve" && crmDecision !== "reject") {
    return { stripe: ours.tone, crm: null, ours };
  }
  const differs = (status === "approved" || status === "gray_zone") && ours.tone !== crmDecision;
  return { stripe: crmDecision, crm: crmDecision, ours: differs ? ours : null };
}

function CrmVerdict({ decision }: { decision: CrmDecision }) {
  const approve = decision === "approve";
  return (
    <span className={`crm-verdict crm-verdict--${decision}`} title={approve ? "Решение CRM: одобрено" : "Решение CRM: отказ"}>
      <span className="crm-verdict__src">CRM</span>
      <span className="crm-verdict__text">
        <svg viewBox="0 0 12 12" aria-hidden="true">
          {approve ? <path d="M2.5 6.2 5 8.6l4.5-5" /> : <path d="M3 3l6 6M9 3l-6 6" />}
        </svg>
        {approve ? "Одобрено" : "Отказ"}
      </span>
    </span>
  );
}

interface Filters {
  status: string;
}

// Заявку без CRM заводят admin и operator (app/api/manual_applications.py).
const CREATE_ROLES = ["admin", "operator"];

export function ApplicationsListPage() {
  const { employee } = useAuth();
  const navigate = useNavigate();
  // Вкладка, страница и поиск — в адресе (?view=decided&page=2&q=…): «Назад» из
  // заявки возвращает в ту же вкладку и на ту же страницу (отзыв 24.11.2026).
  const [params, setParams] = useSearchParams();
  const rawView = params.get("view");
  const view: View = rawView === "decided" || rawView === "all" ? rawView : "new";
  const page = Math.max(1, Number(params.get("page")) || 1);
  const patchParams = (patch: Record<string, string | null>) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        for (const [key, value] of Object.entries(patch)) {
          if (value == null || value === "") next.delete(key);
          else next.set(key, value);
        }
        return next;
      },
      { replace: true },
    );
  const setView = (next: View) => patchParams({ view: next === "new" ? null : next, page: null });
  const setPage = (next: number) => patchParams({ page: next > 1 ? String(next) : null });
  // Фильтры — тоже в адресе: «Назад» из заявки их не сбрасывает.
  const filters: Filters = { status: params.get("status") ?? "" };
  const hasFilters = filters.status !== "";
  // Поиск (решение владельца 16.11.2026): ФИО, телефон, № заявки, № в CRM, паспорт.
  const [search, setSearch] = useState(() => params.get("q") ?? "");
  const q = useDebounced(search.trim());
  useEffect(() => {
    if ((params.get("q") ?? "") !== q) patchParams({ q: q || null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q]);

  // «Новые» обновляются сами (решение владельца 03.12.2026): заявка, по
  // которой CRM только что решила, там ещё полчаса, бледная, и уходит без
  // перезагрузки.
  const refetchInterval = view === "new" ? 60_000 : false;
  const now = useNow(view === "new" ? 15_000 : null);

  const countsQuery = useQuery({
    refetchInterval,
    queryKey: ["applications", "quick-counts"],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/applications/quick-counts");
      if (error) throw error;
      return data;
    },
  });

  const query = useQuery({
    refetchInterval,
    queryKey: ["applications", view, filters, page, q],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/applications", {
        params: {
          query: {
            view,
            q: q || undefined,
            status: filters.status || undefined,
            page,
            page_size: PAGE_SIZE,
          },
        },
      });
      if (error) throw error;
      return data;
    },
  });

  function updateFilters(patch: Partial<Filters>) {
    patchParams({ page: null, status: patch.status || null });
  }

  function resetFilters() {
    patchParams({ status: null, page: null });
  }

  function selectView(next: View) {
    setView(next);
  }

  const counts = countsQuery.data;
  // T23: одна строка на заявку (~36px) — номер у заказчика и товар отдельными
  // колонками, наш порядковый номер — в подсказке; раньше вторая строка под ФИО.
  // Колонки — как в списке CRM (решение владельца 23.11.2026). Что сделать,
  // сколько ждёт и «оператор изменил статус» — второй строкой под статусом.
  const columns = [
    { key: "number", title: "id" },
    { key: "point", title: "Точка продаж" },
    { key: "client", title: "Клиент" },
    { key: "goods", title: "Продукт" },
    { key: "term", title: "Срок", num: true },
    { key: "amount", title: "Сумма", num: true },
    { key: "applications", title: "Заявок", num: true },
    { key: "decided", title: "Время принятия" },
    { key: "status", title: "Статус" },
    { key: "menu", title: "Действия" },
  ];
  const views = Object.keys(VIEW_LABELS) as View[];

  // Строка целиком — ссылка на заявку; Ctrl/⌘ — в новой вкладке. Клики по
  // ссылке и меню «⋮» строка не перехватывает.
  function openRow(e: React.MouseEvent, id: string) {
    if ((e.target as HTMLElement).closest("a, button, [role='menu']")) return;
    if (window.getSelection()?.toString()) return; // выделяли текст — не открываем
    const url = `/applications/${id}`;
    if (e.ctrlKey || e.metaKey) window.open(url, "_blank");
    else navigate(url);
  }

  return (
    <section>
      <PageHeader
        title="Заявки"
        actions={
          CREATE_ROLES.includes(employee?.role ?? "") ? (
            <Link className="btn btn-primary" to="/applications/new">
              Новая заявка
            </Link>
          ) : undefined
        }
      />

      {/* Панель списка (отзыв 24.11.2026): вкладки и поиск — одной строкой,
          фильтры — сразу видны, по клику, без раскрывашки «Ещё фильтры». */}
      <div className="list-bar">
        <div className="chips" role="group" aria-label="Быстрые фильтры">
          {views.map((key) => (
            <span key={key} className="chips__item">
              {key === "all" && <span className="chips__sep" aria-hidden="true" />}
              <button
                type="button"
                className={`chip${view === key ? " chip--active" : ""}`}
                aria-pressed={view === key}
                onClick={() => selectView(key)}
              >
                {VIEW_LABELS[key]}
                {counts && counts[key] != null && (
                  <span className={`chip-count${chipCountTone(key, counts[key] ?? 0)}`}>
                    <span className="sr-only"> · </span>
                    {counts[key]}
                  </span>
                )}
              </button>
            </span>
          ))}
        </div>
        <div className="list-filters" role="group" aria-label="Фильтры">
          <label className={`fpill fpill--select${filters.status ? " fpill--on" : ""}`}>
            <span className="fpill__label">Статус</span>
            <select value={filters.status} onChange={(e) => updateFilters({ status: e.target.value })}>
              <option value="">любой</option>
              <option value="awaiting_data">{applicationStatusLabel("awaiting_data")}</option>
              <option value="to_operator">{applicationStatusLabel("to_operator")}</option>
              <option value="awaiting_bki">{applicationStatusLabel("awaiting_bki")}</option>
              <option value="gray_zone">{applicationStatusLabel("gray_zone")}</option>
              <option value="approved">{applicationStatusLabel("approved")}</option>
              <option value="rejected_a,rejected_b">Отказ</option>
              <option value="ocr_failed">{applicationStatusLabel("ocr_failed")}</option>
            </select>
          </label>
          {hasFilters && (
            <button type="button" className="btn-link list-filters__reset" onClick={resetFilters}>
              Сбросить
            </button>
          )}
        </div>
        <div className="list-bar__search">
          <SearchInput
            value={search}
            onChange={(value) => {
              setSearch(value);
              // Ищем по всем заявкам, а не только в выбранной вкладке.
              if (value.trim() && view !== "all") setView("all");
              else setPage(1);
            }}
            placeholder="ФИО, телефон, № заявки или паспорт"
            label="Поиск заявок"
          />
        </div>
      </div>


      {query.isLoading && <LoadingState />}
      {query.isError && <ErrorState message="Не удалось загрузить список заявок." onRetry={() => void query.refetch()} />}
      {query.data && query.data.items.length === 0 && (
        <EmptyState
          title={view === "new" && !q && !hasFilters ? "Всё решено — можно отдыхать" : "Заявок не нашлось"}
          action={
            view !== "all" || hasFilters ? (
              <button
                className="btn"
                onClick={() => patchParams({ status: null, page: null, view: "all" })}
              >
                Показать все заявки
              </button>
            ) : undefined
          }
        />
      )}

      {query.data && query.data.items.length > 0 && (
        <div className="crm-card">
        <table className="table table--list table--crm">
          <thead>
            <tr>
              {columns.map((column) => (
                <th key={column.key} className={column.num ? "num" : undefined}>
                  {column.title}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {query.data.items.map((item) => {
              const leaving = view === "new" && item.new_linger_since && item.new_linger_until ? item : null;
              const shown = statusView(item.status, item.crm_decision);
              return (
              <tr
                key={item.id}
                className={`crm-row crm-row--${shown.stripe}${leaving ? " crm-row--leaving" : ""}`}
                onClick={(e) => openRow(e, item.id)}
              >
                <td className="cell-id" title={`Заявка №${item.number}`}>
                  {item.source === "manual" ? (
                    <>
                      {item.number}
                      <span className="crm-tag">вручную</span>
                    </>
                  ) : (
                    item.external_id
                  )}
                </td>
                <td className="cell-ellipsis muted" title={item.sales_point ?? undefined}>
                  {item.sales_point ?? "—"}
                </td>
                <td className="cell-ellipsis cell-client">
                  <Link to={`/applications/${item.id}`}>{item.client_name ?? "—"}</Link>
                </td>
                <td className="cell-ellipsis" title={item.goods_name}>
                  {item.goods_name && item.goods_name !== "—" ? item.goods_name : "—"}
                </td>
                {/* До «Рассмотреть» сделки ещё нет (нули-заглушки) — прочерк, не «0 ₽». */}
                <td className="num">{item.term_months > 0 ? item.term_months : "—"}</td>
                <td className="num cell-amount">{Number(item.goods_price) > 0 ? `${formatAmount(item.goods_price)} ₽` : "—"}</td>
                <td className="num" title="Сколько заявок у этого человека в системе">{item.application_count}</td>
                <td className="muted" title={item.decided_at ? formatDateTime(item.decided_at) : undefined}>
                  {item.decided_at ? formatShortDateTime(item.decided_at) : "—"}
                </td>
                <td className="cell-status">
                  <div className="status-stack">
                    <div className="status-stack__main">
                      {shown.crm ? (
                        <CrmVerdict decision={shown.crm} />
                      ) : (
                        <span className={`status-pill status-pill--${shown.ours!.tone}`}>{shown.ours!.label}</span>
                      )}
                      {leaving && (
                        <LeaveTimer since={leaving.new_linger_since!} until={leaving.new_linger_until!} now={now} />
                      )}
                    </div>
                    {shown.crm && shown.ours && (
                      <span className="status-ours" title="Решение нашей системы — CRM решила иначе">
                        <span className={`status-ours__dot status-ours__dot--${shown.ours.tone}`} aria-hidden="true" />
                        <span className="status-ours__label">Наше:</span> {shown.ours.label.toLowerCase()}
                      </span>
                    )}
                    {!item.crm_decision && item.has_override && item.override_matches_system === false && (
                      <span className="cell-status__sub" title="Итог оператора не совпадает с последним решением системы">
                        Оператор изменил статус
                      </span>
                    )}
                  </div>
                </td>
                <td className="cell-menu">
                  <RowMenu
                    id={item.id}
                    number={item.number}
                    canEdit={CREATE_ROLES.includes(employee?.role ?? "")}
                    canDelete={employee?.role === "admin"}
                  />
                </td>
              </tr>
              );
            })}
          </tbody>
        </table>
        </div>
      )}

      {query.data && (
        <Pagination page={page} pageSize={PAGE_SIZE} total={query.data.total} onPage={setPage} />
      )}
    </section>
  );
}

// Текущее время, обновляется раз в ms (null — не обновляется): кольцо
// «скоро уйдёт» в «Новых» убывает без перезагрузки.
function useNow(ms: number | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (ms == null) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), ms);
    return () => window.clearInterval(timer);
  }, [ms]);
  return now;
}

// Кольцо-таймер у заявки, которая скоро уйдёт из «Не решены» (итог уже
// есть): плавно убывает до нуля, внутри — сколько минут осталось.
function LeaveTimer({ since, until, now }: { since: string; until: string; now: number }) {
  const start = new Date(since).getTime();
  const end = new Date(until).getTime();
  const total = Math.max(1, end - start);
  const elapsed = Math.min(total, Math.max(0, now - start));
  const minutesLeft = Math.max(0, Math.ceil((end - now) / 60_000));
  const r = 9;
  const length = 2 * Math.PI * r;
  const hint = minutesLeft <= 1 ? "Уйдёт в «Решены» меньше чем через минуту" : `Уйдёт в «Решены» через ${minutesLeft} мин`;
  return (
    <span
      className={`leave-timer${minutesLeft <= 2 ? " leave-timer--soon" : ""}`}
      title={hint}
      aria-label={hint}
      role="img"
    >
      <svg viewBox="0 0 22 22" aria-hidden="true">
        <circle className="leave-timer__track" cx="11" cy="11" r={r} />
        <circle
          className="leave-timer__left"
          cx="11"
          cy="11"
          r={r}
          transform="rotate(-90 11 11)"
          style={{
            strokeDasharray: length,
            ["--ring" as string]: `${length}`,
            animationDuration: `${total}ms`,
            animationDelay: `-${elapsed}ms`,
          }}
        />
      </svg>
      <span className="leave-timer__num" aria-hidden="true">{minutesLeft}</span>
    </span>
  );
}

// «⋮» у строки — действия с заявкой, как в списке CRM. Меню «плавает»
// поверх страницы (position: fixed): таблица в рамке с прокруткой и иначе
// его обрезает. У нижнего края экрана открывается вверх.
function RowMenu({
  id,
  number,
  canEdit,
  canDelete,
}: {
  id: string;
  number: number;
  canEdit: boolean;
  canDelete: boolean;
}) {
  const [place, setPlace] = useState<React.CSSProperties | null>(null);
  const [deleting, setDeleting] = useState(false);
  const open = place !== null;
  const ref = useRef<HTMLDivElement>(null);
  const anchor = useRef<{ el: HTMLElement; top: number; left: number } | null>(null);
  const navigate = useNavigate();
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setPlace(null);
    };
    // Прокрутили так, что «⋮» сдвинулась, — меню отстало бы от кнопки: закрываем.
    const hide = () => {
      const a = anchor.current;
      const r = a?.el.getBoundingClientRect();
      if (!a || !r || Math.abs(r.top - a.top) > 2 || Math.abs(r.left - a.left) > 2) setPlace(null);
    };
    document.addEventListener("mousedown", close);
    window.addEventListener("scroll", hide, true);
    window.addEventListener("resize", hide);
    return () => {
      document.removeEventListener("mousedown", close);
      window.removeEventListener("scroll", hide, true);
      window.removeEventListener("resize", hide);
    };
  }, [open]);

  function toggle(e: React.MouseEvent<HTMLButtonElement>) {
    if (open) return setPlace(null);
    const r = e.currentTarget.getBoundingClientRect();
    anchor.current = { el: e.currentTarget, top: r.top, left: r.left };
    const right = window.innerWidth - r.right;
    setPlace(
      window.innerHeight - r.bottom < 120
        ? { position: "fixed", right, bottom: window.innerHeight - r.top + 4 }
        : { position: "fixed", right, top: r.bottom + 4 },
    );
  }
  return (
    <div className="row-menu" ref={ref}>
      <button
        type="button"
        className="row-menu__btn"
        aria-label="Действия с заявкой"
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={toggle}
      >
        ⋮
      </button>
      {open && (
        <div className="row-menu__list" role="menu" style={place ?? undefined}>
          <button type="button" role="menuitem" onClick={() => navigate(`/applications/${id}`)}>
            Открыть заявку
          </button>
          {canEdit && (
            <button type="button" role="menuitem" onClick={() => navigate(`/applications/${id}/edit`)}>
              Изменить анкету
            </button>
          )}
          {canDelete && (
            <button
              type="button"
              role="menuitem"
              className="row-menu__danger"
              onClick={() => {
                setPlace(null);
                setDeleting(true);
              }}
            >
              Удалить заявку
            </button>
          )}
        </div>
      )}
      {canDelete && (
        <DeleteApplicationDialog
          applicationId={id}
          number={number}
          open={deleting}
          onClose={() => setDeleting(false)}
          onDeleted={() => setDeleting(false)}
        />
      )}
    </div>
  );
}
