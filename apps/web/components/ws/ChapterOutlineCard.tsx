"use client";

import { useState, type ReactNode } from "react";
import Link from "next/link";
import type { ChapterIndexEntry, ProjectChapterOutline, RollingOutlinePayload } from "../../lib/api";

export const outlineSentences = new Intl.Segmenter("zh", { granularity: "sentence" });
const emptyBeats = new Set(["待补充", "待补齐", "待完善", "待填写", "待规划", "待定", "待写", "暂无", "占位", "无", "无变化", "无新增代价", "todo", "tbd", "placeholder"]);

export function outlineExcerpt(...parts: (string | undefined)[]) {
  const seen = new Set<string>();
  const sentences: string[] = [];
  for (const part of parts) {
    for (const { segment } of outlineSentences.segment(part || "")) {
      const sentence = segment.trim();
      const key = sentence.replace(/[\s\p{P}]/gu, "");
      if (!key || emptyBeats.has(key.toLowerCase()) || seen.has(key)) continue;
      seen.add(key);
      sentences.push(/[。！？.!?…][”’」』）)]*$/u.test(sentence) ? sentence : sentence + "。");
      if (sentences.length === 3) return sentences.join("");
    }
  }
  return sentences.join("");
}

function existingPlotSummary(text?: string) {
  const excerpt = outlineExcerpt(text);
  return Array.from(outlineSentences.segment(excerpt)).length >= 2 ? excerpt : "";
}

export function projectChapterExcerpt(chapter: Partial<Omit<ProjectChapterOutline, "cast">>) {
  const authored = existingPlotSummary(chapter.action);
  if (authored) return authored;
  const contract = chapter.payoff_contract;
  const beats = chapter.chapter_sop;
  const scenes = chapter.scene_chain?.flatMap(scene => [scene.action, scene.change, scene.next, scene.goal, scene.obstacle]) ?? [];
  const plot = outlineExcerpt(
    chapter.action, chapter.turn, chapter.payoff, chapter.ending_hook, ...scenes, chapter.goal, chapter.gain_or_loss,
    contract?.need, contract?.pressure, contract?.concrete_reward, contract?.hidden_advantage,
    beats?.opening_carry, beats?.mid_feedback, beats?.turn, beats?.ending_hook, ...(chapter.must_include ?? []),
  );
  return plot || outlineExcerpt(chapter.obstacle, chapter.opponent_response, chapter.emotional_change);
}

export function rollingChapterExcerpt(chapter: RollingOutlinePayload & { summary?: string }) {
  const authored = existingPlotSummary(chapter.chapter_goal);
  if (authored) return authored;
  const scenes = chapter.scenes ?? [];
  const summary = chapter.summary?.split(" · ").filter(part => part !== chapter.title).join("。");
  const plot = outlineExcerpt(
    chapter.chapter_goal, scenes[0]?.action, scenes.at(-1)?.result, chapter.hook,
    chapter.gain, chapter.cost, typeof chapter.state_delta === "string" ? chapter.state_delta : undefined,
    ...scenes.flatMap(scene => [scene.action, scene.result]), projectChapterExcerpt(chapter), summary,
  );
  return plot || outlineExcerpt(chapter.core_conflict);
}

export function ChapterReadingDetails({ chapter, excerpt }: { chapter: RollingOutlinePayload; excerpt: string }) {
  const cast = chapter.cast?.map(person => typeof person === "string" ? person : person.name).filter(Boolean);
  const scenes = chapter.scenes?.length ? chapter.scenes : chapter.scene_chain?.map(
    scene => ({ location: scene.location, action: scene.action, result: scene.change }),
  ) ?? [];
  const fields = [
    ["完整剧情", chapter.action && !excerpt.includes(chapter.action.trim()) ? chapter.action : undefined],
    ["本章目标", chapter.chapter_goal || chapter.goal || chapter.payoff_contract?.need],
    ["出场人物", cast?.join("、")],
    ["主要阻碍", chapter.core_conflict || chapter.obstacle || chapter.payoff_contract?.pressure],
    ["对手反应", chapter.opponent_response],
    ["关键转折", chapter.turn || chapter.chapter_sop?.turn],
    ["这章办成了什么", chapter.gain || chapter.payoff || chapter.payoff_contract?.concrete_reward],
    ["代价", chapter.cost],
    ["谁得到或失去了什么", chapter.gain_or_loss],
    ["情绪变化", chapter.emotional_change],
    ["状态变化", typeof chapter.state_delta === "string" ? chapter.state_delta : undefined],
    ["伏笔", chapter.foreshadowing?.join("、")],
    ["章末钩子", chapter.hook || chapter.ending_hook || chapter.chapter_sop?.ending_hook],
  ].filter(([, value]) => value);
  return <>
    {fields.length || chapter.must_include?.length ? <dl className="ws-chapter-reading-details">
      {fields.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
      {chapter.must_include?.length ? <div><dt>必写事项</dt><dd><ul>
        {chapter.must_include.map((item, index) => <li key={index}>{item}</li>)}
      </ul></dd></div> : null}
    </dl> : null}
    {scenes.length ? <ol className="ws-chapter-reading-scenes" aria-label="本章场景">
      {scenes.map((scene, index) => <li key={index}>
        {scene.location ? <strong>{scene.location}</strong> : null}
        {scene.action ? <span>{scene.action}</span> : null}
        {scene.result ? <span>{scene.result}</span> : null}
      </li>)}
    </ol> : null}
  </>;
}

export function ChapterOutlineCard({ number, title, excerpt, startOpen = false, children }: {
  number: number;
  title: string;
  excerpt: string;
  startOpen?: boolean;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(startOpen);
  return (
    <article aria-label={`第${number}章章纲`}>
      <details className="ws-writing-details ws-chapter-outline" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
        <summary>
          <span className="ws-chapter-outline__preview">
            <strong>第 {number} 章 · {title || "未命名"}</strong>
            <span>{excerpt || "待填写简要剧情"}</span>
          </span>
        </summary>
        {open ? <div className="ws-writing-details__content">{children}</div> : null}
      </details>
    </article>
  );
}

export function ChapterStructureFields({ chapter, onChange }: {
  chapter: Partial<Omit<ProjectChapterOutline, "cast">>;
  onChange?: (patch: Partial<ProjectChapterOutline>) => void;
}) {
  return <>
    {chapter.scene_chain?.map((scene, index) => <fieldset className="ws-outline-grid ws-outline-field--wide" key={index}>
      <legend>场景 {index + 1}</legend>
      {([["location", "地点"], ["pov", "视角"], ["goal", "目标"], ["obstacle", "阻碍"], ["action", "行动"], ["change", "变化"], ["next", "后续"]] as const).map(([field, label]) =>
        <label className="ws-outline-field" key={field}><span>{label}</span>
          <textarea readOnly={!onChange} className="ws-input" rows={2} value={scene[field] ?? ""} onChange={event => onChange?.({
            scene_chain: chapter.scene_chain?.map((item, i) => i === index ? { ...item, [field]: event.target.value } : item),
          })} />
        </label>)}
    </fieldset>)}
    {chapter.payoff_contract ? ([["need", "本章需求"], ["pressure", "压力"], ["hidden_advantage", "隐性优势"], ["concrete_reward", "具体收获"]] as const).map(([field, label]) =>
      <label className="ws-outline-field" key={field}><span>{label}</span>
        <textarea readOnly={!onChange} className="ws-input" rows={2} value={chapter.payoff_contract?.[field] ?? ""} onChange={event => onChange?.({
          payoff_contract: { ...chapter.payoff_contract, [field]: event.target.value },
        })} />
      </label>) : null}
    {chapter.chapter_sop ? ([["opening_carry", "开篇承接"], ["mid_feedback", "中段反馈"], ["turn", "转折安排"], ["ending_hook", "章末安排"]] as const).map(([field, label]) =>
      <label className="ws-outline-field" key={field}><span>{label}</span>
        <textarea readOnly={!onChange} className="ws-input" rows={2} value={chapter.chapter_sop?.[field] ?? ""} onChange={event => onChange?.({
          chapter_sop: { ...chapter.chapter_sop, [field]: event.target.value },
        })} />
      </label>) : null}
    {chapter.must_include?.length ? <label className="ws-outline-field ws-outline-field--wide"><span>必写事项（每行一项）</span>
      <textarea readOnly={!onChange} className="ws-input" rows={3} value={chapter.must_include.join("\n")} onChange={event => onChange?.({ must_include: event.target.value.split("\n") })}
        onBlur={event => onChange?.({ must_include: event.target.value.split("\n").map(item => item.trim()).filter(Boolean) })} />
    </label> : null}
  </>;
}

export function ChapterRecordEditor({ chapter, written, projectId, editInBuild, readFirst, startOpen, saving, onChange, onDelete, onSave }: {
  chapter: ProjectChapterOutline;
  written?: ChapterIndexEntry;
  projectId: string;
  editInBuild: boolean;
  readFirst: boolean;
  startOpen: boolean;
  saving: boolean;
  onChange: (patch: Partial<ProjectChapterOutline>) => void;
  onDelete: () => void;
  onSave: () => Promise<boolean>;
}) {
  const [editing, setEditing] = useState(false);
  const excerpt = projectChapterExcerpt(chapter);
  return (
    <ChapterOutlineCard number={chapter.chapter_number} title={chapter.title} excerpt={excerpt} startOpen={startOpen}>
      {written ? <div className="ws-card__hint">
        <Link href={`/projects/${encodeURIComponent(projectId)}/write?chapter=${chapter.chapter_number}`}>对照已有正文《{written.chapter_title}》</Link>
        {written.summary ? <p>{written.summary}</p> : null}
      </div> : null}
      {editInBuild ? <Link href={`/projects/${encodeURIComponent(projectId)}/build`}>在开书准备中编辑章纲</Link> : null}
      {readFirst && !editing && !startOpen ? <>
        <ChapterReadingDetails chapter={chapter} excerpt={excerpt} />
        {!editInBuild ? <button type="button" className="ws-outline-text-action" onClick={() => setEditing(true)}>编辑章纲</button> : null}
      </> : <fieldset className="ws-chapter-outline__fields" disabled={editInBuild}>
      <label className="ws-outline-field">
        <span>章名</span>
        <input className="ws-input" value={chapter.title} onChange={event => onChange({ title: event.target.value })} />
      </label>
      <label className="ws-outline-field">
        <span>简要剧情</span>
        <textarea className="ws-input" rows={3} placeholder="用两三句写谁做了什么，事情最后怎样了。" value={chapter.action} onChange={event => onChange({ action: event.target.value })} />
      </label>
      <details className="ws-writing-details">
        <summary>章节号、人物与情节细节</summary>
        <div className="ws-outline-grid">
          <label className="ws-outline-field">
            <span>章节号</span>
            <input className="ws-input" type="number" min={1} defaultValue={chapter.chapter_number} onBlur={event => {
              const number = event.currentTarget.valueAsNumber;
              event.currentTarget.value = String(chapter.chapter_number);
              if (Number.isInteger(number) && number > 0 && number !== chapter.chapter_number) onChange({ chapter_number: number });
            }} />
          </label>
          <label className="ws-outline-field">
            <span>出场人物</span>
            <textarea className="ws-input" rows={3} value={chapter.cast.join("\n")} onChange={event => onChange({ cast: event.target.value.split("\n") })}
              onBlur={event => onChange({ cast: event.target.value.split("\n").map(name => name.trim()).filter(Boolean) })} />
          </label>
          {([
            ["goal", "本章目标"], ["obstacle", "主要阻碍"], ["turn", "关键转折"], ["payoff", "这章办成了什么"],
            ["ending_hook", "章末钩子"], ["opponent_response", "对手反应"], ["emotional_change", "情绪变化"], ["gain_or_loss", "谁得到或失去了什么"],
          ] as const).map(([field, label]) => (
            <label className="ws-outline-field" key={field}>
              <span>{label}</span>
              <textarea className="ws-input" rows={3} value={chapter[field]} onChange={event => onChange({ [field]: event.target.value })} />
            </label>
          ))}
          <ChapterStructureFields chapter={chapter} onChange={onChange} />
        </div>
        {!editInBuild ? <button className="ws-btn ws-btn--sm" type="button" onClick={onDelete}>删除这条章纲</button> : null}
      </details>
      {!editInBuild ? <div className="ws-toolbar"><button className="ws-btn ws-btn--primary" type="button" disabled={saving} onClick={async () => {
        if (await onSave()) setEditing(false);
      }}>{saving ? "保存中…" : "保存章纲"}</button></div> : null}
      </fieldset>}
    </ChapterOutlineCard>
  );
}
