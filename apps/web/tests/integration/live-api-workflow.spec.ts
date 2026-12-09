import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import path from "node:path";

import { expect, test, type Page } from "@playwright/test";

type ObservedApiResponse = {
  method: string;
  path: string;
  status: number;
  marker: string | null;
};

type JsonResponse = { status: number; body: any };

function requiredEnv(name: string): string {
  const value = process.env[name];
  if (!value) throw new Error(`Use run-live-api-integration.ps1 to provide ${name}.`);
  return value;
}

const apiBaseURL = requiredEnv("INTEGRATION_API_BASE_URL");
const projectRoot = requiredEnv("INTEGRATION_PROJECTS_ROOT");
const apiRequestsLog = requiredEnv("INTEGRATION_API_REQUESTS_LOG");
const syntheticAuditLog = requiredEnv("INTEGRATION_SYNTHETIC_AUDIT_LOG");

function collectApiResponses(page: Page): { responses: ObservedApiResponse[]; settled: Promise<void>[] } {
  const responses: ObservedApiResponse[] = [];
  const settled: Promise<void>[] = [];
  page.on("response", (response) => {
    if (!response.url().startsWith(apiBaseURL)) return;
    settled.push((async () => {
      responses.push({
        method: response.request().method(),
        path: new URL(response.url()).pathname,
        status: response.status(),
        marker: await response.headerValue("x-novelflow-integration-server"),
      });
    })());
  });
  return { responses, settled };
}

function readJsonLines(filePath: string): any[] {
  try {
    return readFileSync(filePath, "utf8")
      .split(/\r?\n/)
      .filter(Boolean)
      .map((line) => JSON.parse(line));
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return [];
    throw error;
  }
}

async function browserGetJson(page: Page, url: string): Promise<JsonResponse> {
  // Engineering assertions use a test-owned API client, never the product UI.
  const response = await page.request.get(url);
  return { status: response.status(), body: await response.json() };
}

async function waitForOrchestrationCompletion(page: Page, projectPrefix: string) {
  await expect.poll(async () => {
    const response = await browserGetJson(page, `${projectPrefix}/build-graph/orchestrations/current`);
    return response.status === 200 ? response.body?.status : null;
  }, {
    message: "the real API orchestration must finish before the browser continues",
    timeout: 240_000,
    intervals: [1_000, 2_000, 3_000],
  }).toBe("completed");
}

async function waitForCandidate(page: Page, chapterNumber: number) {
  const candidate = page.getByLabel("候选稿", { exact: true });
  await expect(candidate).toBeVisible();
  await expect(candidate).toContainText(new RegExp(`第\\s*${chapterNumber}\\s*章`));
  return candidate;
}

async function assertBrowserHitRealApi(
  settled: Promise<void>[],
  responses: ObservedApiResponse[],
  pathSuffix: string,
  method: string,
  expectedStatus?: number,
) {
  await Promise.all(settled);
  const matching = responses.filter((item) => item.method === method && item.path.endsWith(pathSuffix));
  expect(matching, `${method} ${pathSuffix} must reach the isolated FastAPI server`).not.toHaveLength(0);
  expect(matching.every((item) => item.marker === "synthetic"), "response marker must come from the real test server").toBe(true);
  if (expectedStatus !== undefined) {
    expect(matching.some((item) => item.status === expectedStatus)).toBe(true);
  }
  const serverRequests = readJsonLines(apiRequestsLog);
  expect(serverRequests.some((item) => item.method === method && item.path.endsWith(pathSuffix))).toBe(true);
}

test("live API: create, plan, preserve blocked candidate, confirm once, refresh, and continue", async ({ page }) => {
  test.setTimeout(360_000);
  const { responses, settled } = collectApiResponses(page);
  const idea = "失业律师收到陌生人的遗嘱后，必须核清一笔被改写的旧账。";

  await page.goto("/projects/new");
  await page.getByLabel("小说类型").selectOption("urban");
  await page.getByRole("textbox", { name: /^灵感/ }).fill(idea);
  await page.getByRole("button", { name: "创建小说" }).click();
  await expect(page).toHaveURL(/\/projects\/file%3A[^/]+\/setup$/);

  const projectId = decodeURIComponent(new URL(page.url()).pathname.split("/")[2]);
  const projectPrefix = `${apiBaseURL}/file-projects/${encodeURIComponent(projectId)}`;
  await expect(page.getByRole("heading", { name: "选择故事核心" })).toBeVisible();
  await page.getByRole("button", { name: "生成故事方向" }).click();
  await page.getByRole("radio", { name: /雨夜遗嘱/ }).check();
  await page.getByRole("button", { name: "采用这个方向" }).click();
  await expect(page).toHaveURL(new RegExp(`${encodeURIComponent(projectId)}/build$`));
  await expect(page.getByRole("heading", { name: "准备故事", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "开始准备故事" }).click();
  await expect(page.getByRole("button", { name: "生成规划", exact: true })).toBeVisible();
  await page.getByRole("button", { name: "生成规划" }).click();
  await waitForOrchestrationCompletion(page, projectPrefix);
  await expect(page.getByRole("link", { name: "开始写作", exact: true })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("button", { name: "生成规划", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "开始写作" }).click();
  await expect(page.getByRole("button", { name: "生成第一章" })).toBeEnabled();

  await page.getByRole("button", { name: "生成第一章" }).click();
  const blockedCandidate = await waitForCandidate(page, 1);
  await expect(blockedCandidate).toContainText("正文与已确认的故事事实存在冲突");
  await expect(page.locator("main")).not.toContainText(/canon|artifact|revision|preflight|raw JSON|validation_failed/i);

  const beforeConfirmation = await browserGetJson(page, `${projectPrefix}/candidates?chapter_number=1`);
  expect(beforeConfirmation.status).toBe(200);
  const blockedId = beforeConfirmation.body.items.find((item: any) => item.status === "pending")?.candidate_id;
  expect(blockedId).toBeTruthy();
  await expect(blockedCandidate.getByRole("button", { name: "确认提交" })).toBeDisabled();
  // A direct client still cannot bypass the original hard gate.
  const rejectedConfirmation = await page.request.post(`${projectPrefix}/candidates/${blockedId}/confirm`);
  expect(rejectedConfirmation.status()).toBe(400);
  expect((await rejectedConfirmation.json()).detail).toContain("canon.hard_blocker");
  await expect(blockedCandidate).toBeVisible();

  const blockedProject = await browserGetJson(page, projectPrefix);
  expect(blockedProject.status).toBe(200);
  expect(blockedProject.body.branches[0].current_chapter).toBe(0);
  const afterRejectedConfirmation = await browserGetJson(page, `${projectPrefix}/candidates?chapter_number=1`);
  const retainedBlocked = afterRejectedConfirmation.body.items.find((item: any) => item.candidate_id === blockedId);
  expect(retainedBlocked?.status).toBe("pending");

  await page.goto(`/projects/${encodeURIComponent(projectId)}/write?chapter=1`);
  await page.reload();
  const recoveredCandidate = await waitForCandidate(page, 1);
  await expect(recoveredCandidate).toContainText("正文与已确认的故事事实存在冲突");
  await recoveredCandidate.getByRole("button", { name: "丢弃候选稿" }).click();
  await expect(page.getByLabel("候选稿", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "生成第一章" }).click();

  const cleanCandidate = await waitForCandidate(page, 1);
  await expect(cleanCandidate).not.toContainText("合成 Canon blocker");
  const generatedOnce = await browserGetJson(page, `${projectPrefix}/candidates?chapter_number=1`);
  const cleanId = generatedOnce.body.items.find((item: any) => item.status === "pending")?.candidate_id;
  expect(cleanId).toBeTruthy();
  const confirmedResponse = page.waitForResponse((response) =>
    response.url().endsWith("/product/actions")
      && response.request().method() === "POST",
  );
  await cleanCandidate.getByRole("button", { name: "确认提交" }).click();
  const confirmed = await confirmedResponse;
  expect(confirmed.status()).toBe(200);
  await expect(page).toHaveURL(new RegExp(`${encodeURIComponent(projectId)}/write\\?chapter=1$`));

  const afterHumanConfirmation = await browserGetJson(page, projectPrefix);
  expect(afterHumanConfirmation.body.branches[0].current_chapter).toBe(1);
  const confirmedCandidates = await browserGetJson(page, `${projectPrefix}/candidates?chapter_number=1`);
  expect(confirmedCandidates.body.items.filter((item: any) => item.status === "confirmed").map((item: any) => item.candidate_id)).toEqual([cleanId]);

  await page.reload();
  await expect(page.locator(".ws-reader__body")).toContainText("律师核对第1章");
  await expect(page.getByRole("button", { name: "生成下一章" })).toBeEnabled();
  await page.getByRole("button", { name: "生成下一章" }).click();
  const chapterTwoCandidate = await waitForCandidate(page, 2);
  await expect(chapterTwoCandidate).toBeVisible();
  const afterRefresh = await browserGetJson(page, projectPrefix);
  expect(afterRefresh.body.branches[0].current_chapter).toBe(1);

  await assertBrowserHitRealApi(settled, responses, "/file-projects", "POST", 201);
  await assertBrowserHitRealApi(settled, responses, "/product/actions", "POST", 200);
  await assertBrowserHitRealApi(settled, responses, "/product/build", "GET", 200);
  await assertBrowserHitRealApi(settled, responses, "/product/write", "GET", 200);
  expect(responses.some(item => /\/public-build|\/build-graph|\/candidates/.test(item.path))).toBe(false);

  const syntheticEvents = readJsonLines(syntheticAuditLog);
  expect(syntheticEvents.some((item) => item.kind === "model" && item.task_id === "story_core")).toBe(true);
  expect(syntheticEvents.some((item) => item.kind === "candidate" && item.chapter_number === 1 && item.hard_blocked)).toBe(true);
  expect(syntheticEvents.some((item) => item.kind === "candidate" && item.chapter_number === 2 && !item.hard_blocked)).toBe(true);
  expect(readJsonLines(apiRequestsLog).some((item) => item.method === "POST" && item.path.endsWith(`/candidates/${blockedId}/confirm`) && item.status_code >= 400)).toBe(true);
  expect(confirmedCandidates.body.items.filter((item: any) => item.status === "confirmed")).toHaveLength(1);
  await test.info().attach("real-api-requests.jsonl", { path: apiRequestsLog, contentType: "application/x-ndjson" });
  await test.info().attach("synthetic-injection-audit.jsonl", { path: syntheticAuditLog, contentType: "application/x-ndjson" });
});

test("live API: a new book can write chapter one with only its own chapter outline", async ({ page }) => {
  const firstEvent = readJsonLines(syntheticAuditLog).length;
  const project = await page.request.post(`${apiBaseURL}/file-projects`, {
    data: { mode: "blank", title: "首章即可开写", novel_type_id: "urban" },
  });
  expect(project.status()).toBe(201);
  const encodedId = encodeURIComponent((await project.json()).project_id);
  const prefix = `${apiBaseURL}/file-projects/${encodedId}`;
  await page.goto(`/projects/${encodedId}/build`);
  await page.getByRole("button", { name: "开始准备故事" }).click();
  await page.getByRole("button", { name: "生成规划", exact: true }).click();
  await waitForOrchestrationCompletion(page, prefix);
  const graph = await browserGetJson(page, `${prefix}/build-graph`);
  expect(graph.body.opening_chapter_count).toBe(1);
  await page.getByRole("link", { name: "开始写作", exact: true }).click();
  await page.getByRole("button", { name: "生成第一章" }).click();
  await expect(await waitForCandidate(page, 1)).toContainText("律师核对第1章");
  const plans = readJsonLines(syntheticAuditLog).slice(firstEvent)
    .filter((item) => item.kind === "model" && item.task_id.startsWith("chapter_outline_"));
  expect(plans.map((item) => item.task_id)).toEqual(["chapter_outline_1"]);
});

test("live API: cross-volume planning from a labeled synthetic confirmed-volume fixture", async ({ page }) => {
  test.setTimeout(360_000);
  const firstEvent = readJsonLines(syntheticAuditLog).length;
  const seedOutput = execFileSync(
    "python",
    [path.join(__dirname, "seed_end_of_volume.py"), projectRoot],
    { encoding: "utf8", env: process.env },
  );
  const fixture = JSON.parse(seedOutput) as { label: string; project_id: string; confirmed_through: number };
  expect(fixture.label).toBe("SYNTHETIC VALID END-OF-VOLUME FIXTURE");
  expect(fixture.confirmed_through).toBe(50);

  const { responses, settled } = collectApiResponses(page);
  const encodedId = encodeURIComponent(fixture.project_id);
  await page.goto(`/projects/${encodedId}/build`);
  const graph = await browserGetJson(page, `${apiBaseURL}/file-projects/${encodedId}/build-graph`);
  expect(graph.status).toBe(200);
  expect(graph.body.opening_confirmed_through).toBe(50);
  expect(graph.body.opening_next_volume_available).toBe(true);
  await expect(page.getByRole("button", { name: "规划下一卷" })).toBeVisible();

  await page.getByRole("button", { name: "规划下一卷" }).click();
  await waitForOrchestrationCompletion(page, `${apiBaseURL}/file-projects/${encodedId}`);
  const nextWindow = await browserGetJson(page, `${apiBaseURL}/file-projects/${encodedId}/build-graph`);
  expect(nextWindow.body.opening_chapter_count).toBe(53);
  expect(nextWindow.body.tasks.some((task: { task_id: string }) => task.task_id === "chapter_outline_54")).toBe(false);
  await expect(page.getByRole("link", { name: "开始写作", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "开始写作" }).click();
  await expect(page.getByRole("button", { name: "生成下一章" })).toBeEnabled();
  await page.getByRole("button", { name: "生成下一章" }).click();
  const candidate = await waitForCandidate(page, 51);
  await expect(candidate).toContainText("律师核对第51章");

  await assertBrowserHitRealApi(settled, responses, "/product/actions", "POST", 200);
  await assertBrowserHitRealApi(settled, responses, "/product/build", "GET", 200);
  await assertBrowserHitRealApi(settled, responses, "/outline/volume-workflow", "GET", 200);
  await assertBrowserHitRealApi(settled, responses, "/generation-jobs", "POST", 200);
  await assertBrowserHitRealApi(settled, responses, "/candidates", "GET", 200);
  await expect(page.locator("main")).not.toContainText(/artifact|revision|preflight|provenance|validation_failed/i);
  const syntheticEvents = readJsonLines(syntheticAuditLog).slice(firstEvent);
  expect(syntheticEvents.filter((item) => item.kind === "model" && item.task_id.startsWith("chapter_outline_")).map((item) => item.task_id))
    .toEqual(["chapter_outline_51", "chapter_outline_52", "chapter_outline_53"]);
  expect(syntheticEvents.some((item) => item.kind === "candidate" && item.chapter_number === 51 && !item.hard_blocked)).toBe(true);
  await test.info().attach("real-api-requests.jsonl", { path: apiRequestsLog, contentType: "application/x-ndjson" });
  await test.info().attach("synthetic-injection-audit.jsonl", { path: syntheticAuditLog, contentType: "application/x-ndjson" });
});
