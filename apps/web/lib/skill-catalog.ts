import type { SkillPackModuleSummary, SkillPackSummary } from "./api";

export const skillCategories = [
  { id: "writing", title: "写作", description: "写新章、续写、扩写，或补出需要的桥段和对白。" },
  { id: "polish", title: "去 AI 味与润色", description: "修改已有文字，处理模板句、翻译腔、僵硬对白和生硬的情绪描写。" },
  { id: "review", title: "审稿与校对", description: "定位剧情矛盾、AI 味、错别字和其他问题，给出检查结果或修改建议。" },
  { id: "planning", title: "大纲与设定", description: "规划选题、情节、人物、世界规则和伏笔。" },
  { id: "support", title: "资料与投稿", description: "整理资料或准备投稿时，可在「管理技能库」展开对应技能查阅原说明。" },
  { id: "other", title: "其他技能", description: "通用技能和暂未标明具体用途的模块。" },
] as const;

type SkillCategory = (typeof skillCategories)[number]["id"];

type SkillPresentation = {
  category: SkillCategory;
  title: string;
  description: string;
};

const categoryByPurpose: Array<[string, SkillCategory]> = [
  ["polish", "polish"],
  ["humanization", "polish"],
  ["reviewer", "review"],
  ["chapter_plan", "planning"],
  ["outline", "planning"],
  ["dialogue", "polish"],
  ["writer", "writing"],
  ["style", "polish"],
  ["genre", "planning"],
  ["continuity", "review"],
  ["workflow", "support"],
  ["text", "support"],
];

export function describeSkillModule(module: SkillPackModuleSummary): SkillPresentation {
  const catalog = module.presentation;
  const section = skillCategories.find((item) => item.id === catalog?.category);
  if (catalog && section) return { ...catalog, category: section.id };
  const category = categoryByPurpose.find(([purpose]) => module.purposes?.includes(purpose))?.[1] ?? "other";
  return {
    category,
    title: module.title || module.module_id,
    description: module.description || module.summary || "技能包未提供用途说明。",
  };
}

export function skillUsage(module: SkillPackModuleSummary): string {
  const stages = [["writer", "正文写作"], ["reviewer", "上下文审稿"], ["outline", "大纲生成"], ["chapter_plan", "章纲生成"]];
  const purposes = module.purposes ?? [];
  const labels = stages.filter(([id]) => purposes.includes(id) || purposes.includes("general")).map(([, label]) => label);
  return labels.length ? labels.join("、") : "资料参考";
}

export function skillPackName(pack: SkillPackSummary): string {
  return pack.skill_id === "chinese-webnovel-skills" ? "中文网文技能" : pack.name;
}
