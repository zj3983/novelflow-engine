"use client";

import { useId, useState } from "react";
import { projectChapterExcerpt } from "./ChapterOutlineCard";
import type { ChapterRow } from "./OutlineVolumeContents";

export function VolumeTimeline({ chapters }: { chapters: ChapterRow[] }) {
  const [open, setOpen] = useState(false);
  const timelineId = useId();
  const entries = open ? timelineEntries(chapters) : [];

  return (
    <div className="ws-volume-timeline">
      <button type="button" className="ws-outline-text-action" aria-expanded={open} aria-controls={timelineId}
        onClick={() => setOpen(!open)}>
        本卷时间线
      </button>
      <div id={timelineId} hidden={!open}>
        {open && (entries.length ? (
          <ol className="ws-volume-timeline__entries" aria-label="本卷故事事件" role="list">
            {entries.map(({ chapter, time }) => {
              const event = projectChapterExcerpt(chapter);
              return (
                <li key={chapter.chapter_number}>
                  <span className="ws-volume-timeline__time">{time}</span>
                  <div>
                    <strong>第 {chapter.chapter_number} 章{chapter.title ? ` · ${chapter.title}` : ""}</strong>
                    {event ? <p>{event}</p> : null}
                  </div>
                </li>
              );
            })}
          </ol>
        ) : <p className="ws-manuscript-empty">本卷章纲尚未标注故事时间。</p>)}
      </div>
    </div>
  );
}

function timelineEntries(chapters: ChapterRow[]) {
  const entries = chapters.flatMap((row) => {
    const chapter = row.kind === "record" ? row.chapter : row.record;
    if (!chapter?.numeric_plan) return [];
    const { time_anchor, story_day } = chapter.numeric_plan;
    const day = typeof story_day === "number" ? story_day : undefined;
    const anchor = typeof time_anchor === "string" ? time_anchor.trim() : "";
    const time = anchor || (day === undefined ? "" : `第 ${day} 天`);
    return time ? [{ chapter, day, time }] : [];
  });
  if (entries.every(({ day }) => day !== undefined)) {
    entries.sort((left, right) => Number(left.day) - Number(right.day));
  }
  return entries;
}
