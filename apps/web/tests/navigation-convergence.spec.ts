import { expect, test } from "@playwright/test";

test("the main entry opens the project workbench and its settings", async ({ page }) => {
  await page.route(/\/projects\?lifecycle=active$/, async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: "[]" });
  });
  await page.route(/\/file-projects\?lifecycle=active$/, async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify([
      { project_id: "file:navigation", title: "导航验收作品", current_chapter: 3, status: "writing", storage_source: "file" },
    ]) });
  });

  await page.goto("/");
  await expect(page).toHaveURL(/\/projects$/);
  await expect(page.getByRole("heading", { name: "我的作品" })).toBeVisible();
  await expect(page.getByRole("link", { name: "导航验收作品" })).toHaveAttribute("href", "/projects/file%3Anavigation");
  const nav = page.getByRole("navigation", { name: "主导航" });
  await expect(nav.getByRole("link", { name: "我的作品", exact: true })).toHaveAttribute("aria-current", "page");
  const config = nav.getByRole("link", { name: "全局配置", exact: true });
  await config.click();
  await expect(page).toHaveURL(/\/config$/);
  await expect(config).toHaveAttribute("aria-current", "page");
  await expect(nav.getByRole("link", { name: "我的作品", exact: true })).toHaveAttribute("href", "/projects");
});

for (const retiredPath of ["/workspace", "/books", "/prototype/longform", "/longform/river-landscape.png"]) {
  test(`removed four-page workspace resource ${retiredPath} returns 404`, async ({ request }) => {
    expect((await request.get(retiredPath)).status()).toBe(404);
  });
}

test("the reserved new-project route does not show a fake project navigation", async ({ page }) => {
  await page.goto("/projects/new");
  await expect(page.getByRole("heading", { name: "新建小说" })).toBeVisible();

  const nav = page.getByRole("navigation", { name: "主导航" });
  await expect(nav.getByRole("link", { name: "我的作品" })).toBeVisible();
  await expect(nav.getByRole("link", { name: "全局配置", exact: true })).toHaveAttribute("href", "/config");
  await expect(nav.getByRole("list", { name: "写作与规划" })).toHaveCount(0);
  await expect(nav.getByRole("link", { name: "返回作品库" })).toHaveCount(0);
});

test("chapter-writing URLs stay directly available with project navigation", async ({ page }) => {
  const encodedId = encodeURIComponent("file:legacy-direct-entry");
  const legacyPath = `/projects/${encodedId}/write`;
  await page.route(new RegExp(`/file-(?:projects|stories)/${encodedId}(?:[/?]|$)`), async (route) => {
    await route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify({ detail: "fixture_not_found" }) });
  });

  const response = await page.goto(legacyPath, { waitUntil: "domcontentloaded" });
  expect(response?.status()).toBe(200);
  await expect(page).toHaveURL(new RegExp(`/projects/${encodedId}/write$`));
  await expect(page.getByRole("heading", { name: "章节", exact: true })).toBeVisible();

  const nav = page.getByRole("navigation", { name: "主导航" });
  const writing = nav.getByRole("list", { name: "写作与规划" }).getByRole("link", { name: "章节写作", exact: true });
  await expect(writing).toHaveAttribute("href", legacyPath);
  await expect(writing).toHaveAttribute("aria-current", "page");

  const story = nav.getByRole("list", { name: "人物与世界" });
  await expect(story.getByRole("link", { name: "世界观设定" })).toHaveAttribute("href", `/projects/${encodedId}/world`);
  const state = story.getByRole("link", { name: "剧情状态" });
  await expect(state).toBeVisible();
  await expect(nav.getByRole("list", { name: "创作工具" }).getByRole("link", { name: "创作技能" })).toBeVisible();
  await state.click();
  await expect(page).toHaveURL(new RegExp(`/projects/${encodedId}/sim$`));
  await expect(state).toHaveAttribute("aria-current", "page");
  await expect(nav.locator("[aria-current]")).toHaveCount(1);

  await page.goto(`/projects/${encodedId}/review?chapter=1`);
  await expect(writing).toHaveAttribute("aria-current", "location");
  await nav.getByRole("link", { name: "返回作品库" }).click();
  await expect(page).toHaveURL(/\/projects$/);
});

test("the narrow workspace menu closes after selecting a page", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route(/\/file-(?:projects|stories)\/file%3Amobile-navigation(?:[/?]|$)/, (route) => (
    route.fulfill({ status: 404, json: { detail: "fixture_not_found" } })
  ));
  await page.goto("/projects/file%3Amobile-navigation/write");

  const nav = page.getByRole("navigation", { name: "主导航" });
  const menu = nav.getByRole("button", { name: /导航菜单/ });
  const outline = nav.getByRole("link", { name: "故事大纲" });
  await expect(menu).toHaveText("章节写作");
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await expect(outline).toBeHidden();
  await menu.press("Enter");
  await expect(menu).toHaveAttribute("aria-expanded", "true");
  await expect(outline).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);

  await outline.click();
  await expect(page).toHaveURL(/\/outline$/);
  await expect(menu).toHaveText("故事大纲");
  await expect(menu).toHaveAttribute("aria-expanded", "false");
  await expect(outline).toBeHidden();
});
