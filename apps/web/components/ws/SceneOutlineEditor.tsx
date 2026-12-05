"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import type { ChapterIndexEntry, ProjectChapterOutline, RollingOutlineChapter } from "../../lib/api";
import { saveSceneOutline } from "../../lib/project-outline-api";
import { userFacingErrorMessage } from "../../lib/user-facing-error";
import { ChapterOutlineCard, ChapterReadingDetails, ChapterStructureFields, outlineExcerpt, projectChapterExcerpt, rollingChapterExcerpt } from "./ChapterOutlineCard";

export function SceneOutlineEditor({ chapter, record, written, projectId, editInBuild, readFirst, onSaved }: {
  chapter: RollingOutlineChapter; record?: ProjectChapterOutline; written?: ChapterIndexEntry; projectId: string; editInBuild: boolean; readFirst: boolean;
  onSaved: (chapter: RollingOutlineChapter) => void;
}) {
  const [draft, setDraft] = useState(chapter);
  const [editing, setEditing] = useState(false);
  const [detailsEdited, setDetailsEdited] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const original: Partial<Omit<ProjectChapterOutline, "cast">> = { ...record, ...chapter };
  const hasOriginalDetails = original.payoff_contract || original.chapter_sop || original.must_include?.length
    || (original.scene_chain?.length && !chapter.scenes.length);
  const excerpt = outlineExcerpt(rollingChapterExcerpt(chapter), record ? projectChapterExcerpt(record) : undefined);
  const initialSummary = outlineExcerpt(chapter.chapter_goal) ? chapter.chapter_goal : excerpt;
  useEffect(() => { if (!editing) setDraft(chapter); }, [chapter, editing]);
  function patch(values: Partial<RollingOutlineChapter>, details = true) {
    if (details) setDetailsEdited(true);
    setDraft({ ...draft, ...values });
    setMessage("");
  }
  function toggleEditing() {
    setDraft({ ...chapter, chapter_goal: initialSummary });
    setDetailsEdited(false);
    setError("");
    setEditing(!editing);
  }
  async function save() {
    setBusy(true); setError("");
    try {
      const payload = detailsEdited ? {
        ...draft,
        cast: draft.cast.map(c => ({ ...c, name: c.name.trim() })).filter(c => c.name),
        foreshadowing: draft.foreshadowing.map(t => t.trim()).filter(Boolean),
      } : { ...draft, chapter_goal: draft.chapter_goal === initialSummary ? chapter.chapter_goal : draft.chapter_goal };
      const saved = await saveSceneOutline(projectId, payload, !detailsEdited);
      setDraft(saved); onSaved(saved); setEditing(false);
      setMessage("场景细纲已保存，写作将读取这一版；已有正文需另行修订。");
    } catch (caught) { setError(userFacingErrorMessage(caught)); }
    finally { setBusy(false); }
  }
  return <ChapterOutlineCard number={chapter.chapter_number} title={chapter.title}
    excerpt={excerpt}>
    <div className="ws-outline-item__head">
      <strong>场景细纲</strong>
      {editInBuild ? <Link href={`/projects/${encodeURIComponent(projectId)}/build`}>在开书准备中编辑章纲</Link>
      : <button type="button" className="ws-btn ws-btn--sm" disabled={busy} onClick={toggleEditing}>
        {editing ? "取消编辑" : "编辑场景细纲"}
      </button>}
    </div>
    {written ? <div className="ws-card__hint" role="note">
      <p>已有正文《{written.chapter_title}》。{written.chapter_title !== chapter.title ? "章名与当前规划不同，可以对照已有正文。" : "可对照已有正文核对场景。"}</p>
      <details><summary>对照现有正文摘要</summary><p>{written.summary || "暂无摘要，请阅读正文核对。"}</p></details>
      <Link href={`/projects/${encodeURIComponent(projectId)}/write?chapter=${chapter.chapter_number}`}>查看或修订第{chapter.chapter_number}章正文</Link>
    </div> : <p className="ws-card__hint">待写正文{chapter.source === "manual" ? " · 已人工编辑" : ""}</p>}
    {editing ? <fieldset disabled={busy} style={{ border: 0, padding: 0, minWidth: 0 }}>
      <label className="ws-outline-field"><span>章名</span><input className="ws-input" value={draft.title} onChange={e => patch({ title: e.target.value }, false)} /></label>
      <label className="ws-outline-field"><span>简要剧情</span><textarea className="ws-input" rows={3} value={draft.chapter_goal} onChange={e => patch({ chapter_goal: e.target.value }, false)} /></label>
      <details className="ws-writing-details"><summary>编辑场景、人物与伏笔</summary>
      <div className="ws-outline-grid">
        {([["core_conflict", "核心冲突"], ["gain", "获得"], ["cost", "代价"], ["hook", "章末落点"], ["state_delta", "状态变化"]] as const).map(([field, label]) => <label className="ws-outline-field" key={field}><span>{label}</span><textarea className="ws-input" rows={3} value={draft[field]} onChange={e => patch({ [field]: e.target.value })} /></label>)}
        <label className="ws-outline-field"><span>出场人物（每行一人）</span><textarea className="ws-input" rows={3} value={draft.cast.map(c => c.name).join("\n")} onChange={e => patch({ cast: e.target.value.split("\n").map(name => ({ ...draft.cast.find(c => c.name === name), name })) })} /></label>
        <label className="ws-outline-field"><span>伏笔（每行一条）</span><textarea className="ws-input" rows={3} value={draft.foreshadowing.join("\n")} onChange={e => patch({ foreshadowing: e.target.value.split("\n") })} /></label>
      </div>
      <h3>逐场景推进</h3>
      {draft.scenes.map((scene, index) => <div className="ws-outline-grid" key={index}>
        <strong>场景 {index + 1}</strong>
        {([["location", "地点"], ["action", "动作"], ["result", "结果"]] as const).map(([field, label]) => <label className="ws-outline-field" key={field}><span>场景{index + 1}{label}</span><textarea className="ws-input" rows={3} value={scene[field]} onChange={e => patch({ scenes: draft.scenes.map((s, i) => i === index ? { ...s, [field]: e.target.value } : s) })} /></label>)}
        <button className="ws-btn ws-btn--sm" type="button" disabled={draft.scenes.length <= 2} onClick={() => patch({ scenes: draft.scenes.filter((_, i) => i !== index) })}>删除场景{index + 1}</button>
      </div>)}
      <button className="ws-btn" type="button" disabled={draft.scenes.length >= 4} onClick={() => patch({ scenes: [...draft.scenes, { location: "", action: "", result: "" }] })}>增加场景</button>
      <p className="ws-card__hint">保留 2 至 4 个完整场景。</p>
      </details>
      <div className="ws-toolbar">
        <button className="ws-btn ws-btn--primary" type="button" onClick={() => void save()}>{busy ? "保存中…" : "保存本章细纲"}</button>
      </div>
    </fieldset> : readFirst ? <ChapterReadingDetails chapter={{ ...record, ...chapter }} excerpt={excerpt} /> : <div className="ws-outline-grid">
      <div className="ws-outline-field"><span>本章目标</span><p>{chapter.chapter_goal}</p></div>
      <div className="ws-outline-field"><span>核心冲突</span><p>{chapter.core_conflict}</p></div>
      <div className="ws-outline-field"><span>出场人物</span><p>{chapter.cast.map(c => c.name).join("、")}</p></div>
      <div className="ws-outline-field"><span>本章得失</span><p>获得：{chapter.gain}<br />代价：{chapter.cost}</p></div>
      <div className="ws-outline-field ws-outline-field--wide"><span>场景推进</span><ol>{chapter.scenes.map((scene, i) => <li key={i}>{scene.location}：{scene.action}，结果是{scene.result}。</li>)}</ol></div>
      <div className="ws-outline-field"><span>伏笔</span><p>{chapter.foreshadowing.join("；") || "无"}</p></div>
      <div className="ws-outline-field"><span>章末落点</span><p>{chapter.hook || "无下一章钩子"}</p></div>
      <div className="ws-outline-field ws-outline-field--wide"><span>状态变化</span><p>{chapter.state_delta}</p></div>
    </div>}
    {hasOriginalDetails ? <details className="ws-writing-details">
      <summary>原有章纲细节</summary>
      <div className="ws-outline-grid"><ChapterStructureFields chapter={original} /></div>
    </details> : null}
    {error ? <p role="alert" className="ws-outline-error">{error}</p> : null}
    {message ? <p role="status" className="ws-outline-message">{message}</p> : null}
  </ChapterOutlineCard>;
}
