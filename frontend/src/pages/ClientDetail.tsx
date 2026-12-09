import { useQuery } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client";
import { BackLink, ErrorState, LoadingState } from "../components/ui";
import { applicationStatusLabel, applicationTone, checkResultLabel, sourceMeta } from "../lib/labels";
import { formatAmount, formatDate, formatDateTime, formatPersonName } from "../lib/format";

// Карточка клиента (редизайн 01.12.2026): ФИО крупно, под ним дата рождения
// и телефон; цифры по заявкам — одной строкой; ниже — заявки таблицей, как
// в списке заявок. Без аватаров и плашек.
// Проверки (03.12.2026): последний ответ каждого источника по всем заявкам
// человека — заявителем или поручителем; у ФССП и банкротства — «устарело».
export function ClientDetailPage() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const location = useLocation();

  const query = useQuery({
    queryKey: ["client", id],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/clients/{client_id}", {
        params: { path: { client_id: id! } },
      });
      if (error) throw error;
      return data;
    },
    enabled: Boolean(id),
  });

  const checksQuery = useQuery({
    queryKey: ["client", id, "checks"],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/clients/{client_id}/checks", {
        params: { path: { client_id: id! } },
      });
      if (error) throw error;
      return data.items;
    },
    enabled: Boolean(id),
  });

  if (query.isLoading) return <LoadingState />;
  if (query.isError || !query.data) return <ErrorState message="Не удалось загрузить клиента." />;

  const client = query.data;
  const apps = client.applications;
  const tones = apps.map((a) => applicationTone(a.status));
  const count = (tone: string) => tones.filter((t) => t === tone).length;
  const lastAt = apps.length > 0 ? apps.map((a) => a.submitted_at).sort().at(-1)! : null;

  function openRow(e: React.MouseEvent, appId: string) {
    if ((e.target as HTMLElement).closest("a, button")) return;
    if (window.getSelection()?.toString()) return;
    const url = `/applications/${appId}`;
    if (e.ctrlKey || e.metaKey) window.open(url, "_blank");
    else navigate(url);
  }

  return (
    <section>
      {/* Пришли из заявки («Анкета») или из списка — «Назад» туда же;
          открыли по прямой ссылке — к списку клиентов. */}
      {location.key === "default" ? (
        <BackLink to="/clients" label="Клиенты" />
      ) : (
        <BackLink onClick={() => navigate(-1)} />
      )}

      <header className="cl-head">
        <h1>{formatPersonName(client.name)}</h1>
        <p className="cl-head__meta">
          <span>{client.birth_date ? `${formatDate(client.birth_date)} г. р.` : "дата рождения не указана"}</span>
          <span>{client.phone ?? "телефона нет"}</span>
        </p>
      </header>

      <dl className="cl-stats">
        <div>
          <dt>Заявок</dt>
          <dd>{apps.length}</dd>
        </div>
        <div>
          <dt>Одобрено</dt>
          <dd className={count("approve") > 0 ? "text-ok" : undefined}>{count("approve")}</dd>
        </div>
        <div>
          <dt>Отказов</dt>
          <dd className={count("reject") > 0 ? "text-bad" : undefined}>{count("reject")}</dd>
        </div>
        <div>
          <dt>Последняя</dt>
          <dd>{lastAt ? formatDateTime(lastAt) : "—"}</dd>
        </div>
      </dl>

      <h2 className="cl-section">Заявки</h2>
      {apps.length === 0 ? (
        <p className="muted">Заявок нет.</p>
      ) : (
        <div className="crm-card">
          <table className="table table--list table--crm">
            <thead>
              <tr>
                <th>Заявка</th>
                <th>Подана</th>
                <th>Откуда</th>
                <th>Итог</th>
              </tr>
            </thead>
            <tbody>
              {apps.map((a, i) => (
                <tr key={a.id} className={`crm-row crm-row--${tones[i]}`} onClick={(e) => openRow(e, a.id)}>
                  <td className="cell-client">
                    <Link to={`/applications/${a.id}`}>№{a.number}</Link>
                  </td>
                  <td>{formatDateTime(a.submitted_at)}</td>
                  <td className="muted">{a.external_id.startsWith("manual-") ? "заведена вручную" : `CRM ${a.external_id}`}</td>
                  <td className="cell-status">
                    <span className={`status-pill status-pill--${tones[i]}`}>{applicationStatusLabel(a.status)}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <h2 className="cl-section cl-section--next">Проверки</h2>
      {checksQuery.isLoading ? (
        <p className="muted">Загружаем…</p>
      ) : checksQuery.isError ? (
        <p className="muted">Не удалось загрузить проверки.</p>
      ) : (checksQuery.data ?? []).length === 0 ? (
        <p className="muted">Проверок нет.</p>
      ) : (
        <div className="crm-card">
          <table className="table table--list table--crm">
            <thead>
              <tr>
                <th>Проверка</th>
                <th>Итог</th>
                <th>Когда</th>
                <th>Заявка</th>
              </tr>
            </thead>
            <tbody>
              {checksQuery.data!.map((c) => (
                <tr key={c.source}>
                  <td>
                    {sourceMeta(c.source).label}
                    {c.subject_type === "guarantor" && <span className="muted"> · поручителем</span>}
                  </td>
                  <td className={c.status === "hit" ? "text-bad" : c.status === "ok" ? "text-ok" : undefined}>
                    {checkResultText(c)}
                  </td>
                  <td>
                    {formatDate(c.checked_at)}
                    {c.stale && (
                      <span className="stale-pill" title="Можно перепроверить в новой заявке">
                        устарело
                      </span>
                    )}
                  </td>
                  <td>
                    <Link to={`/applications/${c.application_id}`}>№{c.application_number}</Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// Итог проверки словами; у ФССП с долгом — сумма.
function checkResultText(c: { source: string; status: string; parsed?: Record<string, unknown> | null }): string {
  const label = checkResultLabel(c.source, c.status);
  const total = c.parsed?.fssp_total_amount;
  if (c.source === "fssp" && c.status === "hit" && typeof total === "number" && total > 0) {
    return `${label} · ${formatAmount(total)} ₽`;
  }
  return label;
}
