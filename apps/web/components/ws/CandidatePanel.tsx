"use client";

import { useEffect, useRef, useState } from "react";

import { AnnotatedChapterBody } from "./AnnotatedChapterBody";
import { SimplifiedReview } from "./SimplifiedReview";
import { fetchGenerationJob, type CandidateDraft, type LengthReview, type SimplifiedReview as SimplifiedReviewData } from "../../lib/api";
import { fetchFileProjectCandidate, recheckFileProjectCandidate, saveFileProjectCandidate, type CandidateWorkflow } from "../../lib/project-candidate-api";
import { userFacingErrorMessage } from "../../lib/user-facing-error";

export function CandidatePanel({
  projectId,
  candidate,
  bodyChars,
  action,
  onConfirm,
  onForceConfirm,
  onDiscard,
  previousVersion,
  onRepair,
  onContextReview,
  repairDisabled,
  onSaved,
  onRefreshed,
  error,
}: {
  projectId: string;
  candidate: CandidateDraft;
  bodyChars: number;
  action: "confirm" | "force-confirm" | "discard" | null;
  onConfirm: (revision?: string) => void;
  onForceConfirm: (revision?: string) => void;
  onDiscard: () => void;
  previousVersion?: { title?: string; body: string };
  onRepair?: () => void;
  onContextReview?: () => void;
  repairDisabled?: boolean;
  onSaved: (draft: CandidateDraft) => void;
  onRefreshed: () => Promise<void>;
  error?: string | null;
}) {
  const [workflow, setWorkflow] = useState<CandidateWorkflow | null>(null);
  const [editedBody, setEditedBody] = useState<string | null>(null);
  const [previousDraft, setPreviousDraft] = useState<CandidateDraft | null>(null);
  const [working, setWorking] = useState<"saving" | "checking" | null>(null);
  const [notice, setNotice] = useState("");
  const [editError, setEditError] = useState("");
  const mounted = useRef(false);
  const candidateId = candidate.candidate_id;
  const parentId = candidate.review_binding?.parent;

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  useEffect(() => {
    let current = true;
    fetchFileProjectCandidate(projectId, candidateId)
      .then((result) => { if (current) setWorkflow(result.workflow ?? null); })
      .catch(() => { if (current) setWorkflow(null); });
    return () => { current = false; };
  }, [projectId, candidateId, candidate]);

  async function saveEdits() {
    if (!workflow?.source_revision || editedBody === null) return;
    setWorking("saving");
    setEditError("");
    setNotice("");
    try {
      const updated = await saveFileProjectCandidate(projectId, candidateId, editedBody, workflow.revision, workflow.source_revision);
      if (!mounted.current) return;
      setEditedBody(null);
      onSaved(updated.candidate);
    } catch (err) {
      if (mounted.current) setEditError(userFacingErrorMessage(err instanceof Error ? err.message : String(err)));
    } finally {
      if (mounted.current) setWorking(null);
    }
  }

  async function recheck() {
    if (!workflow) return;
    setWorking("checking");
    setEditError("");
    setNotice("");
    try {
      let job = await recheckFileProjectCandidate(projectId, candidateId, workflow.revision);
      while (job.status === "queued" || job.status === "running") {
        if (!mounted.current) return;
        setNotice(job.progress || "正在复查候选稿");
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        if (!mounted.current) return;
        job = await fetchGenerationJob(projectId, job.job_id);
      }
      if (!mounted.current) return;
      if (job.status !== "completed") throw new Error(job.error || "candidate_review_unavailable");
      setNotice(job.progress || "复查完成");
    } catch (err) {
      if (mounted.current) {
        setNotice("");
        setEditError(userFacingErrorMessage(err instanceof Error ? err.message : String(err)));
      }
    } finally {
      if (mounted.current) {
        await onRefreshed().catch(() => undefined);
        if (mounted.current) setWorking(null);
      }
    }
  }

  async function readPreviousDraft() {
    if (!parentId || previousDraft) return;
    setEditError("");
    try {
      const result = await fetchFileProjectCandidate(projectId, parentId);
      if (mounted.current) setPreviousDraft(result.candidate);
    } catch (err) {
      if (mounted.current) setEditError(userFacingErrorMessage(err instanceof Error ? err.message : String(err)));
    }
  }

  const hasQualityWarnings = candidate.quality_report?.ok === false;
  const lengthReview = candidate.quality_report?.length_review as LengthReview | undefined;
  const lengthBlocked = lengthReview?.acceptance_pass === false;
  const repair = candidate.quality_report?.review_repair as { edits?: Array<{ before: string; after: string; reason: string }> } | undefined;
  const candidateReview = candidate.quality_report?.simplified_review as SimplifiedReviewData | undefined;
  const reviewState = workflow?.review_state ?? candidate.review_binding?.state;
  const needsReview = reviewState === "unchecked" || reviewState === "stale";
  const reviewBlocked = candidateReview?.status === "blocked";
  const confirmationBlocked = needsReview || lengthBlocked || reviewBlocked;
  const busy = Boolean(action || working || repairDisabled);
  const hasReviewAdvice = (candidateReview?.total_issues ?? 0) > 0;
  const issueCount = candidateReview?.total_issues ?? (Array.isArray(candidate.quality_report?.issues)
    ? candidate.quality_report.issues.length
    : 0);
  return (
    <section className="ws-candidate" aria-label="候选稿">
      <header className="ws-candidate__head">
        <div>
          <p className="ws-candidate__eyebrow">第 {candidate.chapter_number} 章 · 候选稿</p>
          <h2>{candidate.chapter_title || `第 ${candidate.chapter_number} 章`}</h2>
          <p>{bodyChars} 字</p>
        </div>
      </header>
      <div className="ws-action-row ws-action-row--flush">
        {workflow?.can_edit && editedBody === null ? (
          <button className="ws-btn ws-btn--sm" type="button" disabled={busy} onClick={() => setEditedBody(candidate.body)}>编辑候选稿</button>
        ) : null}
        {workflow?.can_recheck ? (
          <button className="ws-btn ws-btn--sm" type="button" disabled={busy || editedBody !== null} onClick={() => void recheck()}>
            {working === "checking" ? "复查中..." : "重新检查"}
          </button>
        ) : null}
        {onContextReview ? <button className="ws-btn ws-btn--sm" type="button" disabled={busy || editedBody !== null} onClick={onContextReview}>上下文审稿</button> : null}
      </div>
      {notice ? <p className="ws-card__hint" role="status">{notice}</p> : null}
      {needsReview ? <p className="ws-card__hint" role="status">{reviewState === "stale" ? "本书的写作资料已更新，请重新检查这份稿件。" : "这份候选稿待重新检查。"}</p> : null}
      {hasQualityWarnings || lengthBlocked || hasReviewAdvice ? (
        <div className="ws-review-strip ws-review-strip--warning" role="status">
          <span className="ws-review-strip__mark" aria-hidden="true">!</span>
          <div>
            <strong>{lengthBlocked ? "字数未达标，修订后才能提交" : reviewBlocked ? "审稿发现必须修改的问题" : issueCount > 0 ? `${issueCount} 条内容提醒` : "有内容需要复核"}</strong>
            <p>{lengthBlocked
              ? `当前${bodyChars}字，目标${lengthReview?.min_chars ?? 4200}—${lengthReview?.max_chars ?? 4500}字，硬性范围${lengthReview?.hard_min_chars ?? 3800}—${lengthReview?.hard_max_chars ?? 4500}字。候选稿已保留，不会写入正式章节。`
              : reviewBlocked ? "展开审查查看原因，修订并复查后再提交。" : "建议读完候选稿后，再决定提交或丢弃。"}</p>
            {onRepair ? <button className="ws-btn ws-btn--sm" type="button" disabled={busy || editedBody !== null} onClick={onRepair}>按审查精修</button> : null}
          </div>
        </div>
      ) : null}
      {candidateReview ? <details className="ws-previous-version"><summary>查看候选稿审查</summary><SimplifiedReview report={candidateReview} compact /></details> : null}
      {repair?.edits?.length ? <details className="ws-previous-version">
        <summary>查看逐处修改（{repair.edits.length}处）</summary>
        {repair.edits.map((edit, index) => <div key={index}>
          <p><strong>原句：</strong>{edit.before}</p>
          <p><strong>改句：</strong>{edit.after}</p>
          <p className="ws-card__hint">{edit.reason}</p>
        </div>)}
      </details> : null}
      {editedBody !== null ? (
        <form onSubmit={(event) => { event.preventDefault(); void saveEdits(); }}>
          <label htmlFor="candidate-body">候选正文</label>
          <textarea
            className="ws-textarea"
            id="candidate-body"
            rows={20}
            value={editedBody}
            onChange={(event) => setEditedBody(event.target.value)}
            disabled={working === "saving"}
            required
          />
          <div className="ws-action-row ws-action-row--flush">
            <button className="ws-btn ws-btn--primary" type="submit" disabled={busy || !editedBody.trim() || editedBody === candidate.body}>
              {working === "saving" ? "保存中..." : "保存为新候选稿"}
            </button>
            <button className="ws-btn" type="button" disabled={busy} onClick={() => setEditedBody(null)}>取消编辑</button>
          </div>
        </form>
      ) : (
        <AnnotatedChapterBody body={candidate.body} qualityReport={candidate.quality_report} className="ws-reader__body ws-candidate__body" />
      )}
      {parentId ? (
        <details className="ws-previous-version" onToggle={(event) => { if (event.currentTarget.open) void readPreviousDraft(); }}>
          <summary>查看与上一版的差异</summary>
          {previousDraft ? <CandidateComparison previous={previousDraft.body} current={candidate.body} /> : null}
        </details>
      ) : null}
      {previousVersion ? (
        <details className="ws-previous-version">
          <summary>查看当前已提交版本</summary>
          <h3>{previousVersion.title || `第 ${candidate.chapter_number} 章`}</h3>
          <article className="ws-reader__body">
            {previousVersion.body.split(/\n{2,}/).map((paragraph, index) => (
              <p key={index}>{paragraph}</p>
            ))}
          </article>
        </details>
      ) : null}
      {workflow ? <CandidateFacts workflow={workflow} /> : null}
      {editError || error ? <p className="ws-error" role="alert">{editError || userFacingErrorMessage(error || "")}</p> : null}
      <footer className="ws-candidate__actions">
        <p>{candidate.operation === "regenerate" && candidate.chapter_title
          ? `确认后，目录将使用《${candidate.chapter_title}》，正文将采用这份重写稿。`
          : previousVersion ? "提交后会用候选稿替换当前版本。" : "确认后，候选稿会成为本章正文。"}</p>
        <div className="ws-toolbar">
          <button className="ws-btn ws-btn--sm" type="button" disabled={busy || editedBody !== null} onClick={onDiscard}>
            {action === "discard" ? "丢弃中..." : "丢弃候选稿"}
          </button>
          {hasQualityWarnings && !confirmationBlocked ? (
            <button className="ws-btn ws-btn--sm" type="button" disabled={busy || editedBody !== null} onClick={() => onForceConfirm(workflow?.revision)}>
              {action === "force-confirm" ? "提交中..." : "仍然采用"}
            </button>
          ) : null}
          <button className="ws-btn ws-btn--primary" type="button" disabled={busy || confirmationBlocked || editedBody !== null} onClick={() => onConfirm(workflow?.revision)}>
            {action === "confirm" ? "提交中..." : "确认提交"}
          </button>
        </div>
      </footer>
    </section>
  );
}

function CandidateComparison({ previous, current }: { previous: string; current: string }) {
  const before = previous.split("\n");
  const after = current.split("\n");
  let first = 0;
  while (first < Math.min(before.length, after.length) && before[first] === after[first]) first += 1;
  let endBefore = before.length;
  let endAfter = after.length;
  while (endBefore > first && endAfter > first && before[endBefore - 1] === after[endAfter - 1]) {
    endBefore -= 1;
    endAfter -= 1;
  }
  if (first === before.length && first === after.length) return <p>两版正文相同。</p>;
  return (
    <div className="ws-simple-grid">
      <div className="ws-simple-item">
        <strong>上一版</strong>
        <p className="ws-candidate__comparison-text">{before.slice(first, endBefore).join("\n") || "此处无正文"}</p>
      </div>
      <div className="ws-simple-item">
        <strong>当前版</strong>
        <p className="ws-candidate__comparison-text">{after.slice(first, endAfter).join("\n") || "此处无正文"}</p>
      </div>
    </div>
  );
}

function CandidateFacts({ workflow }: { workflow: CandidateWorkflow }) {
  const labels: Record<string, string> = {
    entity_additions: "新增人物或事物",
    entity_updates: "状态更新",
    relationship_changes: "关系变化",
    inventory_changes: "物品变化",
    task_progressions: "任务进展",
    location_movements: "地点变化",
    timeline_advances: "时间推进",
    foreshadowing_changes: "伏笔变化",
  };
  return (
    <details className="ws-previous-version">
      <summary>确认前查看拟入账事实{workflow.changes?.length ? `（${workflow.changes.length} 项）` : ""}</summary>
      {workflow.changes === null ? <p>这份稿件暂无变更记录，请结合正文核对。</p>
        : workflow.changes.length === 0 ? <p>本次没有提取到新的故事事实。</p>
        : <ul className="ws-list">{workflow.changes.map(({ change_id, change, verdict }) => {
          const kind = change_id.split(":")[0];
          const name = [change.canonical_name, change.item, change.marker, change.to_location, change.detail, change.notes]
            .find((value) => typeof value === "string" && value.trim());
          const quantity = typeof change.resulting_quantity === "number"
            ? ` · 余 ${change.resulting_quantity}`
            : typeof change.delta === "number" ? ` ${change.delta > 0 ? "+" : ""}${change.delta}` : "";
          return (
            <li className="ws-list__item" key={change_id}>
              <strong>{labels[kind] || "事实变化"}{typeof name === "string" ? ` · ${name}${quantity}` : ""}</strong>
              <span className="ws-card__hint">{verdict === "supported" ? "正文支持" : verdict === "unsupported" ? "正文不支持" : "语义待核实"}</span>
              <blockquote className="ws-card__hint">「{change.source_sentence}」</blockquote>
            </li>
          );
        })}</ul>}
    </details>
  );
}
