// Поручитель — своим блоком в «Проверках» (08.12.2026): ФИО и его проверки,
// у ФССП и Федресурса — кнопки под строкой, как у заявителя.
import { test, expect } from "@playwright/test";
import { loadSeed } from "./fixtures";
import { login } from "./login";

test("поручитель: свой блок с ФИО и кнопками ФССП и Федресурса", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto(`/applications/${seed.gray_fssp.id}`);

  const card = page.locator("#chk-guarantor");
  await expect(card).toContainText(seed.gray_fssp.guarantor.last_name);
  await expect(card.locator(".chk__row").filter({ hasText: "ФССП" }).getByRole("button", { name: /Проверить/ })).toBeVisible();
  await expect(card.locator(".chk__row").filter({ hasText: "Федресурс" }).getByRole("button", { name: "Банкротства нет" })).toBeVisible();
  // В «Долгах и банкротстве» — только заявитель.
  await expect(page.locator(".chk__area--debts .chk__who")).toHaveCount(0);
  // Шаги: ФССП и банкротство поручителя — в полосе «Что сделать дальше».
  await expect(page.getByTestId("next-steps")).toContainText("ФССП поручителя");
});
