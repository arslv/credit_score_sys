// «Анкета» → клиент в «Портфеле» и «Назад» после «Изменить анкету» (09.12.2026).
import { test, expect } from "@playwright/test";
import { loadSeed } from "./fixtures";
import { login } from "./login";

test("меню «⋮» → «Анкета»: клиент в «Портфеле», «Назад» — в список", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto("/applications?view=all");

  const firstRow = page.locator("tbody tr").first();
  await expect(firstRow).toBeVisible({ timeout: 10_000 });
  await firstRow.getByRole("button", { name: "Действия с заявкой" }).click();
  await page.getByRole("menuitem", { name: "Анкета" }).click();

  await expect(page).toHaveURL(/\/clients\/[0-9a-f-]{36}$/);
  await expect(page.getByRole("heading", { name: "Заявки" })).toBeVisible();
  await page.locator(".back-link").getByRole("button").click();
  await expect(page).toHaveURL(/\/applications\?view=all$/);
});

test("кнопка «Анкета» в карточке ведёт к клиенту — и у наблюдателя", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.viewer.email, seed.viewer.password);
  await page.goto(`/applications/${seed.application.id}`);

  await page.getByRole("link", { name: "Анкета", exact: true }).click();
  await expect(page).toHaveURL(/\/clients\/[0-9a-f-]{36}$/);
  await expect(page.locator("tbody").getByText(`№${seed.application.number}`).first()).toBeVisible();
});

test("список → заявка → «Изменить анкету» → «К заявке» → «Назад» ведёт в список", async ({ page }) => {
  const seed = loadSeed();
  await login(page, seed.admin.email, seed.admin.password);
  await page.goto("/applications?view=all");

  const firstRow = page.locator("tbody tr").first();
  await expect(firstRow).toBeVisible({ timeout: 10_000 });
  await firstRow.getByRole("button", { name: "Действия с заявкой" }).click();
  await page.getByRole("menuitem", { name: "Открыть заявку" }).click();
  await expect(page).toHaveURL(/\/applications\/[0-9a-f-]{36}$/);
  const cardUrl = page.url();

  await page.getByRole("link", { name: "Изменить анкету" }).click();
  await expect(page).toHaveURL(/\/edit$/);
  await page.getByRole("button", { name: "К заявке" }).click();
  await expect(page).toHaveURL(cardUrl);

  await page.locator(".back-link").getByRole("button").click();
  await expect(page).toHaveURL(/\/applications\?view=all$/);

  // И кнопка браузера «Назад» ещё раз — не в анкету.
  await page.goForward();
  await expect(page).toHaveURL(cardUrl);
  await page.goBack();
  await expect(page).toHaveURL(/\/applications\?view=all$/);
});
