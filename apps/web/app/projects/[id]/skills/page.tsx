"use client";

import { useEffect, useMemo, useState } from "react";

import { PageHeader } from "../../../../components/ws/PageHeader";
import { useProjectWorkspace } from "../../../../components/ws/ProjectWorkspaceProvider";
import {
  importSkillPackFromPath,
  listSkillPacks,
  uninstallSkillModule,
  uninstallSkillPack,
  updateProject,
  uploadSkillPackZip,
  type SkillPackModuleSummary,
  type SkillPackSummary,
} from "../../../../lib/api";
import { describeSkillModule, skillCategories, skillPackName, skillUsage } from "../../../../lib/skill-catalog";
import { userFacingErrorMessage } from "../../../../lib/user-facing-error";

const ROOT_MODULE_ID = "root";

function moduleKey(skillId: string, moduleId: string): string {
  return `${skillId}::${moduleId}`;
}

function moduleIdsForPack(pack: SkillPackSummary): string[] {
  return [ROOT_MODULE_ID, ...pack.modules.map((module) => module.module_id)];
}

function SkillToggle({ name, checked, disabled, onChange }: {
  name: string;
  checked: boolean;
  disabled: boolean;
  onChange: () => void;
}) {
  return (
    <label className="ws-skill-toggle">
      <input type="checkbox" aria-label={`启用${name}`} checked={checked} disabled={disabled} onChange={onChange} />
      <span>{checked ? "已启用" : "未启用"}</span>
    </label>
  );
}

export default function ProjectSkillsPage() {
  const { project, error, encodedProjectId, projectId, refresh } = useProjectWorkspace();
  const [packs, setPacks] = useState<SkillPackSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [categoryId, setCategoryId] = useState<string>(skillCategories[0].id);
  const [message, setMessage] = useState("");
  const [sourcePath, setSourcePath] = useState("");
  const [saving, setSaving] = useState(false);
  const [uninstallingSkillId, setUninstallingSkillId] = useState<string | null>(null);
  const [uninstallingModuleKey, setUninstallingModuleKey] = useState<string | null>(null);
  const enabled = useMemo(() => new Set(project?.enabled_skill_ids ?? []), [project?.enabled_skill_ids]);
  const legacyModuleMode = project?.skill_module_selection_mode === "legacy_all"
    || (project?.skill_module_selection_mode == null && project?.enabled_skill_module_ids == null);
  const enabledModules = useMemo(
    () => new Set(project?.enabled_skill_module_ids ?? []),
    [project?.enabled_skill_module_ids],
  );

  useEffect(() => {
    void listSkillPacks()
      .then(setPacks)
      .catch((err) => setMessage(userFacingErrorMessage(err instanceof Error ? err.message : String(err))))
      .finally(() => setLoading(false));
  }, []);

  async function saveSelection(nextPackIds: string[], nextModuleIds: string[]) {
    if (!project) return;
    setSaving(true);
    setMessage("");
    try {
      await updateProject(projectId, {
        enabled_skill_ids: nextPackIds,
        enabled_skill_module_ids: nextModuleIds,
      });
      await refresh();
      setMessage("已保存当前作品的技能设置。");
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  async function toggleModule(pack: SkillPackSummary, moduleId: string) {
    if (!project) return;
    const nextModules = new Set<string>();
    if (legacyModuleMode) {
      for (const installedPack of packs) {
        if (!enabled.has(installedPack.skill_id)) continue;
        for (const installedModuleId of moduleIdsForPack(installedPack)) {
          nextModules.add(moduleKey(installedPack.skill_id, installedModuleId));
        }
      }
    } else {
      enabledModules.forEach((value) => nextModules.add(value));
    }
    const key = moduleKey(pack.skill_id, moduleId);
    if (nextModules.has(key)) {
      nextModules.delete(key);
    } else {
      nextModules.add(key);
    }
    const nextPacks = new Set(project.enabled_skill_ids ?? []);
    for (const installedPack of packs) {
      const hasSelectedModule = moduleIdsForPack(installedPack).some((installedModuleId) =>
        nextModules.has(moduleKey(installedPack.skill_id, installedModuleId)),
      );
      if (hasSelectedModule) {
        nextPacks.add(installedPack.skill_id);
      } else {
        nextPacks.delete(installedPack.skill_id);
      }
    }
    await saveSelection(Array.from(nextPacks), Array.from(nextModules));
  }

  function isModuleSelected(pack: SkillPackSummary, moduleId: string): boolean {
    if (!enabled.has(pack.skill_id)) return false;
    return legacyModuleMode || enabledModules.has(moduleKey(pack.skill_id, moduleId));
  }

  async function importPath() {
    const value = sourcePath.trim();
    if (!value) return;
    setLoading(true);
    setMessage("");
    try {
      const pack = await importSkillPackFromPath(value);
      setSourcePath("");
      setPacks(await listSkillPacks());
      setMessage(`已导入《${skillPackName(pack)}》。需要使用的技能可在当前作品中开启。`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  async function uploadZip(file: File | null) {
    if (!file) return;
    setLoading(true);
    setMessage("");
    try {
      const pack = await uploadSkillPackZip(file);
      setPacks(await listSkillPacks());
      setMessage(`已导入《${skillPackName(pack)}》。需要使用的技能可在当前作品中开启。`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }

  async function uninstallPack(pack: SkillPackSummary) {
    const confirmed = window.confirm(
      `确定卸载“${skillPackName(pack)}”吗？它会从技能库删除，并从所有作品的启用列表移除。`,
    );
    if (!confirmed) return;
    setUninstallingSkillId(pack.skill_id);
    setMessage("");
    try {
      const result = await uninstallSkillPack(pack.skill_id);
      const [installedPacks] = await Promise.all([listSkillPacks(), refresh()]);
      setPacks(installedPacks);
      setMessage(`已卸载《${skillPackName(pack)}》，已更新 ${result.affected_project_count} 个作品的启用记录。`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setUninstallingSkillId(null);
    }
  }

  async function uninstallModule(pack: SkillPackSummary, module: SkillPackModuleSummary) {
    const key = moduleKey(pack.skill_id, module.module_id);
    const { title } = describeSkillModule(module);
    const confirmed = window.confirm(
      `确定卸载“${title}”吗？该项会从技能库和所有作品的启用列表移除。`,
    );
    if (!confirmed) return;
    setUninstallingModuleKey(key);
    setMessage("");
    try {
      const result = await uninstallSkillModule(pack.skill_id, module.module_id);
      const [installedPacks] = await Promise.all([listSkillPacks(), refresh()]);
      setPacks(installedPacks);
      setMessage(`已卸载“${title}”，已更新 ${result.affected_project_count} 个作品的启用记录。`);
    } catch (err) {
      setMessage(err instanceof Error ? err.message : String(err));
    } finally {
      setUninstallingModuleKey(null);
    }
  }

  const catalog = packs.flatMap((pack) =>
    pack.modules.map((module) => ({ pack, module, ...describeSkillModule(module) })),
  );
  const categories = skillCategories.map((category) => ({
    ...category,
    skills: catalog.filter((skill) => skill.category === category.id),
  })).filter((category) => category.skills.length > 0);
  const currentCategory = categories.find((category) => category.id === categoryId) ?? categories[0];
  const enabledCount = packs.reduce(
    (count, pack) => count + moduleIdsForPack(pack).filter((moduleId) => isModuleSelected(pack, moduleId)).length,
    0,
  );
  const busy = loading || saving || uninstallingSkillId !== null || uninstallingModuleKey !== null;

  return (
    <div className="ws-page ws-page--skills">
      <PageHeader
        crumbs={[
          { label: "我的作品", href: "/projects" },
          { label: project?.title || "作品", href: `/projects/${encodedProjectId}` },
        ]}
        title="创作技能"
        subtitle="按创作任务选择技能。启用的模块会在适用的提示词中引用，设置仅作用于当前作品。"
      />

      {error ? (
        <div className="ws-card" style={{ borderColor: "var(--ws-danger)" }}>
          <p style={{ color: "var(--ws-danger)", margin: 0 }}>加载失败：{userFacingErrorMessage(error)}</p>
        </div>
      ) : null}

      <details className="ws-skill-library">
        <summary>
          <strong>管理技能库</strong>
          <span>{packs.length} 个技能包</span>
        </summary>
        <div className="ws-skill-library__content">
          <div className="ws-skill-library__import">
            <div>
              <label htmlFor="skill-import-path">包含 SKILL.md 的本地目录</label>
              <div className="ws-form-row">
                <input
                  id="skill-import-path"
                  className="ws-input"
                  value={sourcePath}
                  disabled={busy}
                  onChange={(event) => setSourcePath(event.target.value)}
                  placeholder="例如 D:\\skills\\openwrite"
                />
                <button className="ws-btn" type="button" disabled={busy || !sourcePath.trim()} onClick={() => void importPath()}>
                  导入路径
                </button>
              </div>
            </div>
            <label>
              上传 ZIP 包
              <input
                className="ws-input"
                type="file"
                accept=".zip,application/zip"
                disabled={busy}
                onChange={(event) => {
                  const file = event.currentTarget.files?.[0] ?? null;
                  event.currentTarget.value = "";
                  void uploadZip(file);
                }}
              />
            </label>
          </div>
          <p className="ws-skill-library__note">技能包入口用于引用包的总说明。这里的卸载会影响所有作品。</p>
          {packs.map((pack) => {
            const name = skillPackName(pack);
            return (
              <details className="ws-skill-library__pack" key={pack.skill_id}>
                <summary>
                  <strong>{name}</strong>
                  <span>v{pack.version} · {pack.modules.length} 个子技能</span>
                </summary>
                <div className="ws-skill-library__pack-content">
                  {pack.description ? <p>{pack.description}</p> : null}
                  <div className="ws-skill-library__row">
                    <strong>技能包入口</strong>
                    <div className="ws-skill-library__actions">
                      <SkillToggle name={`${name}包入口`} checked={isModuleSelected(pack, ROOT_MODULE_ID)} disabled={!project || busy} onChange={() => void toggleModule(pack, ROOT_MODULE_ID)} />
                      <button className="ws-btn ws-btn--danger ws-btn--sm" type="button" disabled={busy} onClick={() => void uninstallPack(pack)}>
                        {uninstallingSkillId === pack.skill_id ? "卸载中" : "卸载整包"}
                      </button>
                    </div>
                  </div>
                  {pack.modules.map((module) => {
                    const skill = describeSkillModule(module);
                    return (
                      <div className="ws-skill-library__row" key={module.module_id}>
                        <details className="ws-skill-library__module">
                          <summary>{skill.title}</summary>
                          <p className="ws-toolbar__meta">{module.module_id}</p>
                          <p>{module.description || skill.description}</p>
                          {module.summary && module.summary !== module.description ? <p>{module.summary}</p> : null}
                        </details>
                        <button
                          className="ws-btn ws-btn--danger ws-btn--sm"
                          type="button"
                          disabled={busy}
                          aria-label={`卸载${skill.title}`}
                          onClick={() => void uninstallModule(pack, module)}
                        >
                          {uninstallingModuleKey === moduleKey(pack.skill_id, module.module_id) ? "卸载中" : "卸载"}
                        </button>
                      </div>
                    );
                  })}
                </div>
              </details>
            );
          })}
        </div>
      </details>

      {message ? <p className="ws-skills-status" role="status">{message}</p> : null}

      {currentCategory ? (
        <div className="ws-skill-catalog">
          <nav className="ws-skill-categories" aria-label="技能分类">
            <div className="ws-skill-categories__head">
              <strong>按用途</strong>
              <span>{enabledCount} 个模块启用</span>
            </div>
            {categories.map((category) => (
              <button key={category.id} type="button" aria-pressed={currentCategory.id === category.id} onClick={() => setCategoryId(category.id)}>
                <span>{category.title}</span>
                <span>{category.skills.length}</span>
              </button>
            ))}
          </nav>
          <section className="ws-skill-results" aria-labelledby="skill-category-heading">
            <header className="ws-skill-results__head">
              <h2 id="skill-category-heading">{currentCategory.title}</h2>
              <p>{currentCategory.description}</p>
            </header>
            <div className="ws-skill-results__list">
              {currentCategory.skills.map(({ pack, module, title, description }) => (
                <article className="ws-skill-module" key={moduleKey(pack.skill_id, module.module_id)}>
                  <div>
                    <h3>{title}</h3>
                    <p>{description}</p>
                    <small>{skillPackName(pack)} · {skillUsage(module)}</small>
                  </div>
                  <SkillToggle name={title} checked={isModuleSelected(pack, module.module_id)} disabled={!project || busy} onChange={() => void toggleModule(pack, module.module_id)} />
                </article>
              ))}
            </div>
          </section>
        </div>
      ) : (
        <div className="ws-empty">
          <p className="ws-empty__title">
            {loading ? "正在读取技能库" : packs.length ? "已安装的技能包提供包入口" : "技能库还没有安装内容"}
          </p>
          {!loading ? (
            <p className="ws-empty__hint">{packs.length ? "在管理技能库中开启包入口。" : "在管理技能库中导入一个技能包。"}</p>
          ) : null}
        </div>
      )}
    </div>
  );
}
