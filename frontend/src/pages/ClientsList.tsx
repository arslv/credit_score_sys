import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { api } from "../api/client";
import { EmptyState, ErrorState, LoadingState, PageHeader, Pagination, SearchInput, useDebounced } from "../components/ui";
import { formatDate, formatPersonName, formatShortDateTime, plural } from "../lib/format";
import { applicationStatusLabel, applicationTone } from "../lib/labels";

const PAGE_SIZE = 25;

// Портфель → Клиенты (редизайн 01.12.2026): таблица в стиле списка заявок —
// ФИО, дата рождения, телефон, сколько заявок, когда последняя и её итог.
// Строка целиком ведёт в карточку клиента.
export function ClientsListPage() {
  const navigate = useNavigate();
  const [page, setPage] = useState(1);
  // Поиск (решение владельца 16.11.2026): ФИО, телефон, ИНН, номер паспорта.
  const [search, setSearch] = useState("");
  const q = useDebounced(search.trim());

  const query = useQuery({
    queryKey: ["clients", page, q],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/clients", {
        params: { query: { page, page_size: PAGE_SIZE, q: q || undefined } },
      });
      if (error) throw error;
      return data;
    },
  });

  function openRow(e: React.MouseEvent, id: string) {
    if ((e.target as HTMLElement).closest("a, button")) return;
    if (window.getSelection()?.toString()) return;
    const url = `/clients/${id}`;
    if (e.ctrlKey || e.metaKey) window.open(url, "_blank");
    else navigate(url);
  }

  const total = query.data?.total;

  return (
    <section>
      <PageHeader
        title="Клиенты"
        actions={
          total != null ? (
            <span className="page-count">
              {total} {plural(total, "клиент", "клиента", "клиентов")}
            </span>
          ) : undefined
        }
      />

      <div className="list-bar list-bar--start">
        <div className="list-bar__search">
          <SearchInput
            value={search}
            onChange={(value) => {
              setSearch(value);
              setPage(1);
            }}
            placeholder="ФИО, телефон, ИНН или паспорт"
            label="Поиск клиентов"
          />
        </div>
      </div>

      {query.isLoading && <LoadingState />}
      {query.isError && <ErrorState message="Не удалось загрузить список клиентов." onRetry={() => void query.refetch()} />}
      {query.data && query.data.items.length === 0 && (
        <EmptyState
          title={q ? "Никого не нашли" : "Клиентов пока нет"}
          hint={q ? "Проверьте написание или ищите по телефону." : "Клиент появляется после проверки паспорта по первой заявке."}
        />
      )}

      {query.data && query.data.items.length > 0 && (
        <div className="crm-card">
          <table className="table table--list table--crm">
            <thead>
              <tr>
                <th>Клиент</th>
                <th>Дата рождения</th>
                <th>Телефон</th>
                <th className="num">Заявок</th>
                <th>Последняя заявка</th>
                <th>Итог</th>
              </tr>
            </thead>
            <tbody>
              {query.data.items.map((item) => {
                const tone = item.last_status ? applicationTone(item.last_status) : "progress";
                return (
                  <tr key={item.id} className={`crm-row crm-row--${tone}`} onClick={(e) => openRow(e, item.id)}>
                    <td className="cell-ellipsis cell-client cl-name">
                      <Link to={`/clients/${item.id}`} title={formatPersonName(item.name)}>
                        {formatPersonName(item.name)}
                      </Link>
                    </td>
                    <td className="muted">{item.birth_date ? formatDate(item.birth_date) : "—"}</td>
                    <td className="cl-phone">{item.phone ?? "—"}</td>
                    <td className="num">{item.applications_count}</td>
                    <td className="muted">{item.last_submitted_at ? formatShortDateTime(item.last_submitted_at) : "—"}</td>
                    <td className="cell-status">
                      {item.last_status ? (
                        <span className={`status-pill status-pill--${tone}`}>{applicationStatusLabel(item.last_status)}</span>
                      ) : (
                        "—"
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {query.data && <Pagination page={page} pageSize={PAGE_SIZE} total={query.data.total} onPage={setPage} />}
    </section>
  );
}
