import { useEffect, useRef, useState, type ReactNode } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { api } from "../api/client";
import type { components } from "../api/schema";
import { useAuth } from "../auth/AuthProvider";
import { AiAnalysis } from "../components/AiAnalysis";
import { Badge } from "../components/Badge";
import { ChecksOverview, subjectKey, type GuarantorInfo } from "../components/ChecksOverview";
import { ClientRatingPanel } from "../components/ClientRating";
import { NextSteps, type Step } from "../components/NextSteps";
import { FedresursPanel } from "../components/FedresursPanel";
import { BkiRequestPanel } from "../components/BkiRequestPanel";
import { BlacklistAddButton } from "../components/BlacklistAddButton";
import { DeleteApplicationButton } from "../components/DeleteApplication";
import { FsspPanel } from "../components/FsspPanel";
import { SnapshotHistory } from "../components/SnapshotHistory";
import { SourceBadge } from "../components/SourceBadge";
import { BackLink, ErrorState, LoadingState, RecheckButton } from "../components/ui";
import { ageYears, clientRows, dealRows, latestStageBPayload, ocrValue } from "../lib/card";
import { explainDecision } from "../lib/explain";
import { formatAmount, formatDate, formatDateTime, formatPersonName } from "../lib/format";
import {
  actorTypeLabel,
  applicationStatusLabel,
  checkResultLabel,
  decisionOutcomeLabel,
  documentKindLabel,
  humanizeFieldPath,
  statusTone,
  subjectTypeLabel,
} from "../lib/labels";

type CheckRow = components["schemas"]["CheckOut"];

// Проверка из подробного отчёта бюро — рядом с нашей, с этой пометкой; наша
// проверка — без пометки (решение владельца: обе видны, в решение входит наша).
function BkiTag() {
  return (
    <span className="bki-tag" title="Проверка из отчёта бюро кредитных историй, не наша">
      БКИ
    </span>
  );
}


function verdictTone(outcome: string | undefined): string {
  if (outcome === "approve") return "pf-verdict--ok";
  if (outcome === "reject") return "pf-verdict--bad";
  if (outcome === "manual_review") return "pf-verdict--warn";
  return "pf-verdict--wait";
}

// Инициалы для аватара: первые буквы фамилии и имени.
function initials(name: string | null): string {
  if (!name) return "?";
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]!.toUpperCase())
    .join("");
}

export function ApplicationDetailPage() {
  const { id } = useParams<{ id: string }>();
  const { employee } = useAuth();
  const queryClient = useQueryClient();
  const [openDocumentId, setOpenDocumentId] = useState<string | null>(null);
  // Повтор ИНН идёт в фоне (налоговая отвечает минутами): id прежней строки
  // проверки, пока не появится новая, — значок крутится, карточка опрашивается.
  const [retryWaiting, setRetryWaiting] = useState<Record<string, number>>({});
  const location = useLocation();
  const profileRef = useRef<HTMLDetailsElement>(null);

  const query = useQuery({
    queryKey: ["application", id],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/applications/{application_id}", {
        params: { path: { application_id: id! } },
      });
      if (error) throw error;
      return data;
    },
    enabled: Boolean(id),
    // Отчёт БКИ заказан — решение придёт фоновой задачей, обновляем карточку.
    // Заказан отчёт БКИ — опрашиваем, пока не придёт итог (заявка при этом
    // успевает побыть и в awaiting_bki, и в stage_b — pending учитывает оба).
    refetchInterval: (q) =>
      q.state.data?.bki_order?.pending || Object.keys(retryWaiting).length > 0 ? 3000 : false,
  });

  // ФССП и банкротство человека из его прошлых заявок (решение владельца
  // 03.12.2026) — показываем с датой, пока в этой заявке их не прошли. Ключ
  // под ["application", id] — обновляется вместе с карточкой.
  const priorQuery = useQuery({
    queryKey: ["application", id, "person-checks"],
    queryFn: async () => {
      const { data, error } = await api.GET("/api/applications/{application_id}/person-checks", {
        params: { path: { application_id: id! } },
      });
      if (error) throw error;
      return data.items;
    },
    enabled: Boolean(id),
  });

  const retryMutation = useMutation({
    mutationFn: async (checkId: string) => {
      const { data, error } = await api.POST(
        "/api/applications/{application_id}/checks/{check_id}/retry",
        { params: { path: { application_id: id!, check_id: checkId } } },
      );
      if (error) throw error;
      return data;
    },
    onSuccess: (data, checkId) => {
      if (data?.queued) setRetryWaiting((prev) => ({ ...prev, [checkId]: Date.now() }));
      void queryClient.invalidateQueries({ queryKey: ["application", id] });
    },
  });

  // Ждём фоновый повтор, пока прежняя строка проверки остаётся последней по
  // своему источнику; появилась новая (или прошло 6 минут) — перестаём.
  useEffect(() => {
    const checks = query.data?.checks;
    if (!checks || Object.keys(retryWaiting).length === 0) return;
    const latestIds = new Set<string>();
    const latest = new Map<string, string>();
    for (const c of checks) latest.set(`${c.source}|${c.subject_type}|${c.subject_id ?? ""}`, c.id);
    for (const value of latest.values()) latestIds.add(value);
    const now = Date.now();
    const still = Object.fromEntries(
      Object.entries(retryWaiting).filter(([checkId, since]) => latestIds.has(checkId) && now - since < 6 * 60_000),
    );
    if (Object.keys(still).length !== Object.keys(retryWaiting).length) setRetryWaiting(still);
  }, [query.data, retryWaiting]);

  // «Анкета» в списке заявок ведёт сюда с #anketa — раскрываем раздел и
  // прокручиваем к нему (09.12.2026).
  const loaded = Boolean(query.data);
  useEffect(() => {
    if (loaded && location.hash === "#anketa") openProfile();
  }, [loaded, location.hash]);

  function openProfile() {
    const el = profileRef.current;
    if (!el) return;
    el.open = true;
    el.scrollIntoView({ block: "start" });
  }

  if (query.isLoading) return <LoadingState />;
  if (query.isError || !query.data) {
    return <ErrorState message="Не удалось загрузить заявку." onRetry={() => void query.refetch()} />;
  }

  const app = query.data;
  // T23: ролей три — повтор проверки у admin, ФССП у admin и operator.
  const canRetry = employee?.role === "admin";
  const canOperateFssp = employee?.role === "operator" || employee?.role === "admin";
  const retry = (checkId: string) => retryMutation.mutate(checkId);

  const findLatestCheck = (
    source: "fssp" | "fedresurs" | "fns_inn", subjectType: "applicant" | "guarantor", subjectId: string | null,
  ) => {
    const matches = app.checks.filter(
      (c) => c.source === source && c.subject_type === subjectType && (c.subject_id ?? null) === subjectId,
    );
    if (matches.length === 0) return null;
    return matches.reduce((latest, c) => (c.started_at > latest.started_at ? c : latest));
  };

  const latestDecision = app.decisions.length > 0 ? app.decisions[app.decisions.length - 1]! : null;
  const stageB = latestStageBPayload(app.external_snapshots);
  const explanation = latestDecision ? explainDecision(latestDecision) : null;


  const visibleChecks = app.checks.filter((c) => c.source !== "mvd");
  const bureauChecks = app.bureau_checks ?? [];
  const bureauLatest = bureauChecks.filter(
    (b, i) => !bureauChecks.slice(i + 1).some((n) => n.source === b.source && n.subject_type === b.subject_type),
  );
  const bureauFor = (source: string) => bureauLatest.filter((b) => b.source === source);

  // Ручные проверки (ФССП, банкротство) — кнопками под своей строкой в
  // «Проверках»; что осталось сделать по заявке — табло «Что сделать дальше»
  // (08.12.2026) рядом, с переходом к строке.
  const manualSubjects: { type: "applicant" | "guarantor"; id: string | null; label: string }[] = [
    { type: "applicant", id: null, label: "заявителя" },
    ...(app.has_guarantor && app.guarantor_id
      ? [{ type: "guarantor" as const, id: app.guarantor_id, label: "поручителя" }]
      : []),
  ];
  // ФССП пройден — есть результат (найдено / не найдено); недоступность сайта
  // или ошибка — не пройден. Банкротство — есть отметка сотрудника.
  const fsspPassed = (c: CheckRow | null) => c?.status === "ok" || c?.status === "hit";
  const priorChecks = priorQuery.data ?? [];
  const hasPrior = (source: string, s: { type: string; id: string | null }) =>
    priorChecks.some((p) => p.source === source && p.subject_type === s.type && (p.subject_id ?? null) === s.id);
  const manualState = manualSubjects.map((s) => {
    const fssp = findLatestCheck("fssp", s.type, s.id);
    const fed = findLatestCheck("fedresurs", s.type, s.id);
    return { ...s, fssp, fed, fsspDone: fsspPassed(fssp), fedDone: Boolean(fed) };
  });
  // Заведена вручную в админке — в CRM её нет, решения туда не уходят.
  const manual = app.source === "manual";
  // Стадия Б ждёт, пока сотрудник закажет отчёт БКИ (запрос платный).
  const bkiWaiting = app.status === "awaiting_bki";
  // Отчёт БКИ можно запросить заново — после любого решения по отчёту (серая
  // зона, отказ, одобрение; решение владельца 16.11.2026).
  const bkiRetry = app.bki_request_state === "retry";
  // Отчёт «только посмотреть» — у заявки без решения по отчёту (05.12.2026).
  const bkiReportOnly = app.bki_request_state === "report_only";

  const clientBlock = clientRows({
    clientName: app.client_name,
    phone: (app.profile?.phone as string | undefined) ?? null,
    ocrFields: app.ocr_result?.fields ?? null,
    stageB,
    now: new Date(),
  });
  const dealBlock = dealRows({
    goodsName: app.goods_name,
    goodsPrice: app.goods_price,
    goodsCategory: app.goods_category,
    downPayment: app.down_payment,
    termMonths: app.term_months,
    approvedAmount: latestDecision?.approved_amount ?? null,
    approvedTerm: latestDecision?.approved_term ?? null,
    approvedDownPay: latestDecision?.required_down_pay ?? null,
    installmentPayment: latestDecision?.installment_payment ?? null,
    installmentSource: latestDecision?.installment_payment_source ?? null,
  });

  // Поиск на Федресурсе: ИНН (если ФНС его нашла — точное совпадение) или ФИО;
  // дата рождения — чтобы сверить найденного однофамильца.
  const innOf = (subjectType: "applicant" | "guarantor", subjectId: string | null) => {
    const inn = findLatestCheck("fns_inn", subjectType, subjectId)?.parsed?.inn;
    if (typeof inn === "string" && inn) return inn;
    // Наш ФНС ИНН не нашёл — берём из подробного отчёта бюро (только заявитель).
    if (subjectType !== "applicant") return null;
    const fromBureau = bureauFor("fns_inn")[0]?.parsed?.inn;
    return typeof fromBureau === "string" && fromBureau ? fromBureau : null;
  };
  const birthText = (birth: string | null | undefined) => (birth ? formatDate(birth) : null);
  const guarantorName = app.guarantor_profile
    ? formatPersonName(
        [app.guarantor_profile.last_name, app.guarantor_profile.first_name, app.guarantor_profile.middle_name]
          .filter((part) => typeof part === "string" && part)
          .join(" "),
      )
    : null;

  // Профиль клиента: возраст из паспорта, отметки, анкета без ФИО (оно в заголовке).
  const birthDate = ocrValue(app.ocr_result?.fields ?? null, "birth_date");
  const age = birthDate ? ageYears(birthDate, new Date()) : null;
  const guarantorNeeded = (app.client_rating?.guarantor_reasons.length ?? 0) > 0;
  // Почему нужен поручитель — коротко: возраст, прописка…; рейтинг — только
  // если других причин нет (08.12.2026).
  const guarantorReasons = (app.client_rating?.guarantor_reasons ?? []).map((r) => r.reason);
  const specificReasons = guarantorReasons.filter((r) => !r.startsWith("Рейтинг "));
  const guarantorWhy = (specificReasons.length > 0 ? specificReasons : guarantorReasons.map((r) => r.replace(/ \(порог -?\d+\)$/, "")))
    .map((r) => r[0]!.toLowerCase() + r.slice(1))
    .join("; ");
  const profileRows = clientBlock.filter((row) => row.label !== "ФИО");

  // Ручные проверки (16.11.2026) — не отдельной карточкой, а кнопками под
  // своей строкой в «Проверках» → «Долги и банкротство».
  const rowActions: Record<string, ReactNode> = {};
  {
    // Ручные проверки можно пройти заново при любом статусе (решение владельца 16.11.2026).
    for (const s of manualState) {
      const isGuarantor = s.type === "guarantor";
      rowActions[subjectKey("fssp", s.type, s.id)] = (
        <FsspPanel
          applicationId={app.id}
          subjectType={s.type}
          subjectId={s.id}
          latestCheck={s.fssp}
          canOperate={canOperateFssp}
          hasPrior={!s.fsspDone && hasPrior("fssp", s)}
        />
      );
      rowActions[subjectKey("fedresurs", s.type, s.id)] = (
        <FedresursPanel
          applicationId={app.id}
          subjectType={s.type}
          subjectId={s.id}
          fullName={isGuarantor ? guarantorName || null : (app.client_name ?? null)}
          birthDate={
            isGuarantor ? birthText(app.guarantor_profile?.birth_date as string | undefined) : birthText(birthDate)
          }
          inn={innOf(s.type, s.id)}
          address={
            isGuarantor
              ? ((app.guarantor_profile?.registration_address as string | undefined) ?? null)
              : (ocrValue(app.ocr_result?.fields ?? null, "registration_address") ?? null)
          }
          latestCheck={s.fed}
          canOperate={canOperateFssp}
          hasPrior={!s.fedDone && hasPrior("fedresurs", s)}
        />
      );
    }
  }

  // Повтор автоматической проверки (ФНС), если источник не ответил или упал —
  // значком в углу её строки в «Проверках» (решение владельца 16.11.2026).
  if (canRetry) {
    const latestCheck = new Map<string, CheckRow>();
    for (const c of app.checks) latestCheck.set(subjectKey(c.source, c.subject_type, c.subject_id), c);
    for (const [key, c] of latestCheck) {
      if (c.can_retry && !rowActions[key]) {
        rowActions[key] = (
          <RecheckButton
            busy={(retryMutation.isPending && retryMutation.variables === c.id) || c.id in retryWaiting}
            onClick={() => retry(c.id)}
          />
        );
      }
    }
  }

  // «Что сделать дальше» (08.12.2026): над «Проверками» — следующее действие
  // крупно (cta) и все шаги чек-листом (title), с переходом к самой проверке.
  const nextSteps: Step[] = [];
  const edit = canOperateFssp ? { to: `/applications/${app.id}/edit` } : {};
  if (app.status === "awaiting_data") {
    nextSteps.push({ key: "passport", state: "todo", title: "Паспорт", cta: "Заполнить паспортные данные", ...edit, actionLabel: "Заполнить" });
  }
  if (latestDecision?.freeze) {
    nextSteps.push({ key: "freeze", state: "todo", title: "Совпадение с перечнем", cta: "Разобрать совпадение с перечнем", to: "/compliance", actionLabel: "Разобрать" });
  }
  if (guarantorNeeded) {
    nextSteps.push(
      app.has_guarantor
        ? { key: "guarantor", state: "done", title: "Поручитель" }
        : { key: "guarantor", state: "todo", title: "Поручитель", cta: "Добавить поручителя", ...edit, actionLabel: "Добавить" },
    );
  }
  for (const s of manualState) {
    const of = s.type === "guarantor" ? " поручителя" : "";
    nextSteps.push(
      {
        key: `fssp-${s.type}`, state: s.fsspDone ? "done" : "todo", title: `ФССП${of}`, cta: `Проверить долги${of} в ФССП`,
        target: `chk-row-${subjectKey("fssp", s.type, s.id)}`, actionLabel: "Проверить",
      },
      {
        key: `fed-${s.type}`, state: s.fedDone ? "done" : "todo", title: `Банкротство${of}`, cta: `Проверить банкротство${of}`,
        target: `chk-row-${subjectKey("fedresurs", s.type, s.id)}`, actionLabel: "Проверить",
      },
    );
    if (s.type === "applicant") {
      // Кредитная история — заявителя, после его долгов (запрос платный).
      const got = Boolean(app.bki_result && ["ok", "no_data"].includes(app.bki_result.status));
      if (got || app.bki_order?.pending || bkiWaiting || bkiRetry || bkiReportOnly) {
        nextSteps.push({
          key: "bki", title: "Кредитная история",
          state: got ? "done" : app.bki_order?.pending ? "wait" : "todo",
          cta: app.bki_order?.pending ? "Запрос кредитной истории отправлен" : "Запросить кредитную историю",
          target: "chk-bki", actionLabel: "Запросить",
        });
      }
    }
  }

  // Поручитель — своим блоком в «Проверках» (08.12.2026).
  const guarantorBirth = app.guarantor_profile?.birth_date as string | undefined;
  const guarantorInfo: GuarantorInfo | null =
    app.has_guarantor && app.guarantor_profile
      ? {
          name: guarantorName || "Поручитель",
          meta: [
            guarantorBirth ? `${ageYears(guarantorBirth, new Date())} лет` : null,
            (app.guarantor_profile.phone as string | undefined) ?? null,
          ].filter((x): x is string => Boolean(x)),
        }
      : guarantorNeeded
        ? { name: null, meta: [] }
        : null;

  const lastOverride = app.manual_overrides.length > 0 ? app.manual_overrides[app.manual_overrides.length - 1]! : null;
  // Оператор CRM уже решил по последнему решению системы (одобрил / отказал)
  // — сверху показываем его итог и цвет, решение системы — строкой ниже.
  const operatorFinal: "approve" | "reject" | null =
    lastOverride && (!latestDecision || lastOverride.created_at >= latestDecision.created_at)
      ? ["approved", "approve"].includes(lastOverride.to_outcome)
        ? "approve"
        : ["rejected", "reject"].includes(lastOverride.to_outcome)
          ? "reject"
          : null
      : null;
  const headerOutcome = operatorFinal ?? latestDecision?.outcome;

  // Причина в шапке — только у отказа и одобрения системы (у серой зоны и
  // «проверки пройдены» её видно по строкам «Проверок»). Показываем и после
  // решения CRM: это причина решения скоринга, рядом с ним.
  const verdictReason =
    latestDecision && latestDecision.outcome !== "manual_review" ? (explanation?.reason ?? null) : null;

  // Продукт для шапки. Наценка, стоимость, тип, партнёр и точка продаж — из
  // анкеты (ручная заявка или /scoring CRM, 07.12.2026). Нет наценки —
  // считаем из платежа решения: стоимость = взнос + платёж × срок (пометку
  // «расчёт» убрали по отзыву 23.11.2026).
  const deal = (stageB?.deal ?? {}) as Record<string, unknown>;
  const dealNum = (key: string) => (deal[key] != null && deal[key] !== "" ? Number(deal[key]) : null);
  const dealText = (key: string) => (typeof deal[key] === "string" && deal[key] ? (deal[key] as string) : "");
  const installment = [...app.decisions].reverse().find((d) => d.installment_payment != null) ?? null;
  const price = Number(app.goods_price);
  const down = Number(app.down_payment);
  const monthlyFromDeal = dealNum("monthly_payment");
  const monthly =
    monthlyFromDeal ?? (installment?.installment_payment != null ? Number(installment.installment_payment) : null);
  const markupGiven = dealNum("markup");
  const totalGiven = dealNum("total_cost");
  const totalCost =
    totalGiven != null && totalGiven > 0
      ? totalGiven
      : markupGiven != null
        ? price + markupGiven
        : monthly != null && app.term_months > 0
          ? down + monthly * app.term_months
          : null;
  // «|| 0» — без «−0 ₽» после округления.
  const rub = (v: number) => `${formatAmount(Math.round(v) || 0)} ₽`;
  // Условия сделки — карточкой рядом с проверками (решение владельца
  // 05.12.2026): сразу видно, что берёт человек, сколько в рассрочку, на какой
  // срок и платёж. Пустые строки не показываем.
  const goodsName = app.goods_name && app.goods_name !== "—" ? app.goods_name : "";
  const goodsKind = [app.goods_category ?? "", dealText("product_type")].filter(Boolean).join(" · ");
  const financed = price > 0 ? (totalCost ?? price) - down : null;
  // Строки — по секциям «что покупает» / «на каких условиях» / «где»
  // (06.12.2026: «секции выделенней — за сколько что»).
  const term = app.term_months > 0 ? app.term_months : null;
  const dealGroups: { title: string; rows: { label: string; value: string; strong?: boolean }[] }[] = [
    {
      title: "Покупка",
      rows: [
        { label: "Цена товара", value: price > 0 ? rub(price) : "" },
        { label: "Первый взнос", value: price > 0 ? rub(down) : "" },
      ],
    },
    {
      title: "Рассрочка",
      rows: [
        // Наценка не бывает меньше нуля (платёж округлён).
        { label: "Наценка", value: totalCost != null && price > 0 ? rub(Math.max(0, totalCost - price)) : "" },
        { label: "Итого с наценкой", value: totalCost != null ? rub(totalCost) : "" },
        {
          label: "Платёж в месяц",
          value: monthly != null ? `${rub(monthly)}${term ? ` × ${term} мес.` : ""}` : "",
          strong: true,
        },
      ],
    },
    {
      title: "Где оформлено",
      rows: [
        { label: "Партнёр", value: dealText("partner") },
        { label: "Точка продаж", value: dealText("sales_point") },
      ],
    },
  ]
    .map((g) => ({ ...g, rows: g.rows.filter((r) => r.value) }))
    .filter((g) => g.rows.length > 0);
  const dealCard = (
    <section className="chk__group deal-card chk__area--deal" aria-label="Условия сделки">
      <header className="chk__group-head">
        <h3 className="chk__group-title">Условия сделки</h3>
      </header>
      <p className="deal-card__goods">{goodsName || "Товар не указан"}</p>
      {goodsKind && <p className="deal-card__kind">{goodsKind}</p>}
      <div className="deal-card__main">
        <span className="deal-card__sum">{financed != null ? rub(Math.max(0, financed)) : "—"}</span>
        <span className="deal-card__terms">
          в рассрочку{term ? ` на ${term} мес.` : ""}
        </span>
      </div>
      {dealGroups.map((group) => (
        <div key={group.title} className="deal-card__group">
          <p className="deal-card__group-title">{group.title}</p>
          <dl className="deal-card__rows">
            {group.rows.map((row) => (
              <div key={row.label} className={row.strong ? "deal-card__row deal-card__row--strong" : "deal-card__row"}>
                <dt>{row.label}</dt>
                <dd>{row.value}</dd>
              </div>
            ))}
          </dl>
        </div>
      ))}
    </section>
  );

  // Редизайн 16.11.2026 (решение владельца): сверху — кто клиент и решение
  // с причиной (одно место), кнопки. Ниже — кредитная история, ручные
  // проверки, рейтинг клиента. Стадии, ряд цифр и ход заявки убраны. Анкета, сделка, проверки таблицей,
  // документы и история — свёрнутыми разделами в самом низу.
  return (
    <div className={headerOutcome === "manual_review" ? "ac2 ac2--gray" : "ac2"}>
      <BackToList />

      <section className={`ah ${verdictTone(headerOutcome)}`} aria-label="Главное по заявке">
        {/* Шапка (16.11.2026): кто клиент и кнопки — сверху; товар, сумма,
            срок и источник — рядом фактов; причина решения — полосой внизу.
            Исход — цветом полосы сверху, слово — только для экранного диктора. */}
        <h1 className="sr-only">
          {operatorFinal === "approve"
            ? "Одобрено оператором"
            : operatorFinal === "reject"
              ? "Отказ оператора"
              : latestDecision
                ? decisionOutcomeLabel(latestDecision.stage, latestDecision.outcome)
                : "В обработке"}
        </h1>
        <div className="ah__top">
          <div className="ah__who">
            <div className="ah__avatar" aria-hidden="true">
              {initials(formatPersonName(app.client_name))}
            </div>
            <div className="ah__who-text">
              <h2 className="ah__name">{formatPersonName(app.client_name) || "Клиент скрыт"}</h2>
              <p className="ah__meta">
                {[
                  age != null ? `${age} лет` : null,
                  (app.profile?.phone as string | undefined) ?? null,
                  `Заявка №${app.number}`,
                  formatDateTime(app.submitted_at),
                  manual ? "заведена вручную" : `CRM · ${app.external_id}`,
                ]
                  .filter(Boolean)
                  .map((part) => (
                    <span key={part}>{part}</span>
                  ))}
              </p>
              <div className="ah__tags">
                {app.has_guarantor && <span className="pill pill-mute">есть поручитель</span>}
              </div>
              {/* Нужен поручитель, а из CRM он не пришёл — красным, только почему
                  (08.12.2026: без рейтинга, если есть причина конкретнее). */}
              {guarantorNeeded && !app.has_guarantor && (
                <p className="alert ah__guarantor-alert" role="alert" data-testid="guarantor-required">
                  <strong>Требуется поручитель:</strong>{" "}
                  {guarantorWhy}.
                </p>
              )}
            </div>
          </div>

          {/* «Принять» / «Отказать» — будущая отправка решения в CRM по API.
              Пока недоступны: серые, не нажимаются. */}
          <div className="ah__actions">
            {/* «Анкета» ведёт в «Портфель» — к клиенту и всем его заявкам
                (решение владельца 09.12.2026); человек ещё не определён —
                раскрываем анкету ниже, как раньше. */}
            {app.client_id ? (
              <Link className="btn" to={`/clients/${app.client_id}`}>
                Анкета
              </Link>
            ) : (
              <button type="button" className="btn" onClick={openProfile}>
                Анкета
              </button>
            )}
            {canOperateFssp && (
              <>
              <Link className="btn" to={`/applications/${app.id}/edit`} state={{ fromCard: true }}>
                Изменить анкету
              </Link>
              {employee?.role === "admin" && (
                <BlacklistAddButton
                  applicationNumber={app.number}
                  person={{
                    last_name: ocrValue(app.ocr_result?.fields ?? null, "last_name"),
                    first_name: ocrValue(app.ocr_result?.fields ?? null, "first_name"),
                    middle_name: ocrValue(app.ocr_result?.fields ?? null, "middle_name"),
                    birth_date: birthDate,
                    passport_series: ocrValue(app.ocr_result?.fields ?? null, "passport_series"),
                    passport_number: ocrValue(app.ocr_result?.fields ?? null, "passport_number"),
                    phone: (app.profile?.phone as string | undefined) ?? null,
                  }}
                />
              )}
              {employee?.role === "admin" && <DeleteApplicationButton applicationId={app.id} number={app.number} />}
              <div className="decision-stub__row" title="Пока недоступно — появится позже">
                <button type="button" className="btn decision-stub__btn" disabled>
                  Принять
                </button>
                <button type="button" className="btn decision-stub__btn" disabled>
                  Отказать
                </button>
              </div>
              </>
            )}
          </div>
        </div>

        <div className="ah__verdict">
          {/* Решение скоринга и решение CRM — рядом, как колонки в списке
              (05.12.2026): просто цветной текст. Итог CRM приходит через
              /status; пока его нет — «ещё не решила». */}
          <dl className="ah__decisions">
            <div className="ah__decision">
              <dt>Скоринг</dt>
              <dd className={`list-status list-status--${statusTone(app.status)}`}>{applicationStatusLabel(app.status)}</dd>
            </div>
            <div className="ah__decision">
              <dt>CRM</dt>
              <dd
                className={`list-status list-status--${operatorFinal ?? "none"}`}
                title={operatorFinal && lastOverride?.comment ? `Статус в CRM: ${lastOverride.comment}` : undefined}
              >
                {operatorFinal === "approve" ? "Одобрено" : operatorFinal === "reject" ? "Отказ" : "ещё не решила"}
              </dd>
            </div>
          </dl>
          {verdictReason && <p className="pf-verdict__reason ah__reason">{verdictReason}</p>}
          {latestDecision?.freeze && (
            <p className="verdict-action">
              Похож на человека из перечня Росфинмониторинга — проверьте, он ли это.
              <Link className="btn btn-primary btn-small" to="/compliance">
                Открыть в «Росфинмониторинге»
              </Link>
            </p>
          )}
        </div>
      </section>

      {/* Всё, что проверено по заявке, — на одном экране (решение владельца 16.11.2026). */}
      <ChecksOverview
        passport={app.passport_checks}
        checks={app.checks}
        bureau={bureauChecks}
        guarantorId={app.guarantor_id ?? null}
        guarantorName={guarantorName || null}
        clientName={app.client_name ?? null}
        bki={app.bki_result ?? null}
        bkiAction={
          bkiWaiting || bkiRetry || bkiReportOnly || app.bki_order?.pending ? (
            <BkiRequestPanel
              applicationId={app.id}
              types={app.bki_report_types ?? []}
              order={app.bki_order}
              canOperate={canOperateFssp}
              retry={bkiRetry}
              reportOnly={bkiReportOnly}
              hasReport={Boolean(app.bki_result)}
            />
          ) : null
        }
        rowActions={rowActions}
        prior={priorChecks}
        deal={dealCard}
        nextSteps={<NextSteps steps={nextSteps} />}
        guarantor={guarantorInfo}
      />

      {/* Место под ответ ИИ по заявке — модуль в разработке (решение владельца 16.11.2026). */}
      <AiAnalysis />

      {app.client_rating && <ClientRatingPanel rating={app.client_rating} canEditRules={employee?.role === "admin"} />}

      {/* Всё вспомогательное — ниже и свёрнуто: открывают, когда нужно. */}
      <div className="more">
        <h2 className="more__title">Данные заявки</h2>
        {retryMutation.isError && <p role="alert" className="alert">Не удалось повторить проверку.</p>}

        <details className="more__item" id="anketa" ref={profileRef}>
          <summary>
            <h2 className="more__name">Анкета клиента</h2>
            <span className="more__hint">паспорт, адрес, работа, доход{app.guarantor_profile ? ", поручитель" : ""}</span>
          </summary>
          <div className="more__body">
            {profileRows.length > 0 ? <KeyValue rows={profileRows} /> : <p className="muted">Анкеты пока нет.</p>}
            {app.guarantor_profile && (
              <>
                <h3 className="subhead">Поручитель</h3>
                <KeyValue
                  rows={Object.entries(app.guarantor_profile)
                    .filter(([, value]) => value != null && value !== "")
                    .map(([field, value]) => ({
                      label: humanizeFieldPath(field),
                      value: field.endsWith("_date") ? formatDate(String(value)) : String(value),
                    }))}
                />
              </>
            )}
          </div>
        </details>

        <details className="more__item">
          <summary>
            <h2 className="more__name">Условия сделки</h2>
            <span className="more__hint">
              {dealBlock.length > 0 ? "товар, взнос, срок, платёж" : "появятся, когда CRM пришлёт сделку"}
            </span>
          </summary>
          <div className="more__body">
            {dealBlock.length > 0 ? <KeyValue rows={dealBlock} /> : <p className="muted">Сделка ещё не оформлена в CRM.</p>}
          </div>
        </details>

        <details className="more__item">
          <summary>
            <h2 className="more__name">Что проверили</h2>
            <span className="more__hint">все проверки и повторы одной таблицей · {visibleChecks.length + bureauChecks.length}</span>
          </summary>
          <div className="more__body">
            <table className="table">
              <thead>
                <tr>
                  <th>Источник</th>
                  <th>Кто</th>
                  <th>Результат</th>
                  <th>Время</th>
                  <th>Ошибка</th>
                </tr>
              </thead>
              <tbody>
                {/* T17, шаг 3 (ваше явное указание): МВД не показываем — файл
                    недействительных паспортов отменён в 2023. */}
                {visibleChecks.map((c) => (
                  <tr key={c.id}>
                    <td>
                      <SourceBadge source={c.source} />
                    </td>
                    <td className="muted">{subjectTypeLabel(c.subject_type)}</td>
                    <td>{checkResultLabel(c.source, c.status)}</td>
                    <td className="muted">{formatDateTime(c.started_at)}</td>
                    <td className="muted">
                      {c.error_text ?? "—"}
                      {c.can_retry && canRetry && (
                        <button
                          className="btn btn-small checks-retry"
                          disabled={retryMutation.isPending}
                          onClick={() => retry(c.id)}
                        >
                          Повторить
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
                {bureauChecks.map((b) => (
                  <tr key={b.id}>
                    <td>
                      <SourceBadge source={b.source} /> <BkiTag />
                    </td>
                    <td className="muted">{subjectTypeLabel(b.subject_type)}</td>
                    <td>
                      {checkResultLabel(b.source, b.status)}
                      {typeof b.parsed?.summary === "string" && <span className="muted"> — {b.parsed.summary}</span>}
                    </td>
                    <td className="muted">{formatDateTime(b.created_at)}</td>
                    <td className="muted">—</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>

        <details className="more__item">
          <summary>
            <h2 className="more__name">Документы</h2>
            <span className="more__hint">фото паспорта · {app.documents.length}</span>
          </summary>
          <div className="more__body">
            {app.documents.length === 0 && <p className="muted">Документов нет.</p>}
            <ul className="plain-list">
              {app.documents.map((doc) => (
                <li key={doc.id}>
                  <div className="row">
                    <span>{documentKindLabel(doc.kind)}</span>
                    <span className="muted">{formatDateTime(doc.uploaded_at)}</span>
                    <button className="btn btn-small" onClick={() => setOpenDocumentId(openDocumentId === doc.id ? null : doc.id)}>
                      {openDocumentId === doc.id ? "Скрыть" : "Показать"}
                    </button>
                  </div>
                  {openDocumentId === doc.id && (
                    <img
                      className="document-preview"
                      src={`/api/applications/${app.id}/documents/${doc.id}`}
                      alt={documentKindLabel(doc.kind)}
                    />
                  )}
                </li>
              ))}
            </ul>
          </div>
        </details>

        <details className="more__item">
          <summary>
            <h2 className="more__name">История</h2>
            <span className="more__hint">смена статусов · {app.status_history.length}</span>
          </summary>
          <div className="more__body">
            <table className="table">
              <thead>
                <tr>
                  <th>Из</th>
                  <th>В</th>
                  <th>Кто</th>
                  <th>Когда</th>
                </tr>
              </thead>
              <tbody>
                {app.status_history.map((h, i) => (
                  <tr key={i}>
                    <td>
                      <Badge value={h.from_status} label={h.from_status ? applicationStatusLabel(h.from_status) : undefined} />
                    </td>
                    <td>
                      <Badge value={h.to_status} label={applicationStatusLabel(h.to_status)} />
                    </td>
                    <td className="muted">{actorTypeLabel(h.actor_type)}</td>
                    <td className="muted">{formatDateTime(h.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>

        {/* Сырьё (T17, часть 2): паспортные поля и полные снимки анкеты. */}
        <details className="more__item disclosure">
          <summary>
            <span className="more__name">Подробности</span>
            <span className="more__hint">паспортные данные и анкеты из CRM как есть</span>
          </summary>
          <div className="more__body">
            {app.ocr_result ? (
              <>
                <h3 className="subhead">
                  Паспортные данные · мин. уверенность {app.ocr_result.min_confidence ?? "—"} ·{" "}
                  {formatDateTime(app.ocr_result.created_at)}
                </h3>
                <table className="table table--compact">
                  <thead>
                    <tr>
                      <th>Поле</th>
                      <th>Значение</th>
                      <th>Уверенность</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries((app.ocr_result.fields.fields as Record<string, unknown>) ?? {}).map(([field, value]) => {
                      const v = value as { value?: unknown; confidence?: number };
                      return (
                        <tr key={field}>
                          <td>{humanizeFieldPath(field)}</td>
                          <td>{String(v.value ?? "—")}</td>
                          <td className="muted">{v.confidence ?? "—"}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </>
            ) : null}
            <h3 className="subhead">Снимки анкеты</h3>
            <SnapshotHistory snapshots={app.external_snapshots} />
          </div>
        </details>
      </div>
    </div>
  );
}

function KeyValue({ rows }: { rows: { label: string; value: string }[] }) {
  return (
    <dl className="kv-grid">
      {rows.map((row) => (
        <div key={row.label} className="kv-row">
          <dt>{row.label}</dt>
          <dd>{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** «Назад» — туда, откуда пришли (клиент в портфеле, список, перечни…);
 *  открыли по прямой ссылке — в список заявок. */
function BackToList() {
  const navigate = useNavigate();
  const location = useLocation();
  if (location.key === "default") return <BackLink to="/applications" label="Заявки" />;
  return <BackLink onClick={() => navigate(-1)} />;
}
