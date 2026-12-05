"use client";

import {
  ArrowLeft,
  BookOpen,
  BookOpenCheck,
  BookOpenText,
  ChevronDown,
  ClipboardList,
  FilePenLine,
  Globe,
  History,
  LayoutDashboard,
  LibraryBig,
  ListTree,
  Network,
  ScanText,
  Settings2,
  SlidersHorizontal,
  Sparkles,
  TextCursorInput,
  UsersRound,
  type LucideIcon,
} from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useId, useState, type ReactNode } from "react";

import { projectHref, safeDecodeURIComponent } from "../../lib/routing";

type NavItem = {
  href: string;
  label: string;
  icon: LucideIcon;
  exact?: boolean;
  relatedPaths?: string[];
};

type NavGroup = {
  label: string;
  items: NavItem[];
};

const PROJECT_LIBRARY: NavItem = { href: "/projects", label: "我的作品", icon: LibraryBig, exact: true };

const WORKBENCH_TOOLS: NavGroup = {
  label: "全局入口",
  items: [
    { href: "/novel-types", label: "小说类型", icon: BookOpen, exact: true },
    { href: "/skills", label: "全局技能库", icon: Sparkles, exact: true },
    { href: "/config", label: "全局配置", icon: SlidersHorizontal, exact: true },
  ],
};

function projectNavGroups(base: string): NavGroup[] {
  return [
    {
      label: "写作与规划",
      items: [
        { href: base, label: "作品总览", icon: LayoutDashboard, exact: true },
        {
          href: `${base}/write`,
          label: "章节写作",
          icon: FilePenLine,
          relatedPaths: [`${base}/chapters`, `${base}/review`],
        },
        { href: `${base}/outline`, label: "故事大纲", icon: ListTree },
        {
          href: `${base}/setup`,
          label: "开书准备",
          icon: BookOpenCheck,
          relatedPaths: [`${base}/build`],
        },
      ],
    },
    {
      label: "人物与世界",
      items: [
        { href: `${base}/characters`, label: "角色卡", icon: UsersRound },
        { href: `${base}/relationships`, label: "人物关系", icon: Network },
        { href: `${base}/world`, label: "世界观设定", icon: Globe },
        { href: `${base}/sim`, label: "剧情状态", icon: History },
      ],
    },
    {
      label: "创作工具",
      items: [
        { href: `${base}/skills`, label: "创作技能", icon: Sparkles },
        { href: `${base}/dissection`, label: "拆书分析", icon: ScanText },
        { href: `${base}/prompts`, label: "提示词", icon: TextCursorInput },
      ],
    },
    {
      label: "作品管理",
      items: [
        { href: `${base}/settings`, label: "项目设置", icon: Settings2 },
        { href: `${base}/log`, label: "生成日志", icon: ClipboardList },
      ],
    },
  ];
}

export function WorkspaceShell({ children }: { children: ReactNode }) {
  const pathname = usePathname() ?? "";
  const menuId = useId();
  const [menuOpen, setMenuOpen] = useState(false);
  const [, projectSegment, projectRoute] = pathname.match(/^\/projects\/([^/]+)(.*)$/) ?? [];
  const base = projectSegment && projectSegment !== "new"
    ? projectHref(safeDecodeURIComponent(projectSegment))
    : null;
  const currentPath = base ? `${base}${projectRoute}` : pathname;
  const groups = base
    ? [...projectNavGroups(base), WORKBENCH_TOOLS]
    : [{ ...WORKBENCH_TOOLS, items: [PROJECT_LIBRARY, ...WORKBENCH_TOOLS.items] }];
  const activeItem = groups.flatMap((group) => group.items).find((item) => (
    currentPath === item.href
    || (!item.exact && currentPath.startsWith(`${item.href}/`))
    || item.relatedPaths?.includes(currentPath)
  ));

  return (
    <div className="ws-shell">
      <nav className="ws-nav" aria-label="主导航">
        <div className="ws-nav__header">
          <div className="ws-nav__brand">
            <span className="ws-nav__brand-mark"><BookOpenText aria-hidden="true" size={18} /></span>
            小说工作台
          </div>
          <button
            type="button"
            className="ws-nav__toggle"
            aria-label={activeItem ? `${activeItem.label}，导航菜单` : undefined}
            aria-controls={menuId}
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((open) => !open)}
          >
            {activeItem?.label ?? "导航菜单"}
            <ChevronDown aria-hidden="true" size={16} />
          </button>
        </div>
        <div className="ws-nav__menu" id={menuId} data-open={menuOpen}>
          {base ? (
            <Link
              className="ws-nav__item ws-nav__back"
              href={PROJECT_LIBRARY.href}
              onClick={() => setMenuOpen(false)}
            >
              <ArrowLeft aria-hidden="true" size={16} />
              返回作品库
            </Link>
          ) : null}
          {groups.map((group, index) => (
            <div className="ws-nav__group" key={group.label}>
              <p className="ws-nav__group-title" id={`${menuId}-${index}`}>{group.label}</p>
              <ul className="ws-nav__group-items" aria-labelledby={`${menuId}-${index}`}>
                {group.items.map(({ icon: Icon, href, label }) => (
                  <li key={href}>
                    <Link
                      href={href}
                      className="ws-nav__item"
                      aria-current={activeItem?.href === href ? (currentPath === href ? "page" : "location") : undefined}
                      onClick={() => setMenuOpen(false)}
                    >
                      <Icon aria-hidden="true" size={16} />
                      {label}
                    </Link>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </nav>
      <main className="ws-main">{children}</main>
    </div>
  );
}
