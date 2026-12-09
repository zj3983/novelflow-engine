"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { PageHeader } from "../../../../components/ws/PageHeader";
import { useProjectWorkspace } from "../../../../components/ws/ProjectWorkspaceProvider";
import { packModuleKeys, SkillPackCard } from "../../../../components/ws/SkillPackCard";
import { listSkillPacks, updateProject, type ProjectSkill, type SkillPackSummary, type UpdateProjectRequest } from "../../../../lib/api";
import { userFacingErrorMessage } from "../../../../lib/user-facing-error";

const stages = { writer: "正文写作", outline: "大纲规划", chapter_plan: "章节细纲", reviewer: "文风审稿" };
const emptySkill: ProjectSkill = { id: "", title: "", instructions: "", purpose: "writer", enabled: true };

export default function ProjectSkillsPage() {
  const { project, error, encodedProjectId, projectId, refresh } = useProjectWorkspace();
  const [packs, setPacks] = useState<SkillPackSummary[]>([]);
  const [listError, setListError] = useState("");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState("");
  const [draft, setDraft] = useState<ProjectSkill | null>(null);

  useEffect(() => {
    listSkillPacks().then(setPacks).catch((err) => setListError(userFacingErrorMessage(err)));
  }, []);
  const enabledPacks = new Set(project?.enabled_skill_ids ?? []);
  const legacy = project?.skill_module_selection_mode === "legacy_all"
    || (project?.skill_module_selection_mode == null && project?.enabled_skill_module_ids == null);
  const selected = new Set(legacy
    ? packs.filter((pack) => enabledPacks.has(pack.skill_id)).flatMap(packModuleKeys)
    : (project?.enabled_skill_module_ids ?? []).filter((key) => enabledPacks.has(key.split("::")[0])));
  const local = project?.project_skills ?? [];

  async function save(patch: UpdateProjectRequest) {
    setSaving(true);
    setMessage("");
    try {
      await updateProject(projectId, patch, { fallbackToMock: false });
      await refresh();
      setMessage("已保存到本书。");
      return true;
    } catch (err) {
      setMessage(userFacingErrorMessage(err));
      return false;
    } finally {
      setSaving(false);
    }
  }

  function toggleShared(key: string) {
    const next = new Set(selected);
    if (next.has(key)) next.delete(key);
    else next.add(key);
    const packId = key.split("::")[0];
    const nextPacks = new Set(enabledPacks);
    if ([...next].some((id) => id.startsWith(packId + "::"))) nextPacks.add(packId);
    else nextPacks.delete(packId);
    void save({ enabled_skill_ids: [...nextPacks], enabled_skill_module_ids: [...next] });
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!draft || !draft.title.trim() || !draft.instructions.trim()) return;
    const id = draft.id || (crypto.randomUUID?.() ?? `local-${Date.now().toString(36)}`);
    const skill = { ...draft, id, title: draft.title.trim(), instructions: draft.instructions.trim() };
    const next = draft.id ? local.map((item) => item.id === draft.id ? skill : item) : [...local, skill];
    if (await save({ project_skills: next })) setDraft(null);
  }

  return (
    <div className="ws-page">
      <PageHeader title="创作技能" subtitle="选择这本书使用的共享模块，或写下本书专属技法。"
        crumbs={[{ label: "我的作品", href: "/projects" }, { label: project?.title || "作品", href: `/projects/${encodedProjectId}` }]}
        actions={<Link className="ws-btn" href="/skills">全局技能库</Link>} />
      {(error || listError) && <p className="ws-card__hint" role="alert">{error ? userFacingErrorMessage(error) : listError}</p>}
      {message && <p className="ws-card__hint" role="status">{message}</p>}
      <section className="ws-card">
        <div className="ws-section-head">
          <h2 className="ws-card__title">本书专属技能</h2>
          <button className="ws-btn" type="button" disabled={!project || saving || !!draft}
            onClick={() => setDraft({ ...emptySkill })}>添加本书技能</button>
        </div>
        {local.map((skill) => (
          <div className="ws-skill-module" key={skill.id}>
            <div className="ws-skill-module__head">
              <div><p className="ws-skill-module__title">{skill.title}</p><p className="ws-card__hint">{stages[skill.purpose]}</p></div>
              <label className="ws-toggle"><input type="checkbox" checked={skill.enabled} disabled={saving || !!draft}
                aria-label={`本书启用 · ${skill.title}`} onChange={() => void save({ project_skills: local.map((item) =>
                  item.id === skill.id ? { ...item, enabled: !item.enabled } : item) })} />启用</label>
              <button className="ws-btn ws-btn--sm" disabled={saving || !!draft} onClick={() => setDraft({ ...skill })}>编辑</button>
              <button className="ws-btn ws-btn--danger ws-btn--sm" disabled={saving || !!draft} onClick={() => {
                if (window.confirm(`从本书删除“${skill.title}”？`)) void save({ project_skills: local.filter((item) => item.id !== skill.id) });
              }}>删除</button>
            </div>
            <p className="ws-skill-module__intro">{skill.instructions}</p>
          </div>
        ))}
        {draft && (
          <form onSubmit={submit} className="ws-skill-module">
            <fieldset disabled={saving} className="ws-skill-editor">
              <label>技能名称<input className="ws-input" autoFocus required maxLength={80} value={draft.title}
                onChange={(e) => setDraft({ ...draft, title: e.target.value })} /></label>
              <label>使用阶段<select className="ws-input" value={draft.purpose}
                onChange={(e) => setDraft({ ...draft, purpose: e.target.value as ProjectSkill["purpose"] })}>
                {Object.entries(stages).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
              </select></label>
              <label>技能指令<textarea className="ws-input" rows={4} required maxLength={800} value={draft.instructions}
                onChange={(e) => setDraft({ ...draft, instructions: e.target.value })} /></label>
              <div className="ws-form-row"><button className="ws-btn ws-btn--primary" type="submit">保存本书技能</button>
                <button className="ws-btn" type="button" onClick={() => setDraft(null)}>取消</button></div>
            </fieldset>
          </form>
        )}
      </section>
      <section className="ws-prompt-section">
        <div className="ws-section-head">
          <h2 className="ws-card__title">本书使用的共享技能</h2>
          <span className="ws-toolbar__meta">{selected.size} 个模块启用</span>
        </div>
        {packs.map((pack) => <SkillPackCard key={pack.skill_id} pack={pack} selected={selected}
          busy={saving || !project} onToggle={toggleShared} />)}
      </section>
    </div>
  );
}
