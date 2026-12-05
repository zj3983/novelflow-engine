"use client";

import Link from "next/link";
import type { RollingOutlinePayload, RollingOutlineStatus } from "../../lib/api";
import { ChapterOutlineCard, ChapterReadingDetails, rollingChapterExcerpt } from "./ChapterOutlineCard";

export function RollingOutlineCard({ chapterNumber, status, outline, error, outlineHref }: {
  chapterNumber: number;
  status: RollingOutlineStatus;
  outline: RollingOutlinePayload | null;
  error: string;
  outlineHref: string;
}) {
  if (!outline || status === "missing" || status === "failed") {
    return (
      <section className="ws-card" aria-label={`第${chapterNumber}章章纲待补充`}>
        <p>第 {chapterNumber} 章还缺章纲</p>
        {status === "failed" && error ? <p className="ws-error">{error}</p> : null}
        <Link className="ws-btn ws-btn--sm" href={outlineHref}>去补本章剧情</Link>
      </section>
    );
  }

  const excerpt = rollingChapterExcerpt(outline);
  return (
    <ChapterOutlineCard number={chapterNumber} title={outline.title || ""} excerpt={excerpt}>
      <ChapterReadingDetails chapter={outline} excerpt={excerpt} />
      <Link className="ws-btn ws-btn--sm" href={outlineHref}>打开章纲</Link>
    </ChapterOutlineCard>
  );
}
