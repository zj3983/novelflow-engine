"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { PageHeader } from "../../../../components/ws/PageHeader";
import { useProjectWorkspace } from "../../../../components/ws/ProjectWorkspaceProvider";
import { userFacingErrorMessage } from "../../../../lib/user-facing-error";
import { startGenerationJob } from "../../../../lib/api";
import { fetchOpeningTrial, saveOpeningTrial, type OpeningScene } from "../../../../lib/project-candidate-api";

const fields = [["goal", "谁想做成什么事？"], ["obstacle", "眼前有什么阻碍？"], ["payoff", "这一章结束时，什么会改变？"]] as const;

export default function TrialPage() {
  const { projectId, encodedProjectId, refresh } = useProjectWorkspace();
  const router = useRouter();
  const [scene, setScene] = useState<OpeningScene>({ goal: "", obstacle: "", payoff: "" });
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let active = true;
    setReady(false);
    setError("");
    fetchOpeningTrial(projectId).then(result => {
      if (active) { setScene(result); setReady(true); }
    }).catch(() => { if (active) setError("首章设想读取失败。"); });
    return () => { active = false; };
  }, [projectId, reload]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready || busy) return;
    setBusy(true);
    setError("");
    try {
      await saveOpeningTrial(projectId, scene);
      await startGenerationJob(projectId);
      refresh();
      router.push(`/projects/${encodedProjectId}/write?chapter=1`);
    } catch (err) {
      setError(userFacingErrorMessage(err, "首章试写未能开始，请重试。"));
      setBusy(false);
    }
  }

  return <div className="ws-page ws-page--narrow">
    <PageHeader title="试写第一章" subtitle="写下第一场戏，读过候选稿后再决定是否采用。" crumbs={[{ label: "我的作品", href: "/projects" }, { label: "试写第一章" }]} />
    <form className="ws-card" onSubmit={submit}>
      {fields.map(([key, label]) => <label className="ws-project-create__field" key={key}>
        <span>{label}</span><textarea required maxLength={1000} rows={3} value={scene[key]}
          disabled={!ready || busy} onChange={event => setScene({ ...scene, [key]: event.target.value })} />
      </label>)}
      {error && <p role="alert">{error}</p>}
      {!ready && error && <button type="button" onClick={() => setReload(reload + 1)}>重新读取</button>}
      <div className="ws-action-row"><button className="ws-btn ws-btn--primary" disabled={!ready || busy || fields.some(([key]) => !scene[key].trim())}>
        {busy ? "正在开始试写…" : "生成首章候选"}
      </button><Link href={`/projects/${encodedProjectId}/write`}>查看已有候选</Link>
      <Link href={`/projects/${encodedProjectId}/build`}>完整开书规划</Link></div>
    </form>
  </div>;
}
