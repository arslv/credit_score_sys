// T23: рейтинг клиента (скоркарта заказчика) в карточке заявки — сумма и
// плитки критериев.
import { test, expect } from "@playwright/test";
import { loadSeed } from "./fixtures";
import { login } from "./login";

test("карточка: блок «Рейтинг клиента» с суммой и критериями", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto(`/applications/${seed.application.id}`);

  const rating = page.getByTestId("client-rating");
  await expect(rating.getByRole("heading", { name: "Рейтинг клиента" })).toBeVisible();
  // Плитка на каждый критерий: название и баллы.
  await expect(rating.locator(".cr-item")).toHaveCount(4);
  for (const criterion of ["Возраст", "Контакты", "Работа", "Прописка"]) {
    await expect(rating.locator(".cr-item__title", { hasText: criterion })).toBeVisible();
  }
  // Итог — сама сумма баллов скоркарты (08.12.2026): «N из 600», шкала 0 — 600.
  await expect(rating.locator(".cr__unit")).toHaveText("из 600");
  await expect(rating.locator(".cr__number")).toHaveText(/^−?\d{1,3}$/);
  await expect(rating.locator(".cr-scale__marker")).toHaveCount(1);
  await expect(rating.locator(".cr-scale__labels")).toHaveText("0600");
  // 07.12.2026: у сид-заявки нет ни работы, ни контактов — рейтинг ниже порога,
  // поручителя из CRM нет: красная строка в шапке с причиной.
  await expect(page.getByTestId("guarantor-required")).toContainText("Требуется поручитель");
  await expect(page.getByTestId("guarantor-required")).toContainText(/Требуется поручитель: рейтинг -?\d+ из 600\./);
  // 08.12.2026: «Что сделать дальше» — поручитель среди шагов.
  await expect(page.getByTestId("next-steps")).toContainText("Поручитель");
  await expect(page.locator("#chk-guarantor")).toContainText("Не указан");
});

// 09.12.2026: место работы есть, а в правилах его нет — плитка жёлтая,
// «Добавить →» ведёт в правила, где «Проверка» уже заполнена этим текстом.
// Ответ карточки подменяем: у сид-заявки работы нет.
async function withUnknownWork(page: import("@playwright/test").Page, applicationId: string) {
  await page.route(`**/api/applications/${applicationId}`, async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    for (const item of body.client_rating.items) {
      if (item.criterion === "work") Object.assign(item, { value: "ПЕД. колледж, педагог", points: 0, missing_in_rules: true });
    }
    await route.fulfill({ response, json: body });
  });
}

test("работы нет в правилах: жёлтая плитка и «Добавить →» прямо в правила", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await withUnknownWork(page, seed.application.id);
  await page.goto(`/applications/${seed.application.id}`);

  const work = page.getByTestId("client-rating").locator(".cr-item", { hasText: "Работа" });
  await expect(work).toHaveClass(/cr-item--missing/);
  await expect(work).toContainText("Нет в правилах");
  await work.getByRole("button", { name: "Работа: добавить в правила" }).click();

  await expect(page).toHaveURL(/\/rulesets\?tab=rating$/);
  await expect(page.getByLabel("Проверка: место работы или должность")).toHaveValue("ПЕД. колледж, педагог");
  await expect(page.getByRole("status").filter({ hasText: "Ни одна категория не подошла" })).toBeVisible();
});

test("работы нет в правилах: наблюдатель видит пометку без кнопки", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.viewer.email, seed.viewer.password);
  await withUnknownWork(page, seed.application.id);
  await page.goto(`/applications/${seed.application.id}`);

  const work = page.getByTestId("client-rating").locator(".cr-item", { hasText: "Работа" });
  await expect(work).toContainText("добавит администратор");
  await expect(work.getByRole("button")).toHaveCount(0);
});
