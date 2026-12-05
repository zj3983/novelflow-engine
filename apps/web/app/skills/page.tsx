"use client";

import { useEffect, useState } from "react";
import { PageHeader } from "../../components/ws/PageHeader";
import { SkillPackCard } from "../../components/ws/SkillPackCard";
import { WorkspaceShell } from "../../components/ws/WorkspaceShell";
import type { SkillPackSummary } from "../../lib/api";
import {
  getDefaultSkillModules, importSkillPackFromPath, listSkillPacks, saveDefaultSkillModules,
  uninstallSkillModule, uninstallSkillPack, uploadSkillPackZip,
} from "../../lib/skill-pack-api";
import { userFacingErrorMessage } from "../../lib/user-facing-error";

export default function GlobalSkillsPage() {
  const [packs, setPacks] = useState<SkillPackSummary[]>([]);
  const [defaults, setDefaults] = useState<string[]>([]);
  const [source, setSource] = useState("");
  const [busy, setBusy] = useState(true);
  const [message, setMessage] = useState("");

  async function loadLibrary() {
    const [library, selection] = await Promise.all([listSkillPacks(), getDefaultSkillModules()]);
    setPacks(library);
    setDefaults(selection.enabled_skill_module_ids);
  }

  useEffect(() => {
    loadLibrary().catch((err) => setMessage(userFacingErrorMessage(err))).finally(() => setBusy(false));
  }, []);

  async function run(action: () => Promise<string>) {
    setBusy(true);
    setMessage("");
    try {
      setMessage(await action());
    } catch (err) {
      setMessage(userFacingErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  function toggleDefault(key: string) {
    void run(async () => {
      const next = defaults.includes(key) ? defaults.filter((id) => id !== key) : [...defaults, key];
      const saved = await saveDefaultSkillModules(next);
      setDefaults(saved.enabled_skill_module_ids);
      return "已保存新书默认技能。";
    });
  }

  function install(file?: File) {
    void run(async () => {
      const pack = file ? await uploadSkillPackZip(file) : await importSkillPackFromPath(source.trim());
      setSource("");
      await loadLibrary();
      return `已安装到全局技能库。${pack.name}`;
    });
  }

  function uninstall(pack: SkillPackSummary, moduleId?: string) {
    const name = moduleId ? `${pack.name} / ${moduleId}` : pack.name;
    if (!window.confirm(`从全局技能库卸载“${name}”？所有使用它的作品都会失去这项共享技能。`)) return;
    void run(async () => {
      const result = moduleId ? await uninstallSkillModule(pack.skill_id, moduleId) : await uninstallSkillPack(pack.skill_id);
      await loadLibrary();
      return `已卸载“${name}”，清理了 ${result.affected_project_count} 个作品的引用。`;
    });
  }

  const selected = new Set(defaults);
  return (
    <WorkspaceShell>
      <div className="ws-page">
        <PageHeader title="全局技能库" subtitle="在这里管理各本书共用的技能包。勾选的模块会在创建新书时复制到该书。"
          crumbs={[{ label: "我的作品", href: "/projects" }]} />
        <section className="ws-card">
          <h2 className="ws-card__title">安装或更新共享技能包</h2>
          <p className="ws-card__hint">选择含 SKILL.md 的目录或 ZIP。导入同一标识会更新所有使用该技能包的作品。</p>
          <div className="ws-form-row">
            <input className="ws-input" aria-label="技能包目录" placeholder="技能包目录" value={source}
              disabled={busy} onChange={(event) => setSource(event.target.value)} />
            <button type="button" className="ws-btn" disabled={busy || !source.trim()} onClick={() => install()}>导入路径</button>
          </div>
          <label className="ws-character-mini">上传 ZIP
            <input className="ws-input" type="file" accept=".zip,application/zip" disabled={busy}
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file) install(file);
                event.target.value = "";
              }} />
          </label>
        </section>
        {message && <p className="ws-card__hint" role="status">{message}</p>}
        <section className="ws-prompt-section">
          <div className="ws-section-head">
            <h2 className="ws-card__title">共享技能与新书默认值</h2>
            <span className="ws-toolbar__meta">{defaults.length} 个默认模块</span>
          </div>
          {packs.map((pack) => <SkillPackCard key={pack.skill_id} pack={pack} selected={selected} busy={busy}
            onToggle={toggleDefault} onUninstall={(moduleId) => uninstall(pack, moduleId)} />)}
          {!busy && !packs.length && <p className="ws-card__hint">技能库中暂无共享技能包。</p>}
        </section>
      </div>
    </WorkspaceShell>
  );
}
