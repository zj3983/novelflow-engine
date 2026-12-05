"use client";

import { useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import type { ProjectChapterOutline, ProjectOutlineArc, RollingOutlineChapter } from "../../lib/api";
import { outlineExcerpt } from "./ChapterOutlineCard";

export type ChapterRow =
  | { kind: "record"; chapter: ProjectChapterOutline; index: number }
  | { kind: "scene"; chapter: RollingOutlineChapter; record?: ProjectChapterOutline };

type Props = {
  arc: ProjectOutlineArc;
  index: number;
  chapters: ChapterRow[];
  nextChapter: number;
  initiallyOpen: boolean;
  renderChapter: (row: ChapterRow) => ReactNode;
  onEdit: () => void;
};

export function OutlineVolumeContents({ arc, index, chapters, nextChapter, initiallyOpen, renderChapter, onEdit }: Props) {
  const [open, setOpen] = useState(initiallyOpen);
  const [showAll, setShowAll] = useState(false);
  const currentIndex = chapters.findIndex(row => row.chapter.chapter_number >= nextChapter);
  const isCurrent = arc.start_chapter <= nextChapter && nextChapter <= arc.end_chapter;
  const previewCount = 5;
  const lastStart = Math.max(0, chapters.length - previewCount);
  const currentStart = currentIndex < 0 ? lastStart : Math.max(0, currentIndex - 1);
  const start = isCurrent ? Math.min(lastStart, currentStart) : 0;
  const visible = showAll ? chapters : chapters.slice(start, start + previewCount);
  const synopsis = outlineExcerpt(arc.goal, arc.midpoint_turn, arc.payoff, arc.end_state, arc.obstacle);

  return (
    <section className="ws-manuscript-volume">
      <h3>
        <button type="button" className="ws-manuscript-volume__toggle"
          aria-expanded={open} aria-controls={`volume-contents-${arc.id}`} onClick={() => setOpen(!open)}>
          <span className="ws-manuscript-volume__number">第 {index + 1} 卷</span>
          <span className="ws-manuscript-volume__name">{arc.title || "未命名卷"}</span>
          <span className="ws-manuscript-volume__range">第 {arc.start_chapter}–{arc.end_chapter} 章</span>
          <ChevronDown size={16} aria-hidden="true" />
        </button>
      </h3>
      <div className="ws-manuscript-volume__synopsis">
        <p>{synopsis || "这卷还没有剧情概要。"}</p>
        {open ? <button type="button" className="ws-outline-text-action" onClick={onEdit}>查看卷纲</button> : null}
      </div>
      <div id={`volume-contents-${arc.id}`} hidden={!open}>
        {open ? <>
          {chapters.length ? (
            <div className="ws-manuscript-chapters">
              {visible.map(renderChapter)}
              {chapters.length > previewCount ? (
                <button className="ws-outline-text-action ws-manuscript-volume__more" type="button" aria-expanded={showAll}
                  onClick={() => setShowAll(!showAll)}>
                  {showAll ? "收起全卷章纲" : `查看全部 ${chapters.length} 章`}
                </button>
              ) : null}
            </div>
          ) : <p className="ws-manuscript-empty">这一卷还没有章纲。</p>}
        </> : null}
      </div>
    </section>
  );
}
