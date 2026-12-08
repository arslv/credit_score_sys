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
