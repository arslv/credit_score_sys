// Форматирование для отображения (ваше уточнение): время — в московском часовом
// поясе (сервис работает с российскими заявителями, вне зависимости от того,
// в каком часовом поясе браузер сотрудника), суммы — с пробелами между
// разрядами.

const MOSCOW_TZ = "Europe/Moscow";

const dateTimeFormatter = new Intl.DateTimeFormat("ru-RU", {
  timeZone: MOSCOW_TZ,
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

const dateFormatter = new Intl.DateTimeFormat("ru-RU", {
  timeZone: MOSCOW_TZ,
  day: "2-digit",
  month: "2-digit",
  year: "numeric",
});

const amountFormatter = new Intl.NumberFormat("ru-RU", {
  maximumFractionDigits: 2,
});

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  return `${dateTimeFormatter.format(new Date(iso))} МСК`;
}

const moscowDay = new Intl.DateTimeFormat("ru-RU", { timeZone: MOSCOW_TZ, day: "2-digit", month: "2-digit", year: "numeric" });
const moscowTime = new Intl.DateTimeFormat("ru-RU", { timeZone: MOSCOW_TZ, hour: "2-digit", minute: "2-digit" });

/** Коротко для списков (по Москве): «сегодня, 21:56», «вчера, 09:10»,
 *  «23.11, 21:56» в этом году, иначе «23.11.2025, 21:56». */
export function formatShortDateTime(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "—";
  const date = new Date(iso);
  const day = moscowDay.format(date);
  const time = moscowTime.format(date);
  if (day === moscowDay.format(now)) return `сегодня, ${time}`;
  if (day === moscowDay.format(new Date(now.getTime() - 86_400_000))) return `вчера, ${time}`;
  const [dd, mm, yyyy] = day.split(".");
  return yyyy === moscowDay.format(now).split(".")[2] ? `${dd}.${mm}, ${time}` : `${day}, ${time}`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  return dateFormatter.format(new Date(iso));
}

export function formatAmount(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const numeric = typeof value === "string" ? Number(value) : value;
  if (Number.isNaN(numeric)) return "—";
  return amountFormatter.format(numeric);
}

// «В работе»: сколько прошло с подачи — «45 мин», «3 ч 10 мин», «2 дн 4 ч».
export function formatElapsed(fromIso: string, now: Date = new Date()): string {
  const minutes = Math.max(0, Math.floor((now.getTime() - new Date(fromIso).getTime()) / 60000));
  if (minutes < 60) return `${minutes} мин`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} ч ${minutes % 60} мин`;
  return `${Math.floor(hours / 24)} дн ${hours % 24} ч`;
}

const monthFormatter = new Intl.DateTimeFormat("ru-RU", { month: "long", year: "numeric" });

// "2026-10" -> "октябрь 2026" (аналитика: месяцы по-русски, не ISO).
export function formatMonth(yearMonth: string | null | undefined): string {
  if (!yearMonth) return "—";
  const [year, month] = yearMonth.split("-").map(Number);
  if (!year || !month) return yearMonth;
  return monthFormatter.format(new Date(year, month - 1, 1));
}

// Инициалы для аватара: первые буквы фамилии и имени.
export function initialsOf(name: string | null | undefined): string {
  if (!name) return "?";
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((part) => part[0]!.toUpperCase())
    .join("");
}

/** Склонение по числу: plural(3, "заявка", "заявки", "заявок") → «заявки». */
export function plural(n: number, one: string, few: string, many: string): string {
  const mod10 = n % 10;
  const mod100 = n % 100;
  if (mod10 === 1 && mod100 !== 11) return one;
  if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
  return many;
}

// ФИО — в одном виде, как бы ни пришло из CRM или анкеты (капслоком, со
// строчной): «Алиев Али Гасанович» (решение владельца 05.12.2026). Каждая
// часть двойной фамилии — с заглавной («Абдурахман-Гаджиевна»); «оглы»,
// «кызы» — строчными.
const NAME_PARTICLES = new Set(["оглы", "кызы", "гызы", "улы", "уулу"]);

export function formatPersonName(name: string | null | undefined): string {
  if (!name) return "";
  return name
    .trim()
    .split(/\s+/)
    .map((word) => {
      const lower = word.toLocaleLowerCase("ru");
      if (NAME_PARTICLES.has(lower)) return lower;
      return lower
        .split("-")
        .map((part) => (part ? part.charAt(0).toLocaleUpperCase("ru") + part.slice(1) : part))
        .join("-");
    })
    .join(" ");
}
