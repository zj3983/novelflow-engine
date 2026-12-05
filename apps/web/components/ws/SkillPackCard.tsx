import type { SkillPackSummary } from "../../lib/api";

export function packModuleKeys(pack: SkillPackSummary) {
  return ["root", ...pack.modules.map((module) => module.module_id)].map((id) => `${pack.skill_id}::${id}`);
}

const purposes: Record<string, string> = {
  writer: "正文写作", reviewer: "审稿检查", outline: "大纲规划", chapter_plan: "章节细纲",
  dialogue: "对话质量", style: "语言风格", genre: "题材规则", continuity: "连续性",
  workflow: "流程规划", text: "长文本处理", general: "通用",
};

type Props = {
  pack: SkillPackSummary;
  selected: Set<string>;
  busy: boolean;
  onToggle: (key: string) => void;
  onUninstall?: (moduleId?: string) => void;
};

export function SkillPackCard({ pack, selected, busy, onToggle, onUninstall }: Props) {
  const root: SkillPackSummary["modules"][number] = {
    module_id: "root", title: "根 Skill（SKILL.md）", description: "技能包的共用说明。",
  };
  return (
    <article className="ws-card ws-skill-pack">
      <div className="ws-section-head">
        <div>
          <p className="ws-card__title">{pack.name}</p>
          <p className="ws-card__hint">{pack.skill_id} · v{pack.version}</p>
        </div>
        {onUninstall && <button type="button" className="ws-btn ws-btn--danger ws-btn--sm"
          disabled={busy} onClick={() => onUninstall()}>卸载技能包</button>}
      </div>
      {pack.description && <p className="ws-skill-pack__desc">{pack.description}</p>}
      <div className="ws-skill-module-list">
        {[root, ...pack.modules].map((module) => {
          const id = module.module_id;
          const key = `${pack.skill_id}::${id}`;
          const slang = pack.skill_id === "chinese-webnovel-skills" && id === "slang";
          const title = slang ? "联网融梗" : module.title || id;
          return (
            <div className="ws-skill-module" key={key}>
              <div className="ws-skill-module__head">
                <div>
                  <p className="ws-skill-module__title">{title}</p>
                  {id !== "root" && <p className="ws-card__hint">{id}</p>}
                </div>
                <label className="ws-toggle">
                  <input type="checkbox" checked={selected.has(key)} disabled={busy}
                    aria-label={`${onUninstall ? "新书默认启用" : "本书启用"} · ${title}`}
                    onChange={() => onToggle(key)} />
                  <span>{onUninstall ? "新书默认" : selected.has(key) ? "已启用" : "未启用"}</span>
                </label>
                {onUninstall && id !== "root" && <button type="button" className="ws-btn ws-btn--danger ws-btn--sm"
                  disabled={busy} onClick={() => onUninstall(id)}>卸载子模块</button>}
              </div>
              {module.purposes?.length ? <p className="ws-skill-module__usage">
                {module.purposes.map((purpose) => purposes[purpose] ?? purpose).join(" / ")}</p> : null}
              <p className="ws-skill-module__intro">{slang
                ? "写章时从梗吧词典月榜和 RSS 查找备选词。人物在这一幕用得上才融梗，全章可以不用。"
                : module.description || module.summary}</p>
              {!slang && module.description && module.summary && module.description !== module.summary
                && <p className="ws-skill-module__summary">{module.summary}</p>}
            </div>
          );
        })}
      </div>
    </article>
  );
}
