"use client";

import type { ConfirmedVolumeReview } from "../../lib/api";
import { FutureIntentEditor } from "./FutureIntentEditor";

export function VolumeReviewCard({ review, projectId, onSaved }: {
  review: ConfirmedVolumeReview; projectId: string; onSaved: () => void;
}) {
  return (
    <section className="ws-card" aria-label="卷末回顾">
      <h2>卷末回顾</h2>
      <h3>第 {review.last_chapter} 章收束</h3>
      <p>{review.closing || "已确认的末章尚无摘要。"}</p>
      <h3>本卷已兑现</h3>
      {review.resolved.length ? <ul>{review.resolved.map(item => <li key={item}>{item}</li>)}</ul> : <p>已确认的章节摘要尚未记录兑现项。</p>}
      <h3>仍待回收的线索</h3>
      {review.open_threads.length ? <ul>{review.open_threads.map((item, i) => <li key={i}>{item}</li>)}</ul> : <p>末章摘要和伏笔账本没有记录待回收项。</p>}
      <h3>{review.next_title ? `下卷计划 · ${review.next_title}` : "下卷计划"}</h3>
      <p>{review.next_goal || "设计下一卷后，这里会显示卷目标。"}</p>
      {review.next_payoff && <p>预期兑现：{review.next_payoff}</p>}
      <FutureIntentEditor projectId={projectId} onSaved={onSaved} />
    </section>
  );
}
