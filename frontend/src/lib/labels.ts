// Человекочитаемые подписи — техническим ключам (snake_case/dot.path из
// сырых ответов OCR/заказчика) не место в интерфейсе рядом с «Фамилия»/
// «Сумма» (ваше уточнение). Источники проверок — то же самое плюс краткая
// цветная плашка вместо голого кода источника.

const FIELD_LABELS: Record<string, string> = {
  last_name: "Фамилия",
  first_name: "Имя",
  middle_name: "Отчество",
  birth_date: "Дата рождения",
  birth_place: "Место рождения",
  gender: "Пол",
  passport_series: "Серия паспорта",
  passport_number: "Номер паспорта",
  issue_date: "Дата выдачи паспорта",
  issued_by: "Кем выдан",
  department_code: "Код подразделения",
  registration_address: "Адрес регистрации",
  phone: "Телефон",
  email: "Email",
  tariff: "Тариф",
  goods_name: "Товар",
  goods_price: "Цена товара",
  goods_category_code: "Категория товара",
  down_payment: "Первый взнос",
  term_months: "Срок, мес.",
  merchant_name: "Продавец",
  merchant_city: "Город продавца",
  status: "Статус в CRM",
  ip: "IP",
  given_at: "Дата согласия",
  text_version: "Версия текста",
  declared_monthly: "Доход в месяц (заявлено)",
  type: "Тип",
  guarantor: "Поручитель",
  family: "Семейное положение",
  obligations: "Иные обязательства",
  contact: "Контакт",
};

const PATH_PREFIX_LABELS: Record<string, string> = {
  form: "Анкета",
  "stage_b.deal": "Сделка",
  "stage_b.employment": "Занятость",
  "stage_b.income": "Доход",
  "stage_b.address": "Адрес",
  "form.consent_pd": "Согласие на ПД",
  "form.consent_bki": "Согласие на БКИ",
};

function titleCase(word: string): string {
  return word.charAt(0).toUpperCase() + word.slice(1);
}

// "form.consent_pd.given_at" -> "Согласие на ПД — Дата согласия"
// "stage_b.income.declared_monthly" -> "Доход — Доход в месяц (заявлено)"
// Без совпадения — последний сегмент, snake_case -> "Slug case", лучше, чем ничего.
export function humanizeFieldPath(path: string): string {
  const segments = path.split(".");
  const leaf = segments[segments.length - 1] ?? path;
  const leafLabel = FIELD_LABELS[leaf] ?? titleCase(leaf.replace(/_/g, " "));

  for (let cut = segments.length - 1; cut > 0; cut--) {
    const prefix = segments.slice(0, cut).join(".");
    const prefixLabel = PATH_PREFIX_LABELS[prefix];
    if (prefixLabel && cut < segments.length) {
      return `${prefixLabel} — ${leafLabel}`;
    }
  }
  return leafLabel;
}

export interface SourceMeta {
  label: string;
}

// T16: убрали логотипы-боксы (легальный риск использовать чужой бренд-ассет
// без разрешения, ваше явное указание). T20: убраны и цвета источников —
// один акцентный цвет на интерфейс, источник показывается просто подписью.
// fns -> fns_inn/fns_npd/fns_egrip (T16, три отдельных проверки вместо одной);
// старые строки checks (fns, fedresurs) остаются читаемыми (правило 1 CLAUDE.md, append-only история).
const SOURCE_META: Record<string, SourceMeta> = {
  // T17, шаг 3 (ваше явное указание): источника МВД по факту нет — файл
  // недействительных паспортов отменён в 2023, реестр за ним не обновляется.
  // То, что реально проверяется этим чеком (локально, без внешнего
  // источника) — формат и срок самого паспорта, не сверка с МВД. Строка
  // всё равно скрыта из «Что проверили»/здоровья источников (см.
  // ApplicationDetail.tsx/Dashboard.tsx) — название на случай, если она
  // где-то всплывёт ещё (история checks и т.п.).
  mvd: { label: "Паспорт — формат и срок" },
  rosfinmon: { label: "Росфинмониторинг" },
  blacklist: { label: "Чёрный список" },
  fns: { label: "ФНС" },
  fns_inn: { label: "ФНС — ИНН" },
  fns_npd: { label: "ФНС — самозанятость" },
  fns_egrip: { label: "ФНС — ИП (ЕГРИП)" },
  // T23: снова в работе — ручная отметка сотрудника (сайт закрыт от ботов).
  fedresurs: { label: "Федресурс — банкротство" },
  fssp: { label: "ФССП" },
  bki: { label: "БКИ" },
  // Проверки из отчёта бюро «Проверка соискателя — Премиум» (23.11.2026).
  wanted: { label: "Розыск МВД" },
  fsin_wanted: { label: "Розыск ФСИН" },
  courts: { label: "Суды общей юрисдикции" },
  pledge: { label: "Залоги" },
  inoagent: { label: "Реестр иноагентов" },
  disqualified: { label: "Дисквалифицированные лица" },
  trust_loss: { label: "Утрата доверия" },
};

// Ключи источников, для которых есть подпись (тест словаря обходит их все).
export const KNOWN_SOURCE_KEYS: string[] = Object.keys(SOURCE_META);

export function sourceMeta(source: string): SourceMeta {
  return SOURCE_META[source] ?? { label: source };
}

const SUBJECT_TYPE_LABELS: Record<string, string> = {
  applicant: "заявитель",
  guarantor: "поручитель",
};

export function subjectTypeLabel(subjectType: string): string {
  return SUBJECT_TYPE_LABELS[subjectType] ?? subjectType;
}

const DOCUMENT_KIND_LABELS: Record<string, string> = {
  passport_main: "Паспорт — разворот",
  passport_reg: "Паспорт — регистрация",
  selfie_passport: "Селфи с паспортом",
};

export function documentKindLabel(kind: string): string {
  return DOCUMENT_KIND_LABELS[kind] ?? kind;
}

const ACTOR_TYPE_LABELS: Record<string, string> = {
  system: "система",
  employee: "сотрудник",
  client: "заявитель",
};

export function actorTypeLabel(actorType: string): string {
  return ACTOR_TYPE_LABELS[actorType] ?? actorType;
}

// Состояния заявки (app.models.application.APPLICATION_STATUSES, docs/spec.md
// «Жизненный цикл заявки») — короткие названия для воронки на дашборде и
// карточки заявки (ваше замечание: голые коды вроде gray_zone/rejected_a/ocr
// оператору ни о чём не говорят, нужны те же человеческие названия, что и
// в остальном интерфейсе).
const APPLICATION_STATUS_LABELS: Record<string, string> = {
  received: "Принята",
  awaiting_data: "Ждёт паспортных данных",
  ocr: "Распознавание паспорта",
  ocr_failed: "Паспорт не распознан",
  stage_a: "Проверяется",
  rejected_a: "Отказ",
  to_operator: "Ждёт сделку из CRM",
  stage_b: "Проверяется",
  awaiting_bki: "Ждёт запроса КИ",
  rejected_b: "Отказ",
  gray_zone: "Серая зона",
  approved: "Одобрено",
  contracted: "Договор оформлен",
  expired: "Одобрение истекло",
};

const CONTRACT_STATUS_LABELS: Record<string, string> = {
  active: "Действует",
  closed: "Закрыт",
  defaulted: "Дефолт",
  repossessed: "Товар изъят",
};

// Статусы договора (app/models/contract.py CONTRACT_STATUSES).
export function contractStatusLabel(status: string): string {
  return CONTRACT_STATUS_LABELS[status] ?? status;
}

// Цвет статуса договора: действует — синий (идёт), закрыт — зелёный,
// дефолт — красный, товар изъят — янтарный.
const CONTRACT_STATUS_TONES: Record<string, "info" | "success" | "danger" | "warning"> = {
  active: "info",
  closed: "success",
  defaulted: "danger",
  repossessed: "warning",
};

export function contractStatusTone(status: string): "info" | "success" | "danger" | "warning" | "neutral" {
  return CONTRACT_STATUS_TONES[status] ?? "neutral";
}

/** Тон итога заявки — как пилюля статуса в списке заявок (цвета — index.css). */
export type ApplicationTone = "approve" | "reject" | "gray" | "progress";
export function applicationTone(status: string): ApplicationTone {
  if (status === "approved" || status === "contracted") return "approve";
  if (status === "rejected_a" || status === "rejected_b" || status === "expired") return "reject";
  if (status === "gray_zone") return "gray";
  return "progress";
}

export function applicationStatusLabel(status: string): string {
  return APPLICATION_STATUS_LABELS[status] ?? status;
}

// Коды причин решения (Decision.reason_code — id сработавшего правила из
// config/rulesets/dev.yaml или операционный код вроде BKI_NOT_CONFIGURED) —
// короткие названия без служебного кода, для группировки на дашборде
// («Причины отказов»). Полный текст оператору с подстановкой фактических
// значений — app.integrations.status_mapping.build_operator_comment на
// бэкенде (другой текст для того же кода, т.к. там ещё есть {actual}/
// {expected}); здесь — просто подпись бара на графике, без чисел конкретной
// заявки.
const REASON_CODE_LABELS: Record<string, string> = {
  SANCTIONS_HIT: "Совпадение по перечню Росфинмониторинга",
  BLACKLISTED: "Чёрный список",
  PASSPORT_INVALID: "Паспорт недействителен",
  AGE_BELOW_MIN: "Возраст меньше минимального",
  PASSPORT_FORMAT_INVALID: "Паспортные данные не прошли проверку формата",
  PASSPORT_EXPIRED: "Паспорт подлежит замене по возрасту",
  PASSPORT_ISSUE_DATE_INVALID: "Некорректная дата выдачи паспорта",
  PASSPORT_BLANK_YEAR_FUTURE: "Год бланка паспорта в будущем",
  FSSP_CREDIT_DEBT: "Долг по исполнительному производству (кредитный)",
  GOODS_NOT_ALLOWED: "Категория товара не разрешена шариатом",
  DECLARED_PTI_TOO_HIGH: "Долговая нагрузка по заявленным данным выше допустимой",
  PTI_HIGH: "Долговая нагрузка выше допустимой",
  PTI_TOO_HIGH: "Долговая нагрузка по КИ выше порога отказа",
  fssp_minor: "Долг по мелким исполнительным производствам",
  LIMITS_NOT_MET: "Сделка вне допустимых лимитов",
  TERM_OUT_OF_RANGE: "Срок рассрочки вне диапазона",
  UNKNOWN_TARIFF: "Тариф не найден в конфиге",
  BKI_CONSENT_MISSING_OR_EXPIRED: "Нет согласия на запрос БКИ",
  BKI_NOT_CONFIGURED: "БКИ не подключено",
  BKI_REPORT_TYPE_NO_APPROVAL: "Отчёт БКИ без права одобрения",
  FSSP_NOT_CHECKED: "ФССП не проверено",
  BKI_CLIENT_UNKNOWN: "Клиент не определён однозначно",
  BKI_SOURCE_UNAVAILABLE: "БКИ временно недоступно",
  BKI_ERROR: "Ошибка обращения в БКИ",
  SCORE_MISSING: "Бюро не вернуло скоринговый балл",
  SCORE_THRESHOLDS_DISABLED: "Пороги скоринга отключены",
  SCORE_BELOW_THRESHOLD: "Скоринговый балл ниже порога",
  SCORE_GRAY_ZONE: "Скоринговый балл в серой зоне",
  RISK_TARIFF_DOWN_PAYMENT_REQUIRED: "Требуется больший первый взнос",
  // Ручной итог оператора (app/integrations/adapter.py) — пишется, когда оператор
  // в системе заказчика сменил решение нашего сервиса.
  PARTNER_OPERATOR_OVERRIDE_APPROVE: "Оператор одобрил заявку вручную в CRM",
  PARTNER_OPERATOR_OVERRIDE_REJECT: "Оператор отказал вручную в CRM",
};

export function reasonCodeLabel(reasonCode: string): string {
  return REASON_CODE_LABELS[reasonCode] ?? reasonCode;
}

// T17, часть 2 (ваше замечание): «одобрено / серая зона / отказ» — не одно и то
// же на разных стадиях. Исход manual_review стадии А — «передано оператору»
// (на стадии А серой зоны не бывает, см. CLAUDE.md «Как устроен поток»),
// на стадии Б — «серая зона». Все подписи решений — здесь, не в страницах.
export function decisionOutcomeLabel(stage: string | null | undefined, outcome: string): string {
  if (outcome === "approve") return "Одобрено";
  if (outcome === "reject") return "Отказ";
  if (outcome === "manual_review") return stage === "A" ? "Проверки пройдены" : "Серая зона";
  return outcome;
}

// T23: статусы заявки в системе заказчика (config/status_mapping.yaml:
// new | on_call | on_review | rejected | manual_decision | approved). В
// manual_overrides из/в пишутся именно они, когда оператор сменил статус у себя.
const PARTNER_STATUS_LABELS: Record<string, string> = {
  new: "Новая",
  on_call: "Передано оператору",
  on_review: "На рассмотрении",
  rejected: "Отказ",
  manual_decision: "Серая зона — решение за оператором",
  approved: "Одобрено",
};

// Исход в записи о решении оператора: статус заказчика или наш исход решения.
export function overrideOutcomeLabel(stage: string | null | undefined, value: string): string {
  return PARTNER_STATUS_LABELS[value] ?? decisionOutcomeLabel(stage, value);
}

// Стадии — кириллицей, как в ТЗ («стадия А», «стадия Б»), не латиницей из кода.
export function stageLabel(stage: string | null | undefined): string {
  if (stage === "A") return "А";
  if (stage === "B") return "Б";
  return stage ?? "";
}

// Статусы проверок (app/sources/base.py CheckStatus: ok | hit | no_data |
// source_unavailable | error) — человеческие формулировки ПО ИСТОЧНИКУ:
// «ok» у чёрного списка — «не найден», у ФНС — «ИНН найден». Сырой код на
// экран не выводим; набор статусов и источников покрыт тестом
// (e2e/labels-dictionary.spec.ts).
// Зеркало CheckStatus (backend app/sources/base.py): новый статус на бэкенде
// без подписи здесь ломает e2e/labels-dictionary.spec.ts.
export const CHECK_STATUSES: string[] = ["ok", "hit", "no_data", "source_unavailable", "error"];

const GENERIC_CHECK_STATUS_LABELS: Record<string, string> = {
  ok: "пройдена",
  hit: "найдено",
  no_data: "нет данных",
  source_unavailable: "источник недоступен",
  error: "ошибка проверки",
};

const CHECK_STATUS_LABELS_BY_SOURCE: Record<string, Record<string, string>> = {
  blacklist: { ok: "не найден", hit: "найден в чёрном списке", no_data: "нет данных" },
  rosfinmon: { ok: "нет совпадений", hit: "совпадение с перечнем", no_data: "нет данных" },
  // МВД не подключено (T17) — строка скрыта в карточке; подпись на случай истории.
  mvd: { ok: "паспорт действителен", hit: "паспорт недействителен", no_data: "нет данных" },
  fns: { ok: "ИНН найден", hit: "найдено", no_data: "ИНН не найден" },
  fns_inn: { ok: "ИНН найден", hit: "найдено", no_data: "ИНН не найден" },
  fns_npd: { ok: "самозанятость подтверждена", hit: "найдено", no_data: "не самозанятый" },
  fns_egrip: { ok: "ИП найден", hit: "найдено", no_data: "ИП не найден" },
  fedresurs: { ok: "банкротства нет", hit: "найдено банкротство", no_data: "нет данных" },
  fssp: { ok: "ничего не найдено", hit: "найден долг", no_data: "нет данных" },
  bki: { ok: "отчёт получен", hit: "отчёт получен", no_data: "отчёта нет" },
};

export function checkResultLabel(source: string, status: string): string {
  return CHECK_STATUS_LABELS_BY_SOURCE[source]?.[status] ?? GENERIC_CHECK_STATUS_LABELS[status] ?? "—";
}

// Значения анкеты заказчика и OCR — из сырых данных (пол, занятость, тариф).
// Неизвестный код — «—» на экране; сам сырой код остаётся в «Подробностях».
export function genderLabel(value: string | null | undefined): string {
  const v = (value ?? "").toLowerCase();
  if (["male", "m", "м", "мужской"].includes(v)) return "Мужской";
  if (["female", "f", "ж", "женский"].includes(v)) return "Женский";
  return "—";
}

const EMPLOYMENT_LABELS: Record<string, string> = {
  employed: "Работает по найму",
  self_employed: "Самозанятый",
  individual_entrepreneur: "Индивидуальный предприниматель",
  unemployed: "Не работает",
  pensioner: "Пенсионер",
  student: "Студент",
};

export function employmentLabel(value: string | null | undefined): string {
  return (value && EMPLOYMENT_LABELS[value]) || "—";
}

// T23: все тарифы из config/rulesets/dev.yaml — раньше «Выгодный» в карточке
// выводился прочерком.
const TARIFF_LABELS: Record<string, string> = {
  standard: "стандартный",
  advantageous: "выгодный",
  repeat_client: "постоянному клиенту",
};

export function tariffLabel(value: string | null | undefined): string {
  return (value && TARIFF_LABELS[value]) || "—";
}

// T17, часть 5: шаги воронки аналитики (app/api/dashboard.py FunnelStepItem) —
// «Поступило → Передано оператору → Рассмотрено (стадия Б) → Одобрено» (ваше
// явное указание; «прошли стадию А» нет — на ней одобрения не бывает).
const FUNNEL_STEP_LABELS: Record<string, string> = {
  submitted: "Поступило",
  to_operator: "Прошли проверки",
  stage_b: "Решение принято",
  approved: "Одобрено",
};

export function funnelStepLabel(step: string): string {
  return FUNNEL_STEP_LABELS[step] ?? step;
}

// Ликвидность категории товара (app/models/reference.py LIQUIDITY_LEVELS) и вид
// кода причины (REASON_CODE_KINDS) — справочники Настроек, те же правила: без
// сырых кодов на экране.
const LIQUIDITY_LABELS: Record<string, string> = {
  high: "высокая",
  medium: "средняя",
  low: "низкая",
};

export function liquidityLabel(value: string): string {
  return LIQUIDITY_LABELS[value] ?? value;
}

const REASON_CODE_KIND_LABELS: Record<string, string> = {
  reject: "отказ",
  override_approve: "ручное одобрение",
  override_reject: "ручной отказ",
};

export function reasonCodeKindLabel(value: string): string {
  return REASON_CODE_KIND_LABELS[value] ?? value;
}


// T23: роли сотрудников (app/models/employee.py EMPLOYEE_ROLES) — на экране
// «Сотрудники» и в подвале меню вместо кода роли.
export const EMPLOYEE_ROLES = ["admin", "operator", "viewer"] as const;

const ROLE_LABELS: Record<string, string> = {
  operator: "Оператор",
  // T23: ролей три; старые коды — на случай записей аудита до миграции 0019.
  risk_manager: "Риск-менеджер (прежняя роль)",
  compliance: "Комплаенс (прежняя роль)",
  admin: "Администратор",
  viewer: "Наблюдатель",
};

export function roleLabel(role: string | null | undefined): string {
  return (role && ROLE_LABELS[role]) || "—";
}

// T23: действия журнала аудита (app/security/audit.py record_audit, action=…).
export const AUDIT_ACTION_LABELS: Record<string, string> = {
  login: "Вход",
  login_failed: "Неудачный вход",
  logout: "Выход",
  view_application: "Просмотр заявки",
  view_document: "Просмотр фото документа",
  view_credit_report: "Просмотр кредитного отчёта",
  lift_freeze: "Снятие заморозки",
  mark_false_positive: "Разбор совпадения с перечнем",
  manage_employee: "Изменение сотрудника",
  manage_reference: "Изменение справочника",
  retry_check: "Повтор проверки",
  change_ruleset: "Изменение правил",
  fssp_search_started: "ФССП: запрос капчи",
  fssp_code_submitted: "ФССП: ввод кода",
  fedresurs_manual_check: "Федресурс: отметка проверки",
  import_data: "Импорт файла",
  link_contract: "Привязка договора к заявке",
  change_setting: "Изменение настройки",
  request_bki_report: "Запрос отчёта БКИ",
  create_application: "Заявка заведена вручную",
  edit_application: "Правка анкеты",
  delete_application: "Удаление заявки",
  view_client: "Просмотр проверок клиента",
};

export function auditActionLabel(action: string): string {
  return AUDIT_ACTION_LABELS[action] ?? action;
}

const AUDIT_OBJECT_LABELS: Record<string, string> = {
  application: "заявка",
  employee: "сотрудник",
  decision: "решение",
  client: "клиент",
  ruleset_version: "версия правил",
  goods_category: "категория товара",
  blacklist: "чёрный список",
  document: "документ",
  import_batch: "пакет импорта",
  check: "проверка",
  contract: "договор",
};

export function auditObjectLabel(objectType: string | null | undefined): string {
  return (objectType && AUDIT_OBJECT_LABELS[objectType]) || objectType || "—";
}

const COMPLIANCE_VERDICT_LABELS: Record<string, string> = {
  false_positive: "ложное совпадение",
  confirmed: "совпадение подтверждено",
};

export function complianceVerdictLabel(verdict: string | null | undefined): string {
  return (verdict && COMPLIANCE_VERDICT_LABELS[verdict]) || "не разобрано";
}

// T23: проверки паспорта стадии А (passport_checks в карточке заявки) — что
// именно проверено и итог каждой, в том числе когда всё в порядке.
const PASSPORT_CHECK_LABELS: Record<string, string> = {
  format: "Серия и номер — правильный формат",
  expiry: "Срок действия — паспорт заменён в 20 и 45 лет",
  issue_date: "Дата выдачи правдоподобна (после 14 лет, не в будущем)",
  blank_year: "Год бланка совпадает с датой выдачи",
  department_code: "Код подразделения соответствует серии",
  reuse: "Паспорт не встречался с другими ФИО",
};

export function passportCheckLabel(key: string): string {
  return PASSPORT_CHECK_LABELS[key] ?? key;
}

const PASSPORT_CHECK_STATUS_LABELS: Record<string, string> = {
  ok: "в порядке",
  fail: "нарушение — стоп-фактор",
  warn: "есть замечание",
  unknown: "не удалось проверить",
};

export function passportCheckStatusLabel(status: string): string {
  return PASSPORT_CHECK_STATUS_LABELS[status] ?? status;
}

// ФССП: основание окончания производства (статья 229-ФЗ «Об исполнительном
// производстве») — простыми словами. paid — долг погашен.
const FSSP_END_REASONS: Record<string, { label: string; tone: "ok" | "warn" | "bad" | "none"; paid?: boolean }> = {
  "47.1.1": { label: "оплачено", tone: "ok", paid: true },
  "47.1.2": { label: "оплачено (взыскано с другого должника)", tone: "ok", paid: true },
  "46.1.1": { label: "отозвано взыскателем", tone: "none" },
  "46.1.3": { label: "не нашли должника или имущество — не взыскано", tone: "warn" },
  "46.1.4": { label: "нет имущества и доходов — не взыскано", tone: "warn" },
  "47.1.6": { label: "взыскивается по месту работы", tone: "warn" },
  "47.1.7": { label: "должник признан банкротом", tone: "bad" },
};

export function fsspEndReason(article: string | null | undefined): {
  label: string;
  tone: "ok" | "warn" | "bad" | "none";
  paid: boolean;
} {
  // «ст. 47 ч. 1 п. 1» → «47.1.1»
  const m = /ст\.?\s*(\d+)\s*ч\.?\s*(\d+)\s*п\.?\s*(\d+)/i.exec(article ?? "");
  const known = m ? FSSP_END_REASONS[`${m[1]}.${m[2]}.${m[3]}`] : undefined;
  if (known) return { ...known, paid: Boolean(known.paid) };
  return { label: article ? "окончено" : "окончено, основание не указано", tone: "none", paid: false };
}

// Тон пилюли статуса: одобрено — зелёный, отказ — красный, серая зона — янтарный,
// всё «в процессе» — нейтральный серо-синий. Цвета — токены в index.css.
export function statusTone(status: string): "progress" | "approve" | "gray" | "reject" {
  if (status === "approved" || status === "contracted") return "approve";
  if (status === "rejected_a" || status === "rejected_b" || status === "expired") return "reject";
  if (status === "gray_zone") return "gray";
  return "progress";
}
