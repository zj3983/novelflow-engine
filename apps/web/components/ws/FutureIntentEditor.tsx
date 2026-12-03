"use client";

import { useEffect, useState } from "react";
import { fetchFutureIntent, saveFutureIntent, type FutureIntent } from "../../lib/project-candidate-api";

export function FutureIntentEditor({ projectId, onSaved }: { projectId: string; onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const [intent, setIntent] = useState<FutureIntent | null>(null);
  const [draft, setDraft] = useState("");
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    if (!open) return;
    let active = true;
    setIntent(null);
    setMessage("");
    fetchFutureIntent(projectId).then(result => {
      if (active) { setIntent(result); setDraft(result.text); }
    }).catch(() => { if (active) setMessage("读取失败，可收起后重新打开。"); });
    return () => { active = false; };
  }, [open, projectId]);

  async function save() {
    if (!intent || saving) return;
    setSaving(true);
    try {
      const result = await saveFutureIntent(projectId, draft, intent.source);
      setIntent(result);
      setDraft(result.text);
      setMessage(result.text ? `已保存，从第 ${result.from_chapter} 章的下次生成起生效。` : "已清除后续写作要求。");
      onSaved();
    } catch { setMessage("保存失败。若章节或规划已变更，请收起后重新读取。"); }
    finally { setSaving(false); }
  }

  return <details className="ws-card" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>以后按此写</summary>
    {open && <>
      <label className="ws-project-create__field"><span>{intent ? `第 ${intent.from_chapter} 章起的写作要求` : "后续写作要求"}</span>
        <textarea value={draft} disabled={!intent || saving} maxLength={20000} onChange={event => setDraft(event.target.value)} /></label>
      <button type="button" className="ws-btn" disabled={!intent || saving || draft === intent.text} onClick={() => void save()}>保存后续要求</button>
      {message && <p role="status">{message}</p>}
    </>}
  </details>;
}
