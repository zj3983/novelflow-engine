import { fetchJson, fileProjectPath, isFileProjectId } from "./api-client";
import type {
  CandidateDraft,
  CandidateListResponse,
  ChapterBundle,
  FileStoryOverview,
  GenerationJobResponse,
  ProjectResponse,
  ProjectWritingResume,
} from "./api";

export type CandidateWorkflow = {
  revision: string;
  source_revision: string | null;
  can_edit: boolean;
  can_recheck: boolean;
  review_state: string;
  changes: Array<{
    change_id: string;
    change: Record<string, unknown> & { source_sentence: string };
    verdict: "supported" | "unsupported" | "uncertain" | null;
  }> | null;
};

type CandidateDetail = { candidate: CandidateDraft; workflow: CandidateWorkflow };

export function writingResumeLabel(resume: ProjectWritingResume): string {
  const label = {
    generating: "生成中",
    reviewing: "复查中",
    pending: "候选稿待确认",
    needs_review: "候选稿待复查",
    interrupted: "生成已中断",
    failed: "生成失败",
  }[resume.kind];
  return `第 ${resume.chapter_number} 章${label}`;
}

export function writingResumeHref(projectId: string, resume: ProjectWritingResume): string {
  const query = new URLSearchParams({ chapter: String(resume.chapter_number) });
  if (resume.candidate_id) query.set("candidate", resume.candidate_id);
  return `/projects/${encodeURIComponent(projectId)}/write?${query}`;
}

export function fetchFileProjectCandidate(projectId: string, candidateId: string): Promise<CandidateDetail> {
  return fetchJson(candidatePath(projectId, candidateId), { method: "GET" });
}

export function saveFileProjectCandidate(
  projectId: string, candidateId: string, body: string, revision: string, sourceRevision: string,
): Promise<CandidateDetail> {
  return fetchJson(`${candidatePath(projectId, candidateId)}/edit`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ body, expected: revision, expected_source: sourceRevision }),
  });
}

export function recheckFileProjectCandidate(
  projectId: string, candidateId: string, revision: string,
): Promise<GenerationJobResponse> {
  return fetchJson(`${candidatePath(projectId, candidateId)}/recheck`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ expected: revision }),
  });
}

export async function fetchFileProjectCandidates(
  projectId: string,
  chapterNumber?: number,
): Promise<CandidateListResponse> {
  if (!isFileProjectId(projectId)) throw new Error("candidates_only_support_file_projects");
  const query = Number.isInteger(chapterNumber) ? `?chapter_number=${chapterNumber}` : "";
  return await fetchJson(`${fileProjectPath(projectId)}/candidates${query}`, { method: "GET" });
}

export async function discardFileProjectCandidate(
  projectId: string,
  candidateId: string,
): Promise<{ candidate: CandidateDraft }> {
  return await fetchJson(
    `${candidatePath(projectId, candidateId)}/discard`,
    { method: "POST" },
  );
}

export async function confirmFileProjectCandidate(
  projectId: string,
  candidateId: string,
  force = false,
  revision?: string,
): Promise<{ candidate: CandidateDraft; project: ProjectResponse; overview: FileStoryOverview; chapter: ChapterBundle }> {
  const query = new URLSearchParams({ compact: "true" });
  if (force) query.set("force", "true");
  if (revision) query.set("expected", revision);
  return await fetchJson(
    `${candidatePath(projectId, candidateId)}/confirm?${query}`,
    { method: "POST" },
    900_000,
  );
}

function candidatePath(projectId: string, candidateId: string): string {
  if (!isFileProjectId(projectId)) throw new Error("candidates_only_support_file_projects");
  return `${fileProjectPath(projectId)}/candidates/${encodeURIComponent(candidateId)}`;
}

export type OpeningScene = { goal: string; obstacle: string; payoff: string };
export type FutureIntent = { text: string; source: string; from_chapter: number };

export function fetchOpeningTrial(projectId: string): Promise<OpeningScene> {
  return fetchJson(`${fileProjectPath(projectId)}/opening-trial`, { method: "GET" });
}

export function saveOpeningTrial(projectId: string, scene: OpeningScene): Promise<OpeningScene> {
  return fetchJson(`${fileProjectPath(projectId)}/opening-trial`, {
    method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(scene),
  });
}

export function fetchFutureIntent(projectId: string): Promise<FutureIntent> {
  return fetchJson(`${fileProjectPath(projectId)}/future-intent`, { method: "GET" });
}

export function saveFutureIntent(projectId: string, text: string, source: string): Promise<FutureIntent> {
  return fetchJson(`${fileProjectPath(projectId)}/future-intent`, {
    method: "PUT", headers: { "content-type": "application/json" },
    body: JSON.stringify({ text, expected_source: source }),
  });
}
