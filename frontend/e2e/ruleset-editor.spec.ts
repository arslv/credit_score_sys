import { test, expect } from "@playwright/test";
import { loadSeed } from "./fixtures";
import { login } from "./login";

test("пороги по ПДН: проценты, запятая и точка сохраняются одинаково", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto("/rulesets");

  await page.getByRole("button", { name: "Показать YAML" }).click();
  const yamlBox = page.getByLabel("YAML конфига правил");

  await page.getByRole("tab", { name: "Ручная проверка" }).click();
  const manualAbove = page.getByLabel("ПДН по кредитной истории выше");
  await expect(manualAbove).toHaveValue("55");
  // Запятая (ваше замечание) — браузер в русской локали показывает/принимает
  // дробные через запятую, Number("0,75") — NaN без нормализации.
  await manualAbove.fill("62,5");
  await expect(yamlBox).toHaveValue(/value: 0\.625/);

  await page.getByRole("tab", { name: "Лимиты и ПДН" }).click();
  const rejectAbove = page.getByLabel("ПДН (заявленный до БКИ и по КИ): отказ выше");
  await expect(rejectAbove).toHaveValue("60");
  await rejectAbove.fill("58");
  await expect(yamlBox).toHaveValue(/pti_max: 0\.58/);
});

// Кнопочный режим (09.12.2026): слова-метки, порядок стоп-факторов, ошибка ввода.
test("кнопочный режим: слово в группу прописки, порядок стоп-факторов, неверное число", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto("/rulesets?tab=rating");
  await page.getByRole("button", { name: "Показать YAML" }).click();
  const yamlBox = page.getByLabel("YAML конфига правил");

  // «Список + карточка»: поиск находит группу со словом и открывает её.
  await page.getByLabel("Группы прописки: поиск").fill("Кизляр");
  await expect(page.getByRole("status").filter({ hasText: "Есть в 1 группе" })).toBeVisible();
  await expect(page.getByLabel("Название группы")).toHaveValue("города и районы второй группы");
  await page.getByLabel("Группы прописки: поиск").fill("");

  await page.getByRole("button", { name: /районы без баллов/ }).click();
  const add = page.getByLabel("районы без баллов: места: добавить");
  await add.fill("тестовый район");
  await add.press("Enter");
  await expect(page.getByRole("button", { name: "Убрать «тестовый район»" })).toBeVisible();
  await expect(yamlBox).toHaveValue(/- тестовый район/);
  await page.getByRole("button", { name: "Убрать «тестовый район»" }).click();
  await expect(yamlBox).not.toHaveValue(/тестовый район/);

  // Проверка адреса: видно, какая группа сработает.
  await page.getByLabel("Проверка: адрес прописки").fill("г. Кизляр, ул. Ленина");
  await expect(page.getByRole("status").filter({ hasText: "Сработает" })).toContainText("города и районы второй группы");
  await page.getByLabel("Проверка: адрес прописки").fill("с. Неизвестное");
  await expect(page.getByRole("status").filter({ hasText: "Ни одна группа" })).toBeVisible();

  // Новая группа без мест — ошибка, пока не добавят место; потом удаляем.
  await page.getByRole("button", { name: "+ Добавить группу" }).click();
  await expect(page.getByLabel("Название группы")).toHaveValue("Новая группа");
  await expect(page.getByText("пусто — добавьте место")).toBeVisible();
  await page.getByRole("button", { name: "Удалить группу" }).click();
  await page.getByRole("button", { name: "Удалить", exact: true }).click();
  await expect(page.getByText("пусто — добавьте место")).toHaveCount(0);

  await page.getByRole("button", { name: /районы без баллов/ }).click();
  // Переключатель срабатывает только от нажатия на сам ползунок.
  const guarantor = page.getByRole("switch", { name: "районы без баллов: нужен поручитель" });
  await expect(guarantor).not.toBeChecked();
  await page.locator(".re-ld__switch .rf-switch__text").click();
  await expect(guarantor).not.toBeChecked();
  await guarantor.click();
  await expect(guarantor).toBeChecked();
  await guarantor.click();

  await page.getByRole("tab", { name: "Стоп-факторы" }).click();
  await page.getByRole("button", { name: "Опустить «Клиент в перечне Росфинмониторинга» ниже" }).click();
  await expect(yamlBox).toHaveValue(/hard_stops:\n {2}- id: blacklist/);

  await page.getByRole("textbox", { name: "Возраст клиента меньше", exact: true }).fill("abc");
  await expect(page.getByText("Введите число")).toBeVisible();
  await expect(page.getByRole("button", { name: "Проверить на истории" })).toBeDisabled();
  await page.getByRole("textbox", { name: "Возраст клиента меньше", exact: true }).fill("22");
  await expect(page.getByRole("button", { name: "Проверить на истории" })).toBeEnabled();
  await expect(yamlBox).toHaveValue(/value: 22/);

  // Особые условия — карточки «Когда → Тогда»: «да/нет» кнопками, крупный
  // порог одобрения с разницей к обычному; ликвидность товара не показываем.
  await page.getByRole("tab", { name: "Решение по баллу" }).click();
  const repeat = page.getByRole("radiogroup", { name: "Повторный клиент" });
  await repeat.getByRole("radio", { name: "нет" }).click();
  await expect(repeat.getByRole("radio", { name: "нет" })).toHaveAttribute("aria-checked", "true");
  await expect(yamlBox).toHaveValue(/is_repeat: false/);
  await expect(page.getByLabel("Просрочек было")).toHaveValue("0");
  await expect(page.getByText("−50 к обычному · мягче")).toBeVisible();
  await expect(page.getByRole("tabpanel").getByText("Ликвидность")).toHaveCount(0);
});

// T23: ролей три — правила меняет admin; оператор сюда не допускается.
test("оператор не видит раздел «Правила и пороги» и получает «недостаточно прав» по прямому адресу", async ({
  page,
}) => {
  const seed = loadSeed();
  await login(page, seed.operator.email, seed.operator.password);

  await expect(page.getByRole("link", { name: "Правила и пороги" })).toHaveCount(0);

  await page.goto("/rulesets");
  await expect(page.getByText("Недостаточно прав.")).toBeVisible();
});

// Экспертный режим: рядом с YAML — справочник полей с поиском.
test("справочник полей YAML: поиск находит признаки просрочки по КИ", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto("/rulesets");

  await page.getByRole("button", { name: "Показать YAML" }).click();
  const reference = page.getByRole("complementary", { name: "Справочник полей" });
  await reference.getByLabel("Поиск по справочнику полей").fill("просрочк");
  await expect(reference.getByText("features.bki_max_overdue_6mo / 12mo / 24mo")).toBeVisible();
  await expect(reference.getByText("limits.amount_min / amount_max")).toHaveCount(0);
});

// Клик по полю в справочнике — переход к нему в тексте YAML.
test("справочник полей: клик по полю выделяет его строку в YAML", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto("/rulesets");

  await page.getByRole("button", { name: "Показать YAML" }).click();
  const reference = page.getByRole("complementary", { name: "Справочник полей" });
  await reference.getByLabel("Поиск по справочнику полей").fill("cache_days");
  await reference.getByRole("button", { name: /bki\.cache_days/ }).click();

  const selected = await page.getByLabel("YAML конфига правил").evaluate((el) => {
    const t = el as HTMLTextAreaElement;
    return t.value.slice(t.selectionStart, t.selectionEnd);
  });
  expect(selected.trim()).toMatch(/^cache_days:\s*\d+/);
});
