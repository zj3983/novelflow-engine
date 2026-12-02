import { expect, test, type Page, type Route } from "@playwright/test";
import type { SkillPackSummary } from "../lib/api";
import catalog from "../../../packages/story_core/skill_catalog.json";

const skillPack = {
  schema_version: "skill-pack/v1",
  skill_id: "commercial-shuangwen",
  name: "Commercial Shuangwen",
  version: "1.0.0",
  description: "Focused writing methods.",
  module_count: 2,
  modules: [
    { module_id: "writer-execution", title: "Writer Execution", purposes: ["writer"],
      presentation: {category: "writing", title: "商业爽文正文", description: "按章纲写作正文。"} },
    { module_id: "genre-examples", title: "Genre Examples", purposes: ["outline", "chapter_plan", "writer"],
      presentation: {category: "planning", title: "分题材爽文示例", description: "规划章节节奏。"} },
  ],
};

type SelectionMode = "legacy_all" | "explicit";

function projectResponse(
  projectId: string,
  moduleIds: string[] | null,
  selectionMode?: SelectionMode,
) {
  return {
    project_id: projectId,
    title: "Skill Selection Test",
    source_path: "",
    seed_outline: "",
    world_summary: "",
    current_focus: "",
    author_constraints: [],
    world_blueprint: {},
    character_profiles: [],
    relationship_graph: [],
    enabled_skill_ids: ["commercial-shuangwen"],
    enabled_skill_module_ids: moduleIds,
    ...(selectionMode ? { skill_module_selection_mode: selectionMode } : {}),
    status: "draft",
    pipeline_stage: "draft",
    active_story_id: "",
    branches: [],
    publishing_assets: { schema_version: "publishing-assets/v1", synopsis: null, cover: null },
  };
}

async function routeSkillsProject(
  page: Page,
  projectId: string,
  initialProject: ReturnType<typeof projectResponse>,
  packs: SkillPackSummary[] = [skillPack],
) {
  let project = initialProject;
  const updates: Array<Record<string, unknown>> = [];
  await page.route(`**/projects/${projectId}`, async (route: Route) => {
    if (route.request().method() === "PUT") {
      const payload = route.request().postDataJSON() as Record<string, unknown>;
      updates.push(payload);
      project = {
        ...project,
        ...payload,
        skill_module_selection_mode: "explicit",
      };
    }
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(project) });
  });
  await page.route("**/skill-packs", async (route) => {
    await route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(packs) });
  });
  return updates;
}

test("legacy mode retains the selected submodules when the pack entry is disabled", async ({ page }) => {
  const projectId = "ui-legacy-skills";
  const updates = await routeSkillsProject(
    page,
    projectId,
    projectResponse(projectId, [], "legacy_all"),
  );

  await page.goto(`/projects/${projectId}/skills`);
  await expect(page.getByRole("checkbox", { name: "启用商业爽文正文", exact: true })).toBeChecked();
  await page.getByRole("button", { name: /大纲与设定/ }).click();
  await expect(page.getByRole("checkbox", { name: "启用分题材爽文示例", exact: true })).toBeChecked();
  await page.getByText("管理技能库", { exact: true }).click();
  await page.getByText(skillPack.name, { exact: true }).first().click();
  const rootToggle = page.getByRole("checkbox", { name: `启用${skillPack.name}包入口`, exact: true });
  await expect(rootToggle).toBeChecked();

  await rootToggle.click();
  await expect.poll(() => updates.length).toBe(1);
  expect(updates[0]).toMatchObject({
    enabled_skill_ids: ["commercial-shuangwen"],
    enabled_skill_module_ids: [
      "commercial-shuangwen::writer-execution",
      "commercial-shuangwen::genre-examples",
    ],
  });
  await expect(rootToggle).not.toBeChecked();
});

test("explicit empty mode renders no selected modules", async ({ page }) => {
  const projectId = "ui-explicit-empty-skills";
  await routeSkillsProject(page, projectId, projectResponse(projectId, [], "explicit"));

  await page.goto(`/projects/${projectId}/skills`);
  await expect(page.getByRole("checkbox", { name: "启用商业爽文正文", exact: true })).not.toBeChecked();
  await page.getByRole("button", { name: /大纲与设定/ }).click();
  await expect(page.getByRole("checkbox", { name: "启用分题材爽文示例", exact: true })).not.toBeChecked();
  await expect(page.getByText("0 个模块启用")).toBeVisible();
});

test("older responses without a mode flag retain null-based legacy behavior", async ({ page }) => {
  const projectId = "ui-old-backend-skills";
  await routeSkillsProject(page, projectId, projectResponse(projectId, null));

  await page.goto(`/projects/${projectId}/skills`);
  await expect(page.getByRole("checkbox", { name: "启用商业爽文正文", exact: true })).toBeChecked();
  await expect(page.getByText("3 个模块启用")).toBeVisible();
});

test("the writing category offers scene-based Geng8 references and saves the choice", async ({ page }) => {
  const projectId = "ui-scene-slang";
  const packId = "chinese-webnovel-skills";
  const pack = {
    ...skillPack, skill_id: packId,
    modules: [{ module_id: "slang", title: "slang", presentation: catalog[packId].slang }],
  };
  const updates = await routeSkillsProject(
    page, projectId, { ...projectResponse(projectId, [], "explicit"), enabled_skill_ids: [] }, [pack],
  );
  await page.goto(`/projects/${projectId}/skills`);
  const card = page.getByRole("article").filter({ has: page.getByRole("heading", { name: "联网融梗" }) });
  await expect(card).toContainText("梗吧词典月榜和 RSS");
  await expect(card).toContainText("全章可以不用");
  const toggle = card.getByRole("checkbox", { name: "启用联网融梗" });
  await toggle.click();
  await expect.poll(() => updates.at(-1)).toMatchObject({
    enabled_skill_ids: [packId], enabled_skill_module_ids: [`${packId}::slang`],
  });
  await expect(toggle).toBeChecked();
});

test("the catalog separates AI prose polishing from detection and saves the selected module", async ({ page }) => {
  const projectId = "ui-skill-categories";
  const chinesePack = {
    ...skillPack,
    skill_id: "chinese-webnovel-skills",
    name: "chinese-webnovel-skills",
    modules: [
      { module_id: "deslop", title: "deslop", purposes: ["writer", "style"],
        presentation: {category: "polish", title: "正文去 AI 味", description: "处理正文中的套话。"} },
      { module_id: "aidetect", title: "aidetect", purposes: ["reviewer"],
        presentation: {category: "review", title: "AI 味检测", description: "定位句式重复。"} },
    ],
  };
  const importedPack = {
    ...skillPack,
    skill_id: "imported-test",
    modules: [{ module_id: "draft-method", title: "另一个写作方法", purposes: ["writer"] }],
  };
  const updates = await routeSkillsProject(
    page,
    projectId,
    { ...projectResponse(projectId, [], "explicit"), enabled_skill_ids: [] },
    [chinesePack, importedPack],
  );

  await page.goto(`/projects/${projectId}/skills`);
  await expect(page.getByRole("heading", { name: "另一个写作方法", exact: true })).toBeVisible();
  await expect(page.getByLabel("包含 SKILL.md 的本地目录")).toBeHidden();
  const categories = page.getByRole("navigation", { name: "技能分类" });
  await categories.getByRole("button", { name: /去 AI 味与润色/ }).click();
  const polish = page.getByRole("region", { name: "去 AI 味与润色", exact: true });
  await expect(polish.getByRole("heading", { name: "正文去 AI 味", exact: true })).toBeVisible();
  await expect(polish.getByRole("heading", { name: "AI 味检测", exact: true })).toHaveCount(0);
  const polishToggle = polish.getByRole("checkbox", { name: "启用正文去 AI 味", exact: true });
  await polishToggle.click();
  await expect.poll(() => updates.at(-1)).toMatchObject({
    enabled_skill_ids: ["chinese-webnovel-skills"],
    enabled_skill_module_ids: ["chinese-webnovel-skills::deslop"],
  });
  await expect(polishToggle).toBeChecked();

  await categories.getByRole("button", { name: /审稿与校对/ }).click();
  const review = page.getByRole("region", { name: "审稿与校对", exact: true });
  await expect(review.getByRole("heading", { name: "AI 味检测", exact: true })).toBeVisible();
  await expect(review.getByRole("checkbox", { name: "启用AI 味检测", exact: true })).not.toBeChecked();
});
