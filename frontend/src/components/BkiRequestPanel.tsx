import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { RecheckButton, Spinner } from "./ui";
import type { components } from "../api/schema";

type ReportType = components["schemas"]["BkiReportTypeOut"];
type Order = components["schemas"]["BkiOrderOut"];

// Запрос в БКИ платный — только по кнопке (решение владельца). Кнопки — прямо
// в плитке «Кредитная история» блока «Проверки» (16.11.2026): без отдельной
// карточки и пояснений — итог отчёта уже написан в плитке над кнопками.
export function BkiRequestPanel({
  applicationId,
  types,
  order,
  canOperate,
  retry = false,
  hasReport = false,
  noConsent = false,
  reportOnly = false,
}: {
  applicationId: string;
  types: ReportType[];
  order: Order | null | undefined;
  canOperate: boolean;
  /** Решение уже было — запрос повторный. */
  retry?: boolean;
  /** Отчёт уже запрашивали — подпись «ещё раз», иначе «Запросить отчёт». */
  hasReport?: boolean;
  /** Согласия на КИ нет — заказывая, сотрудник его подтверждает. */
  noConsent?: boolean;
  /** Отчёт только для просмотра — решение по заявке не меняется. */
  reportOnly?: boolean;
}) {
  const queryClient = useQueryClient();
  const mutation = useMutation({
    mutationFn: async (reportType: string) => {
      const { data, error } = await api.POST("/api/applications/{application_id}/bki-request", {
        params: { path: { application_id: applicationId } },
        body: { report_type: reportType },
      });
      if (error) throw error;
      return data;
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["application", applicationId] }),
  });

  const pending = order?.pending && !retry ? order : null;
  // Отчёт уже есть — кнопки заказа свёрнуты в значок «запросить заново».
  const [expanded, setExpanded] = useState(false);

  if (pending) {
    return (
      <p className="bki-act bki-act__pending" data-testid="bki-request" role="status">
        <Spinner />
        Заказан {pending.label.toLowerCase()} отчёт — ждём ответа бюро
      </p>
    );
  }
  if (!canOperate) return null;
  if (hasReport && (retry || reportOnly) && !expanded) {
    return <RecheckButton label="Запросить отчёт заново" onClick={() => setExpanded(true)} />;
  }
  if (types.length === 0) {
    return (
      <p className="alert" role="alert" data-testid="bki-request">
        В правилах нет видов отчёта БКИ — администратору: «Правила и пороги» → принять версию из файла.
      </p>
    );
  }
  return (
    <div className="bki-act" data-testid="bki-request">
      <span className="bki-act__label">{hasReport ? "Запросить ещё раз" : "Запросить отчёт"}</span>
      <div className="bki-act__buttons">
        {/* Первый вид — основной; остальные дороже и нужны редко — не выделены. */}
        {types.map((t, i) => (
          <button
            key={t.code}
            type="button"
            className={i === 0 ? "btn btn-primary btn-small" : "btn btn-small"}
            disabled={mutation.isPending}
            onClick={() => mutation.mutate(t.code)}
          >
            {mutation.isPending && mutation.variables === t.code && <Spinner />}
            {t.label}
          </button>
        ))}
      </div>
      {reportOnly && (
        <p className="bki-act__note" data-testid="bki-report-only">
          Решение по заявке не изменится — отчёт только для просмотра.
        </p>
      )}
      {noConsent && (
        <p className="bki-act__note" data-testid="bki-no-consent">
          Согласия на КИ от CRM нет — запрашивая отчёт, вы подтверждаете, что согласие клиента есть.
        </p>
      )}
      {mutation.isError && (
        <p className="alert" role="alert">
          {(mutation.error as { detail?: string })?.detail ?? "Не удалось заказать отчёт"}
        </p>
      )}
    </div>
  );
}
