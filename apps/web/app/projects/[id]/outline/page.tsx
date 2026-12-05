"use client";

import Link from "next/link";
import { Trash2 } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";

import { PageHeader } from "../../../../components/ws/PageHeader";
import { ChapterRecordEditor, outlineExcerpt, outlineSentences, rollingChapterExcerpt } from "../../../../components/ws/ChapterOutlineCard";
import { SceneOutlineEditor } from "../../../../components/ws/SceneOutlineEditor";
import { OutlineVolumeContents, type ChapterRow } from "../../../../components/ws/OutlineVolumeContents";
import { VolumeTimeline } from "../../../../components/ws/VolumeTimeline";
import { EndingAuditChecklist } from "../../../../components/ws/EndingAuditChecklist";
import { useProjectWorkspace } from "../../../../components/ws/ProjectWorkspaceProvider";
import {
  fetchProjectForeshadowing,
  fetchProjectOutline,
  fetchProjectRollingOutline,
  fetchVolumeWorkflow,
  designNextVolume,
  generateChapterWindow,
  generateVolumeDetail,
  fetchOutlineGenerationCheckpoints,
  fetchContinuationBootstrap,
  generateProjectOutline,
  startContinuationBootstrap,
  updateProjectForeshadowing,
  updateProjectOutline,
  type ContinuationBootstrapPhase,
  type ContinuationBootstrapPhaseId,
  type ContinuationBootstrapStatus,
  type ForeshadowingEntry,
  type ForeshadowingStatus,
  type OutlineGenerationMode,
  type OutlineGenerationCheckpointResponse,
  type OutlineGenerationPhaseId,
  type ProjectChapterOutline,
  type ProjectOutline,
  type ProjectOutlineArc,
  type RollingOutlineChapter,
  type VolumeWorkflowResponse,
} from "../../../../lib/api";
import { isGameWebnovel } from "../../../../lib/worldDisplay";
import { fetchEndingPlan, startEndingPlan, type EndingPlanningJob } from "../../../../lib/project-outline-api";

type OutlineTab = "overall" | "arcs" | "chapters";
type ForeshadowingFilter = "active" | "ended" | "all";

const TABS: Array<{ id: OutlineTab; label: string }> = [
  { id: "overall", label: "总纲" },
  { id: "arcs", label: "卷纲" },
  { id: "chapters", label: "章纲" },
];

type PositioningField = keyof ProjectOutline["overall"]["positioning"];
type CoreAdvantageField = keyof ProjectOutline["overall"]["core_advantage"];
type CentralMysteryTextField = Exclude<keyof ProjectOutline["overall"]["central_mystery"], "reveal_path">;
type ProtagonistDriveField = keyof ProjectOutline["overall"]["protagonist_drive"];

const POSITIONING_FIELDS: Array<{ field: PositioningField; label: string }> = [
  { field: "protagonist_profile", label: "主角起点" },
  { field: "inciting_incident", label: "故事契机" },
  { field: "failure_stakes", label: "失败后果" },
  { field: "excitement_point", label: "创作兴奋点" },
  { field: "target_audience", label: "目标读者" },
  { field: "reader_promise", label: "读者持续能得到什么" },
];

const FORESHADOWING_FILTERS: Array<{ id: ForeshadowingFilter; label: string }> = [
  { id: "active", label: "未回收" },
  { id: "ended", label: "已结束" },
  { id: "all", label: "全部" },
];

const FORESHADOWING_STATUS_LABELS: Record<ForeshadowingStatus, string> = {
  open: "待推进",
  reinforced: "已强化",
  resolved: "已回收",
  expired: "已失效",
};

import { userFacingErrorMessage } from "../../../../lib/user-facing-error";

const OUTLINE_PHASE_LABELS: Record<OutlineGenerationPhaseId, string> = {
  outline_foundation: "总纲与阶段大纲",
  character_roster: "开篇角色表",
  chapter_window: "章节细纲",
};

const BOOTSTRAP_PHASE_LABELS: Record<ContinuationBootstrapPhaseId, string> = {
  source_analysis: "来源分析",
  outline_foundation: "总纲与阶段大纲",
  character_roster: "核心人物卡",
  world_context: "世界观上下文",
  chapter_window: "下一批章节细纲",
  readiness_check: "正文就绪校验",
};

const BOOTSTRAP_PHASE_STATUS: Record<string, string> = {
  pending: "等待",
  running: "正在执行",
  completed: "已完成",
  failed: "失败",
  adopted: "已沿用",
};

const OUTLINE_PHASE_STATUS: Record<string, string> = {
  waiting: "等待",
  running: "正在生成",
  completed: "已保存",
  failed: "失败",
};

const GAME_PACING_STAGES = [
  { id: "newcomer_rise", label: "新手期锋芒" },
  { id: "server_dominance", label: "全服竞争与现实端倪" },
  { id: "dual_world_escalation", label: "双线交织与世界异变" },
  { id: "truth_and_final_war", label: "真相与终局" },
] as const;

function newArcId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `arc-${Date.now()}`;
}

function newArc(index: number): ProjectOutlineArc {
  const startChapter = index === 0 ? 1 : index * 50 + 1;
  return {
    id: newArcId(),
    title: "",
    start_chapter: startChapter,
    end_chapter: startChapter + 49,
    pacing_stage_id: "",
    goal: "",
    obstacle: "",
    payoff: "",
    emotional_curve: "",
    key_results: [],
    hook_plan: "",
    irreversible_change: "",
    end_state: "",
    stage_antagonist: "",
    long_term_antagonist_traces: [],
    game_line_payoff: "",
    reality_line_payoff: "",
    extension_gate: {
      continue_route: "",
      close_route: "",
    },
    active_long_term_lines: [],
    core_loop: "",
    escalations: [],
    midpoint_turn: "",
    climax: "",
    relationship_changes: [],
    foreshadowing_in: [],
    foreshadowing_out: [],
    next_arc_entry: "",
    is_final_arc: false,
    story_nodes: [],
  };
}

function newChapter(chapterNumber: number): ProjectChapterOutline {
  return {
    chapter_number: chapterNumber,
    title: "",
    goal: "",
    obstacle: "",
    action: "",
    turn: "",
    payoff: "",
    ending_hook: "",
    cast: [],
    opponent_response: "",
    emotional_change: "",
    gain_or_loss: "",
  };
}

function withOutlineDefaults(outline: ProjectOutline): ProjectOutline {
  return {
    ...outline,
    overall: {
      ...outline.overall,
      core_selling_point: outline.overall?.core_selling_point ?? "",
      long_term_lines: outline.overall?.long_term_lines ?? [],
      planned_arc_count: outline.overall?.planned_arc_count ?? outline.arcs?.length ?? 0,
      planned_length: outline.overall?.planned_length ?? outline.overall?.core_ending_chapter ?? 0,
      expansion_route: outline.overall?.expansion_route ?? "",
      closing_route: outline.overall?.closing_route ?? "",
      positioning: {
        protagonist_profile: outline.overall?.positioning?.protagonist_profile ?? "",
        inciting_incident: outline.overall?.positioning?.inciting_incident ?? "",
        failure_stakes: outline.overall?.positioning?.failure_stakes ?? "",
        excitement_point: outline.overall?.positioning?.excitement_point ?? "",
        target_audience: outline.overall?.positioning?.target_audience ?? "",
        reader_promise: outline.overall?.positioning?.reader_promise ?? "",
      },
      protagonist_drive: {
        immediate_need: outline.overall?.protagonist_drive?.immediate_need ?? "",
        trigger: outline.overall?.protagonist_drive?.trigger ?? "",
        short_term_goal: outline.overall?.protagonist_drive?.short_term_goal ?? "",
        failure_stakes: outline.overall?.protagonist_drive?.failure_stakes ?? "",
        long_term_transition: outline.overall?.protagonist_drive?.long_term_transition ?? "",
      },
      core_advantage: {
        name: outline.overall?.core_advantage?.name ?? "",
        type: outline.overall?.core_advantage?.type ?? "",
        ability: outline.overall?.core_advantage?.ability ?? "",
        growth_rule: outline.overall?.core_advantage?.growth_rule ?? "",
        limits: outline.overall?.core_advantage?.limits ?? "",
        early_payoff: outline.overall?.core_advantage?.early_payoff ?? "",
      },
      central_mystery: {
        surface_anomaly: outline.overall?.central_mystery?.surface_anomaly ?? "",
        hidden_truth: outline.overall?.central_mystery?.hidden_truth ?? "",
        reality_impact: outline.overall?.central_mystery?.reality_impact ?? "",
        reveal_path: outline.overall?.central_mystery?.reveal_path ?? [],
      },
    },
    arcs: (outline.arcs ?? []).map((arc) => ({
      ...arc,
      active_long_term_lines: arc.active_long_term_lines ?? [],
      core_loop: arc.core_loop ?? "",
      escalations: arc.escalations ?? [],
      midpoint_turn: arc.midpoint_turn ?? "",
      climax: arc.climax ?? arc.payoff ?? "",
      relationship_changes: arc.relationship_changes ?? [],
      foreshadowing_in: arc.foreshadowing_in ?? [],
      foreshadowing_out: arc.foreshadowing_out ?? [],
      next_arc_entry: arc.next_arc_entry ?? "",
      is_final_arc: arc.is_final_arc ?? false,
      story_nodes: arc.story_nodes ?? [],
    })),
    chapters: (outline.chapters ?? []).map((chapter) => ({
      ...chapter,
      opponent_response: chapter.opponent_response ?? "",
      emotional_change: chapter.emotional_change ?? "",
      gain_or_loss: chapter.gain_or_loss ?? "",
    })),
  };
}

function rangesOverlap(left: ProjectOutlineArc, right: ProjectOutlineArc): boolean {
  return left.start_chapter <= right.end_chapter && right.start_chapter <= left.end_chapter;
}

export default function OutlinePage() {
  const { project, story, chapterIndex, loading: projectLoading, error: projectError, encodedProjectId, projectId } = useProjectWorkspace();
  const searchParams = useSearchParams();
  const requestedTab = searchParams?.get("tab");
  const requestedOutlineTab: OutlineTab = requestedTab === "arcs" ? "arcs"
    : requestedTab === "chapters" || (!requestedTab && searchParams?.has("chapter")) ? "chapters" : "overall";
  const bootstrapRequested = searchParams?.get("bootstrap") === "1";
  const [activeTab, setActiveTab] = useState<OutlineTab>(requestedOutlineTab);
  const [draft, setDraft] = useState<ProjectOutline | null>(null);
  const savedDraft = useRef<ProjectOutline | null>(null);
  const [rollingChapters, setRollingChapters] = useState<RollingOutlineChapter[]>([]);
  const [newChapterNumber, setNewChapterNumber] = useState<number | null>(null);
  const [newArcIdToEdit, setNewArcIdToEdit] = useState("");
  const [editingStory, setEditingStory] = useState(false);
  const [storyExpanded, setStoryExpanded] = useState(false);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [generating, setGenerating] = useState<OutlineGenerationMode | null>(null);
  const [lastGenerationMode, setLastGenerationMode] = useState<OutlineGenerationMode>("initial");
  const [generationCheckpoints, setGenerationCheckpoints] = useState<OutlineGenerationCheckpointResponse | null>(null);
  // Plan rule: the continuation bootstrap status is always
  // read from disk; the workbench just polls and renders.
  // ``bootstrap=1`` in the URL opts the user into the progress
  // view; legacy projects (no checkpoint yet) only see the
  // backfill button.
  const [bootstrapStatus, setBootstrapStatus] = useState<ContinuationBootstrapStatus | null>(null);
  const [bootstrapBusy, setBootstrapBusy] = useState(false);
  const [guidance, setGuidance] = useState("");
  const [message, setMessage] = useState("");
  const [localError, setLocalError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [overallNumbers, setOverallNumbers] = useState({ core: "", ceiling: "" });
  const [foreshadowingItems, setForeshadowingItems] = useState<ForeshadowingEntry[]>([]);
  const [foreshadowingVersion, setForeshadowingVersion] = useState("");
  const [foreshadowingFilter, setForeshadowingFilter] = useState<ForeshadowingFilter>("active");
  const [foreshadowingLoading, setForeshadowingLoading] = useState(true);
  const [foreshadowingSaving, setForeshadowingSaving] = useState(false);
  const [foreshadowingError, setForeshadowingError] = useState("");
  const [foreshadowingMessage, setForeshadowingMessage] = useState("");
  const [volumeWorkflow, setVolumeWorkflow] = useState<VolumeWorkflowResponse | null>(null);
  const [volumeWorkflowBusy, setVolumeWorkflowBusy] = useState(false);
  const [volumeWorkflowError, setVolumeWorkflowError] = useState("");
  const [endingJob, setEndingJob] = useState<EndingPlanningJob | null>(null);
  const [endingStarting, setEndingStarting] = useState(false);
  const [auditRefreshKey, setAuditRefreshKey] = useState(0);
  const endingBusy = endingStarting || endingJob?.status === "queued" || endingJob?.status === "running";
  const currentChapterNumber = Number(story?.current_chapter ?? 0);
  const requestedChapterNumber = Number(searchParams?.get("chapter") || 0);
  const nextChapter = Number.isInteger(requestedChapterNumber) && requestedChapterNumber > 0
    ? requestedChapterNumber
    : currentChapterNumber + 1;
  const volumeWorkflowReason = searchParams?.get("reason");

  useEffect(() => {
    setActiveTab(requestedOutlineTab);
  }, [requestedOutlineTab, requestedTab]);

  useEffect(() => {
    if (!loading && requestedTab === "foreshadowing" && activeTab === "overall") {
      document.getElementById("outline-foreshadowing")?.scrollIntoView({ block: "start" });
    }
  }, [activeTab, requestedTab, loading]);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setLoadError("");
    Promise.all([
      fetchProjectOutline(projectId),
      fetchProjectRollingOutline(projectId).catch(() => ({
        schema_version: "rolling-outline/v1" as const,
        chapters: [],
      })),
    ])
      .then(([outline, rollingOutline]) => {
        if (!cancelled) {
          receiveOutline(outline);
          setRollingChapters(rollingOutline.chapters ?? []);
        }
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  useEffect(() => {
    let cancelled = false;
    setForeshadowingLoading(true);
    setForeshadowingError("");
    setForeshadowingMessage("");
    fetchProjectForeshadowing(projectId)
      .then((response) => {
        if (!cancelled) {
          setForeshadowingItems(response.items);
          setForeshadowingVersion(response.version ?? "");
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setForeshadowingItems([]);
          setForeshadowingError(`伏笔加载失败：${err instanceof Error ? err.message : String(err)}`);
        }
      })
      .finally(() => {
        if (!cancelled) setForeshadowingLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  useEffect(() => {
    let cancelled = false;
    fetchOutlineGenerationCheckpoints(projectId)
      .then((response) => {
        if (!cancelled) setGenerationCheckpoints(response);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [projectId]);

  useEffect(() => {
    if (projectLoading) return;
    let cancelled = false;
    fetchVolumeWorkflow(projectId, nextChapter)
      .then((response) => {
        if (!cancelled) {
          setVolumeWorkflow(response);
          setVolumeWorkflowError("");
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setVolumeWorkflow(null);
          setVolumeWorkflowError(err instanceof Error ? err.message : String(err));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [nextChapter, projectId, projectLoading]);

  useEffect(() => {
    if (!generating) return;
    let cancelled = false;
    const refreshCheckpoints = () => {
      fetchOutlineGenerationCheckpoints(projectId)
        .then((response) => {
          if (!cancelled) setGenerationCheckpoints(response);
        })
        .catch(() => undefined);
    };
    refreshCheckpoints();
    const timer = window.setInterval(refreshCheckpoints, 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [generating, projectId]);

  useEffect(() => {
    // Plan rule: "Poll only while queued/running." The bootstrap
    // status endpoint is disk-backed; we only poll while the
    // run is in progress to avoid hammering the API.
    if (!bootstrapStatus) return;
    if (bootstrapStatus.status === "ready" || bootstrapStatus.status === "failed") {
      return;
    }
    let cancelled = false;
    const refreshBootstrap = () => {
      fetchContinuationBootstrap(projectId)
        .then((response) => {
          if (!cancelled) setBootstrapStatus(response);
        })
        .catch(() => undefined);
    };
    refreshBootstrap();
    const timer = window.setInterval(refreshBootstrap, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [bootstrapStatus, projectId]);

  useEffect(() => {
    if (!bootstrapRequested && !project?.continuation) return;
    let cancelled = false;
    fetchContinuationBootstrap(projectId)
      .then((response) => {
        if (!cancelled) {
          setBootstrapStatus(response);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [bootstrapRequested, projectId, project?.continuation?.start_after_chapter]);

  async function startBootstrap() {
    setBootstrapBusy(true);
    setMessage("");
    setLocalError("");
    try {
      const response = await startContinuationBootstrap(projectId);
      setBootstrapStatus(response.checkpoint);
      setMessage(
        response.status === "ready"
          ? "导入资料已就绪，无需重跑。"
          : "已启动导入资料补全。",
      );
    } catch (caught) {
      setLocalError(
        caught instanceof Error ? caught.message : String(caught),
      );
    } finally {
      setBootstrapBusy(false);
    }
  }

  const isGameProject = isGameWebnovel(project);
  const mainStory = draft?.overall.story || draft?.overall.foreground_story || draft?.overall.book_objective || "";
  const storyBreak = mainStory.length > 150 ? Array.from(outlineSentences.segment(mainStory))[2]?.index : undefined;
  const continuationStart = project?.continuation?.start_after_chapter ?? null;
  const activeArc = draft?.arcs.find(
    (arc) => arc.start_chapter <= nextChapter && nextChapter <= arc.end_chapter,
  );
  const closingArc = draft?.arcs.find(
    (arc) => arc.is_final_arc && arc.end_chapter === draft.overall.core_ending_chapter,
  );
  const endingReached = Boolean(
    volumeWorkflow?.next_action === "review_ending" || (
      draft && closingArc && draft.overall.current_strategy === "close"
      && currentChapterNumber >= draft.overall.core_ending_chapter
    ),
  );
  const closeRouteMissing = !draft?.overall.closing_route.trim()
    && !(activeArc ?? (endingReached ? closingArc : undefined))?.extension_gate.close_route.trim();
  const detailRange = endingReached && closingArc
    ? [closingArc.start_chapter, closingArc.end_chapter]
    : volumeWorkflow?.volume_range ?? (activeArc ? [activeArc.start_chapter, activeArc.end_chapter] : null);
  const chaptersByNumber = useMemo(() => {
    const rows = new Map<number, ChapterRow>();
    draft?.chapters.forEach((chapter, index) => rows.set(chapter.chapter_number, { kind: "record", chapter, index }));
    rollingChapters.forEach(chapter => {
      if (!(chapter.has_plot_detail ?? Boolean(rollingChapterExcerpt(chapter)))) return;
      const previous = rows.get(chapter.chapter_number);
      rows.set(chapter.chapter_number, { kind: "scene", chapter, record: previous?.kind === "record" ? previous.chapter : undefined });
    });
    return rows;
  }, [draft?.chapters, rollingChapters]);
  const chapterRows = Array.from(chaptersByNumber.values()).sort((a, b) => a.chapter.chapter_number - b.chapter.chapter_number);
  const chaptersByVolume = new Map<string | undefined, ChapterRow[]>();
  const volumeRanges = [...(draft?.arcs ?? [])].sort((a, b) => b.start_chapter - a.start_chapter);
  for (const row of chapterRows) {
    const number = row.chapter.chapter_number;
    const volume = volumeRanges.find(arc => arc.start_chapter <= number && number <= arc.end_chapter);
    const group = chaptersByVolume.get(volume?.id);
    if (group) group.push(row);
    else chaptersByVolume.set(volume?.id, [row]);
  }
  const unassignedChapters = chaptersByVolume.get(undefined) ?? [];
  const windowEnd = Math.min(nextChapter + 3, detailRange?.[1] ?? nextChapter + 3);
  const firstVisible = endingReached && detailRange ? detailRange[0] : nextChapter;
  const lastVisible = endingReached && detailRange ? detailRange[1] : windowEnd;
  const recentChapters = chapterRows.filter(({ chapter }) => chapter.chapter_number >= firstVisible && chapter.chapter_number <= lastVisible);
  const previousChapters = chapterRows.filter(({ chapter }) => chapter.chapter_number < firstVisible);
  const laterChapters = chapterRows.filter(({ chapter }) => chapter.chapter_number > lastVisible);
  const writtenByNumber = useMemo(() => new Map(chapterIndex.map(chapter => [chapter.chapter_number, chapter])), [chapterIndex]);
  let nextUnplanned = nextChapter;
  while (chaptersByNumber.has(nextUnplanned)) nextUnplanned++;

  const workflowVolume = volumeWorkflow?.volume_id
    ? draft?.arcs.find((arc) => arc.id === volumeWorkflow.volume_id) ?? null
    : null;
  const isFirstVolume = currentChapterNumber === 0 && !volumeWorkflow?.volume_id;
  const editInBuild = Boolean(volumeWorkflow?.opening);
  const canWriteNext = volumeWorkflow?.next_action === "generate_prose" && (volumeWorkflow.opening?.can_generate ?? true);
  const needsChapterWindow = volumeWorkflow?.volume_id && (volumeWorkflow.window_missing_chapters
    ? volumeWorkflow.window_missing_chapters.length > 0 : nextUnplanned <= windowEnd);

  const warnings = useMemo(() => {
    if (!draft) return [];
    const items: string[] = [];
    if (!draft.overall.story.trim()) {
      items.push("请先填写总纲中的核心故事。");
    }
    const hasOverlap = draft.arcs.some((arc, index) => draft.arcs.slice(index + 1).some((other) => rangesOverlap(arc, other)));
    if (hasOverlap) {
      items.push("阶段章节范围有重叠；生成时会采用起始章节最接近当前章的阶段。");
    }
    if (draft.overall.extension_ceiling_chapter < draft.overall.core_ending_chapter) {
      items.push("最大扩展章数不能小于核心完结章数。");
    }
    return items;
  }, [draft, story?.current_chapter]);

  function updateArc(index: number, patch: Partial<ProjectOutlineArc>) {
    setDraft((current) =>
      current
        ? { ...current, arcs: current.arcs.map((arc, arcIndex) => (arcIndex === index ? { ...arc, ...patch } : arc)) }
        : current,
    );
  }

  function updateOverallNumber(field: "core_ending_chapter" | "extension_ceiling_chapter", value: string) {
    setLocalError("");
    setOverallNumbers((current) => ({
      ...current,
      [field === "core_ending_chapter" ? "core" : "ceiling"]: value,
    }));
    const parsed = Number(value);
    if (value.trim() && Number.isInteger(parsed)) {
      setDraft((current) =>
        current ? { ...current, overall: { ...current.overall, [field]: parsed } } : current,
      );
    }
  }

  function updateChapter(index: number, patch: Partial<ProjectChapterOutline>) {
    if (patch.chapter_number !== undefined && chaptersByNumber.has(patch.chapter_number)
      && patch.chapter_number !== draft?.chapters[index]?.chapter_number) {
      setLocalError(`第 ${patch.chapter_number} 章已有章纲，请选择其他章节号。`);
      return;
    }
    setDraft((current) =>
      current
        ? {
            ...current,
            chapters: current.chapters.map((chapter, chapterIndex) =>
              chapterIndex === index ? { ...chapter, ...patch } : chapter,
            ),
          }
        : current,
    );
  }

  function addArc() {
    if (!draft) return;
    const arc = newArc(draft.arcs.length);
    setDraft({ ...draft, arcs: [...draft.arcs, arc] });
    setNewArcIdToEdit(arc.id);
  }

  function addChapter() {
    if (!draft) return;
    const chapter = newChapter(nextUnplanned);
    chapter.title = rollingChapters.find(row => row.chapter_number === nextUnplanned)?.title ?? "";
    setDraft({ ...draft, chapters: [...draft.chapters, chapter] });
    setNewChapterNumber(nextUnplanned);
  }

  const visibleForeshadowingItems = foreshadowingItems
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => {
      if (foreshadowingFilter === "active") return item.status === "open" || item.status === "reinforced";
      if (foreshadowingFilter === "ended") return item.status === "resolved" || item.status === "expired";
      return true;
    });

  function updateForeshadowing(index: number, patch: Partial<ForeshadowingEntry>) {
    setForeshadowingItems((current) =>
      current.map((item, itemIndex) => (itemIndex === index ? { ...item, ...patch } : item)),
    );
    setForeshadowingMessage("");
  }

  function updateForeshadowingStatus(index: number, status: ForeshadowingStatus) {
    const item = foreshadowingItems[index];
    if (!item) return;
    const resolvedChapter = status === "resolved"
      ? item.resolved_chapter ?? Math.max(item.last_touched_chapter, story?.current_chapter ?? 0, item.first_chapter)
      : status === "expired"
        ? item.resolved_chapter
        : null;
    updateForeshadowing(index, { status, resolved_chapter: resolvedChapter });
  }

  function selectOutlineTab(tab: OutlineTab, focus = false) {
    setActiveTab(tab);
    const url = new URL(window.location.href);
    url.searchParams.set("tab", tab);
    window.history.replaceState(null, "", url);
    if (focus) {
      requestAnimationFrame(() => document.getElementById(`outline-tab-${tab}`)?.focus());
    }
  }

  function handleTabKeyDown(event: React.KeyboardEvent<HTMLButtonElement>, tab: OutlineTab) {
    const currentIndex = TABS.findIndex((item) => item.id === tab);
    let targetIndex = currentIndex;
    if (event.key === "ArrowRight") targetIndex = (currentIndex + 1) % TABS.length;
    else if (event.key === "ArrowLeft") targetIndex = (currentIndex - 1 + TABS.length) % TABS.length;
    else if (event.key === "Home") targetIndex = 0;
    else if (event.key === "End") targetIndex = TABS.length - 1;
    else return;
    event.preventDefault();
    selectOutlineTab(TABS[targetIndex].id, true);
  }

  function addForeshadowing() {
    setForeshadowingItems((current) => [...current, {
      text: "",
      first_chapter: nextChapter,
      last_touched_chapter: nextChapter,
      status: "open",
      payoff_plan: "",
      resolved_chapter: null,
    }]);
    setForeshadowingFilter("active");
    setForeshadowingError("");
    setForeshadowingMessage("");
  }

  async function saveForeshadowing() {
    const normalizedItems = foreshadowingItems.map((item) =>
      item.status === "open" || item.status === "reinforced"
        ? { ...item, resolved_chapter: null }
        : item,
    );
    for (const [index, item] of normalizedItems.entries()) {
      const prefix = `第 ${index + 1} 条伏笔：`;
      if (!item.text.trim()) {
        setForeshadowingError(`${prefix}伏笔内容不能为空。`);
        return;
      }
      if (!Number.isInteger(item.first_chapter) || item.first_chapter < 0) {
        setForeshadowingError(`${prefix}首次章不能小于 0。`);
        return;
      }
      if (!Number.isInteger(item.last_touched_chapter) || item.last_touched_chapter < item.first_chapter) {
        setForeshadowingError(`${prefix}最近推进章不能小于首次章。`);
        return;
      }
      if (
        item.status === "resolved" &&
        (!Number.isInteger(item.resolved_chapter) || (item.resolved_chapter as number) < item.last_touched_chapter)
      ) {
        setForeshadowingError(`${prefix}回收章不能小于最近推进章。`);
        return;
      }
      if (
        item.status === "expired" && item.resolved_chapter !== null &&
        (!Number.isInteger(item.resolved_chapter) || item.resolved_chapter < item.last_touched_chapter)
      ) {
        setForeshadowingError(`${prefix}回收章不能小于最近推进章。`);
        return;
      }
    }
    setForeshadowingSaving(true);
    setForeshadowingError("");
    setForeshadowingMessage("");
    try {
      setForeshadowingItems(normalizedItems);
      const saved = await updateProjectForeshadowing(projectId, normalizedItems, foreshadowingVersion);
      setForeshadowingItems(saved.items);
      setForeshadowingVersion(saved.version ?? "");
      setForeshadowingMessage("伏笔账本已保存。");
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      setForeshadowingError(
        detail.includes("foreshadowing_version_conflict")
          ? "伏笔账本已有新内容，请刷新页面后再保存。"
          : `伏笔保存失败：${detail}`,
      );
    } finally {
      setForeshadowingSaving(false);
    }
  }

  function updatePositioningField(field: PositioningField, value: string) {
    setDraft((current) => current ? {
      ...current,
      overall: { ...current.overall, positioning: { ...current.overall.positioning, [field]: value } },
    } : current);
  }

  function updateCoreAdvantageField(field: CoreAdvantageField, value: string) {
    setDraft((current) => current ? {
      ...current,
      overall: { ...current.overall, core_advantage: { ...current.overall.core_advantage, [field]: value } },
    } : current);
  }

  function updateCentralMysteryField(field: CentralMysteryTextField, value: string) {
    setDraft((current) => current ? {
      ...current,
      overall: { ...current.overall, central_mystery: { ...current.overall.central_mystery, [field]: value } },
    } : current);
  }

  function updateProtagonistDriveField(field: ProtagonistDriveField, value: string) {
    setDraft((current) => current ? {
      ...current,
      overall: { ...current.overall, protagonist_drive: { ...current.overall.protagonist_drive, [field]: value } },
    } : current);
  }

  async function saveOutline() {
    if (!draft) return false;
    const coreEndingChapter = Number(overallNumbers.core);
    const extensionCeilingChapter = Number(overallNumbers.ceiling);
    if (
      !overallNumbers.core.trim() ||
      !overallNumbers.ceiling.trim() ||
      !Number.isInteger(coreEndingChapter) ||
      !Number.isInteger(extensionCeilingChapter)
    ) {
      setLocalError("请输入有效的核心完结章数和最大扩展章数。");
      return false;
    }
    setLocalError("");
    setSaving(true);
    setMessage("");
    try {
      const { source: _source, ...payload } = draft;
      const saved = await updateProjectOutline(projectId, payload);
      receiveOutline(saved);
      setNewChapterNumber(null);
      setNewArcIdToEdit("");
      setAuditRefreshKey(key => key + 1);
      setMessage("大纲已保存，下一次剧情规划会读取这版内容。");
      try {
        setVolumeWorkflow(await fetchVolumeWorkflow(projectId, nextChapter));
        setVolumeWorkflowError("");
      } catch (err) {
        setVolumeWorkflowError(userFacingErrorMessage(err));
      }
      return true;
    } catch (err) {
      setMessage(`保存失败：${userFacingErrorMessage(err)}`);
      return false;
    } finally {
      setSaving(false);
    }
  }

  function receiveOutline(outline: ProjectOutline) {
    const normalized = withOutlineDefaults(outline);
    savedDraft.current = normalized;
    setDraft(normalized);
    setOverallNumbers({
      core: String(normalized.overall.core_ending_chapter),
      ceiling: String(normalized.overall.extension_ceiling_chapter),
    });
  }

  async function runGeneration(mode: OutlineGenerationMode, restartFrom?: OutlineGenerationPhaseId) {
    if (!draft) return;
    let plannerStarted = false;
    setLastGenerationMode(mode);
    setGenerating(mode);
    setMessage("");
    try {
      plannerStarted = true;
      const generated = await generateProjectOutline(projectId, mode, guidance.trim(), restartFrom);
      receiveOutline({ ...generated.outline, source: "saved" });
      setGuidance("");
      setMessage(
        mode === "regenerate"
            ? "大纲和开篇角色已重新生成。"
            : "大纲和开篇角色已生成。",
      );
    } catch (err) {
      const detail = err instanceof Error ? err.message : String(err);
      setMessage(
        `生成失败：${detail}`,
      );
    } finally {
      if (plannerStarted) {
        try {
          setGenerationCheckpoints(await fetchOutlineGenerationCheckpoints(projectId));
        } catch {
          // Generation result remains usable even if the progress view cannot refresh.
        }
      }
      setGenerating(null);
    }
  }

  async function refreshVolumeWorkspace() {
    const [outline, rollingOutline, workflow] = await Promise.all([
      fetchProjectOutline(projectId),
      fetchProjectRollingOutline(projectId).catch(() => ({
        schema_version: "rolling-outline/v1" as const,
        chapters: [],
      })),
      fetchVolumeWorkflow(projectId, nextChapter),
    ]);
    receiveOutline(outline);
    setRollingChapters(rollingOutline.chapters ?? []);
    setAuditRefreshKey(key => key + 1);
    setVolumeWorkflow(workflow);
  }

  async function handleDesignNextVolume() {
    setVolumeWorkflowBusy(true);
    setVolumeWorkflowError("");
    setMessage("");
    try {
      await designNextVolume(projectId, guidance.trim());
      await refreshVolumeWorkspace();
      setGuidance("");
      setMessage("卷纲已生成，可以手写下一章或补齐近期章纲。");
      selectOutlineTab("chapters");
    } catch (err) {
      setVolumeWorkflowError(err instanceof Error ? err.message : String(err));
    } finally {
      setVolumeWorkflowBusy(false);
    }
  }

  useEffect(() => {
    let cancelled = false;
    fetchEndingPlan(projectId).then(({ job }) => {
      if (!cancelled) setEndingJob((current) => current ?? job);
    }).catch(() => {});
    return () => { cancelled = true; };
  }, [projectId]);

  useEffect(() => {
    if (!endingJob || !["queued", "running"].includes(endingJob.status)) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const { job } = await fetchEndingPlan(projectId);
        if (cancelled || !job) return;
        if (job.status === "completed") {
          await refreshVolumeWorkspace();
          if (cancelled) return;
          selectOutlineTab("chapters");
          setMessage(`结尾规划已保存：第${job.result?.chapter_range[0]}—${job.result?.chapter_range[1]}章。可以继续编辑细纲，再到写作页写正文。`);
          setEndingJob(job);
        } else if (job.status === "failed") {
          setEndingJob(job);
        } else {
          setEndingJob(job);
          timer = setTimeout(poll, 2000);
        }
      } catch (err) {
        if (!cancelled) {
          setLocalError(`读取规划进度失败：${userFacingErrorMessage(err)}`);
          timer = setTimeout(poll, 5000);
        }
      }
    }
    timer = setTimeout(poll, 1000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [projectId, endingJob?.job_id, endingJob?.status]);

  async function handlePlanEnding() {
    if (!draft || endingBusy) return;
    setEndingStarting(true);
    setLocalError("");
    setMessage("");
    try {
      setEndingJob(await startEndingPlan(projectId, draft, guidance.trim()));
    } catch (err) {
      setLocalError(`结尾规划未启动：${userFacingErrorMessage(err)}`);
    } finally {
      setEndingStarting(false);
    }
  }

  async function handleGenerateVolumeDetail() {
    if (!volumeWorkflow?.volume_id) return;
    setVolumeWorkflowBusy(true);
    setVolumeWorkflowError("");
    setMessage("");
    try {
      await generateVolumeDetail(projectId, volumeWorkflow.volume_id, guidance.trim());
      await refreshVolumeWorkspace();
      setGuidance("");
      setMessage("本卷章节细纲已更新。");
      selectOutlineTab("chapters");
    } catch (err) {
      setVolumeWorkflowError(err instanceof Error ? err.message : String(err));
    } finally {
      setVolumeWorkflowBusy(false);
    }
  }

  async function handleGenerateChapterWindow() {
    setVolumeWorkflowBusy(true);
    setVolumeWorkflowError("");
    setMessage("");
    try {
      if (draft !== savedDraft.current && !(await saveOutline())) return;
      const result = await generateChapterWindow(projectId, guidance.trim());
      await refreshVolumeWorkspace();
      setGuidance("");
      setMessage(`第 ${result.window_range[0]} 至 ${result.window_range[1]} 章的章纲已补齐。`);
      selectOutlineTab("chapters");
    } catch (err) {
      setVolumeWorkflowError(userFacingErrorMessage(err));
    } finally {
      setVolumeWorkflowBusy(false);
    }
  }

  async function handleSceneSaved(saved: RollingOutlineChapter) {
    setRollingChapters(rows => rows.map(chapter => chapter.chapter_number === saved.chapter_number ? saved : chapter));
    setAuditRefreshKey(key => key + 1);
    try {
      const outline = await fetchProjectOutline(projectId);
      const previousSaved = savedDraft.current;
      const normalized = withOutlineDefaults(outline);
      savedDraft.current = normalized;
      setDraft(current => current && current !== previousSaved ? {
        ...current,
        chapters: [
          ...current.chapters.filter(c => c.chapter_number !== saved.chapter_number),
          ...outline.chapters.filter(c => c.chapter_number === saved.chapter_number),
        ].sort((a, b) => a.chapter_number - b.chapter_number),
      } : normalized);
    } catch {
      setLocalError("场景细纲已保存，请刷新页面读取对应章纲。");
    }
  }

  function renderChapter(row: ChapterRow) {
    const number = row.chapter.chapter_number;
    const written = writtenByNumber.get(number);
    if (row.kind === "scene") {
      return <SceneOutlineEditor key={`scene-${number}`} chapter={row.chapter} record={row.record} editInBuild={editInBuild} readFirst={activeTab === "overall"}
        projectId={projectId} written={written} onSaved={handleSceneSaved} />;
    }
    return <ChapterRecordEditor key={`chapter-${number}`} chapter={row.chapter} written={written} projectId={projectId} editInBuild={editInBuild} readFirst={activeTab === "overall"}
      startOpen={newChapterNumber === number} saving={saving}
      onChange={patch => updateChapter(row.index, patch)} onSave={saveOutline}
      onDelete={() => setDraft(current => current ? { ...current, chapters: current.chapters.filter((_, index) => index !== row.index) } : current)} />;
  }

  return (
    <div className="ws-page ws-page--outline">
      <PageHeader
        crumbs={[
          { label: "我的作品", href: "/projects" },
          { label: project?.title || "作品", href: `/projects/${encodedProjectId}` },
        ]}
        title="故事大纲"
        actions={draft && (draft !== savedDraft.current || saving || draft.source === "legacy") ? <button className="ws-btn" type="button" onClick={() => void saveOutline()} disabled={saving || generating !== null || endingBusy || volumeWorkflowBusy}>
          {saving ? "保存中..." : "保存大纲"}
        </button> : canWriteNext && activeTab !== "chapters" ? (
          <Link className="ws-btn ws-btn--primary" href={`/projects/${encodedProjectId}/write?chapter=${nextChapter}`}>开始写第 {nextChapter} 章</Link>
        ) : endingReached && activeTab !== "chapters" ? (
          <button className="ws-btn" type="button" onClick={() => selectOutlineTab("chapters")}>查看结尾章纲</button>
        ) : activeTab !== "chapters" && volumeWorkflow?.volume_id ? (
          <button className="ws-btn" type="button" onClick={() => selectOutlineTab("chapters")}>准备第 {nextChapter} 章</button>
        ) : null}
      />

      {projectError || loadError ? (
        <div className="ws-card" style={{ borderColor: "var(--ws-danger)" }}>
          <p style={{ color: "var(--ws-danger)", margin: 0 }}>加载失败：{userFacingErrorMessage(projectError || loadError)}</p>
        </div>
      ) : null}

      {endingBusy ? <div className="ws-card" role="status">{endingJob?.progress || "正在启动结尾规划…"} 页面可以刷新，完成后自动保存。</div> : null}
      {endingJob?.status === "failed" ? <div className="ws-card" role="alert">结尾规划失败：{userFacingErrorMessage(endingJob.error)} 原大纲保留，可以重试。</div> : null}
      <fieldset disabled={endingBusy || volumeWorkflowBusy} style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }}>
      <section className="ws-outline-workspace" aria-label="三级大纲编辑器">
        <div className="ws-outline-tabs" role="tablist" aria-label="大纲层级">
          {TABS.map((tab) => (
            <button
              className={`ws-outline-tab${activeTab === tab.id ? " is-active" : ""}`}
              id={`outline-tab-${tab.id}`}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              aria-controls={`outline-panel-${tab.id}`}
              tabIndex={activeTab === tab.id ? 0 : -1}
              key={tab.id}
              onClick={() => selectOutlineTab(tab.id)}
              onKeyDown={(event) => handleTabKeyDown(event, tab.id)}
            >
              {tab.label}
            </button>
          ))}
        </div>
        {continuationStart !== null ? <p className="ws-card__hint">覆盖原著与续写后的全书方向</p>
          : draft?.source === "legacy" ? <p className="ws-card__hint">当前是旧大纲预览，保存后转为新版结构。</p> : null}

        {draft ? (
          <>
            {volumeWorkflow && (activeTab === "chapters" || !volumeWorkflow.volume_range) ? (
              <section className="ws-outline-current" aria-label="当前卷写作流程">
                <div>
                <h2>{endingReached ? "收尾卷" : volumeWorkflow.volume_range ? "当前卷" : isFirstVolume ? "首卷" : "下一卷"}{(workflowVolume ?? activeArc)?.title ? ` · ${(workflowVolume ?? activeArc)?.title}` : ""}</h2>
                {volumeWorkflow.volume_range ? <p className="ws-card__hint">第 {volumeWorkflow.volume_range[0]} 至 {volumeWorkflow.volume_range[1]} 章</p> : null}
                {endingReached ? (
                  <p>全书在第 {draft.overall.core_ending_chapter} 章收尾。</p>
                ) : volumeWorkflow.volume_range ? (
                  <p>{outlineExcerpt(workflowVolume?.goal ?? activeArc?.goal, workflowVolume?.obstacle ?? activeArc?.obstacle, workflowVolume?.payoff ?? activeArc?.payoff)}</p>
                ) : (
                  <p>第 {nextChapter} 章还没有所属的卷。</p>
                )}
                {!endingReached && !canWriteNext && volumeWorkflow.volume_range ? <p className="ws-card__hint">
                  {volumeWorkflow.opening?.message || (volumeWorkflowReason === "volume_detail_required" || volumeWorkflowReason === "chapter_outline_required"
                    ? `补齐第 ${nextChapter} 章的章纲后，就可以继续写正文。` : `待规划第 ${nextChapter} 章。`)}
                </p> : null}
                </div>
                <div className="ws-outline-generation__actions">
                  {endingReached ? (
                    <>
                      <button className="ws-btn" type="button" onClick={() => selectOutlineTab("chapters")}>
                        查看结尾细纲
                      </button>
                      <Link className="ws-btn ws-btn--primary" href={`/projects/${encodedProjectId}/write?chapter=${draft.overall.core_ending_chapter}`}>
                        修订第 {draft.overall.core_ending_chapter} 章
                      </Link>
                    </>
                  ) : canWriteNext ? (
                    <Link className="ws-btn ws-btn--primary" href={`/projects/${encodedProjectId}/write?chapter=${nextChapter}`}>
                      开始写第 {nextChapter} 章
                    </Link>
                  ) : volumeWorkflow.opening ? (
                    <Link className="ws-btn ws-btn--primary" href={`/projects/${encodedProjectId}/build`}>
                      {volumeWorkflow.volume_range ? "前往开书准备补齐章纲" : "前往准备故事"}
                    </Link>
                  ) : volumeWorkflow.next_action === "design_next_volume" ? (
                    <button className="ws-btn ws-btn--primary" type="button" disabled={volumeWorkflowBusy} onClick={() => void handleDesignNextVolume()}>
                      {volumeWorkflowBusy ? "设计中..." : isFirstVolume ? "设计首卷" : "设计下一卷"}
                    </button>
                  ) : null}
                  {!endingReached && needsChapterWindow && !volumeWorkflow.opening ? (
                    <button className={`ws-btn${canWriteNext ? "" : " ws-btn--primary"}`} type="button" disabled={volumeWorkflowBusy || saving}
                      onClick={() => void handleGenerateChapterWindow()}>{volumeWorkflowBusy ? "正在规划…" : draft !== savedDraft.current ? "保存并补齐近期章纲" : "补齐近期章纲"}</button>
                  ) : null}
                  {!endingReached && canWriteNext && needsChapterWindow && volumeWorkflow.opening ? (
                    <Link className="ws-btn" href={`/projects/${encodedProjectId}/build`}>前往开书准备补齐章纲</Link>
                  ) : null}
                </div>
              </section>
            ) : null}
            {volumeWorkflowError ? <p role="alert" className="ws-outline-error">卷章规划未完成。{userFacingErrorMessage(volumeWorkflowError)}</p> : null}
          </>
        ) : null}
        {message ? <p className="ws-outline-message">{message}</p> : null}
        {localError ? <p className="ws-outline-error">{localError}</p> : null}
        {warnings.map((warning) => (
          <p className="ws-outline-warning" key={warning}>
            {warning}
          </p>
        ))}

        {loading || projectLoading ? <p className="ws-card__hint">正在读取大纲...</p> : null}

        {activeTab === "overall" ? (
          <div role="tabpanel" id="outline-panel-overall" aria-labelledby="outline-tab-overall">
            {draft ? <>
            <section className="ws-manuscript-story" aria-labelledby="outline-story-heading">
              <div className="ws-manuscript-section-head">
                <h2 id="outline-story-heading">全书主线</h2>
                <button type="button" className="ws-outline-text-action" aria-expanded={editingStory}
                  onClick={() => setEditingStory(!editingStory)}>{editingStory ? "返回阅读" : "编辑总纲"}</button>
              </div>
              {editingStory ? <div className="ws-manuscript-edit">
                <label className="ws-outline-field">
                  <span>核心故事</span>
                  <textarea className="ws-input" rows={6} value={draft.overall.story}
                    onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, story: event.target.value } })} />
                </label>
                <button className="ws-btn ws-btn--sm" type="button" disabled={saving} onClick={async () => {
                  if (await saveOutline()) setEditingStory(false);
                }}>保存总纲</button>
              </div> : <>
                <p className="ws-manuscript-prose">{mainStory ? mainStory.slice(0, storyBreak) : "全书主线还没有填写。"}{storyBreak !== undefined ? (
                  <span id="outline-story-rest" className={storyExpanded ? undefined : "ws-manuscript-story__rest"}>{mainStory.slice(storyBreak)}</span>
                ) : null}</p>
                {storyBreak !== undefined ? <button type="button" className="ws-outline-text-action ws-manuscript-story__more"
                  aria-controls="outline-story-rest" aria-expanded={storyExpanded} onClick={() => setStoryExpanded(!storyExpanded)}>
                  {storyExpanded ? "收起主线全文" : "展开主线全文"}
                </button> : null}
              </>}
            </section>

            <section className="ws-manuscript-volumes" aria-labelledby="outline-volumes-heading">
              <div className="ws-manuscript-section-head">
                <h2 id="outline-volumes-heading">分卷与章节</h2>
              </div>
              {!projectLoading && draft.arcs.map((arc, index) => (
                <OutlineVolumeContents key={arc.id} arc={arc} index={index} nextChapter={currentChapterNumber + 1}
                  initiallyOpen={arc.id === ((workflowVolume ?? activeArc)?.id ?? draft.arcs[0]?.id)}
                  chapters={chaptersByVolume.get(arc.id) ?? []}
                  renderChapter={renderChapter} onEdit={() => {
                    setNewArcIdToEdit(arc.id);
                    selectOutlineTab("arcs");
                    requestAnimationFrame(() => document.getElementById(`outline-arc-${arc.id}`)?.scrollIntoView({ block: "start" }));
                  }}
                />
              ))}
              {!draft.arcs.length ? <p className="ws-manuscript-empty">还没有分卷。 <button className="ws-outline-text-action" type="button"
                onClick={() => selectOutlineTab("arcs")}>打开卷纲</button></p> : null}
              {unassignedChapters.length ? <details className="ws-writing-details">
                <summary>未归卷章纲（{unassignedChapters.length} 章）</summary>
                {unassignedChapters.map(renderChapter)}
              </details> : null}
            </section>
            <div className="ws-outline-grid ws-manuscript-tools">
            <details className="ws-writing-details ws-outline-field--wide">
              <summary>编辑故事设定与全书结构</summary>
              <div className="ws-outline-grid">
            <p className="ws-card__hint ws-outline-field--wide">
              大纲模板：{project?.world_blueprint?.genre_plugin_ids?.[0] || "未选择类型"} · novel-outline-template/v1
            </p>
            {POSITIONING_FIELDS.map(({ field, label }) => (
              <label className="ws-outline-field" key={field}>
                <span>{label}</span>
                <textarea
                  className="ws-input"
                  rows={3}
                  value={draft.overall.positioning[field]}
                  onChange={(event) => updatePositioningField(field, event.target.value)}
                />
              </label>
            ))}
            <label className="ws-outline-field ws-outline-field--wide">
              <span>核心卖点</span>
              <textarea className="ws-input" rows={3} value={draft.overall.core_selling_point} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, core_selling_point: event.target.value } })} />
            </label>
            <h3 className="ws-outline-field--wide">主角驱动力</h3>
            {([[
              "immediate_need", "眼前需求"], ["trigger", "触发原因"], ["short_term_goal", "短期目标"], ["failure_stakes", "失败代价"], ["long_term_transition", "转向长期目标的节点"],
            ] as const).map(([field, label]) => (
              <label className="ws-outline-field" key={field}>
                <span>{label}</span>
                <textarea className="ws-input" rows={3} value={draft.overall.protagonist_drive[field]} onChange={(event) => updateProtagonistDriveField(field, event.target.value)} />
              </label>
            ))}
            <h3 className="ws-outline-field--wide">核心优势</h3>
            {([[
              "name", "名称"], ["type", "类型"], ["ability", "具体能力"], ["growth_rule", "成长规则"], ["limits", "限制或代价"], ["early_payoff", "前期首次兑现"],
            ] as const).map(([field, label]) => (
              <label className="ws-outline-field" key={field}>
                <span>{label}</span>
                <textarea className="ws-input" rows={3} value={draft.overall.core_advantage[field]} onChange={(event) => updateCoreAdvantageField(field, event.target.value)} />
              </label>
            ))}
            <h3 className="ws-outline-field--wide">核心谜团</h3>
            {([[
              "surface_anomaly", "表层异常"], ["hidden_truth", "隐藏真相"], ["reality_impact", "现实影响"],
            ] as const).map(([field, label]) => (
              <label className="ws-outline-field" key={field}>
                <span>{label}</span>
                <textarea className="ws-input" rows={3} value={draft.overall.central_mystery[field]} onChange={(event) => updateCentralMysteryField(field, event.target.value)} />
              </label>
            ))}
            <label className="ws-outline-field ws-outline-field--wide">
              <span>分阶段揭露路径（每行一项）</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.central_mystery.reveal_path.join("\n")}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, central_mystery: { ...draft.overall.central_mystery, reveal_path: event.target.value.split("\n").map((item) => item.trim()).filter(Boolean) } } })}
              />
            </label>
            <h3 className="ws-outline-field--wide">全书结构</h3>
            <label className="ws-outline-field">
              <span>核心完结章数</span>
              <input
                className="ws-input"
                type="number"
                min={story?.current_chapter || 1}
                value={overallNumbers.core}
                onChange={(event) => updateOverallNumber("core_ending_chapter", event.target.value)}
              />
            </label>
            <label className="ws-outline-field ws-outline-field--wide">
              <span>主题命题</span>
              <textarea
                className="ws-input"
                rows={3}
                value={draft.overall.theme_statement}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, theme_statement: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>前台故事</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.foreground_story}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, foreground_story: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>后台故事</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.background_story}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, background_story: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>全书可验证目标</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.book_objective}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, book_objective: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>终局画面</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.ending_image}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, ending_image: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>最大扩展章数</span>
              <input
                className="ws-input"
                type="number"
                min={story?.current_chapter || 1}
                value={overallNumbers.ceiling}
                onChange={(event) => updateOverallNumber("extension_ceiling_chapter", event.target.value)}
              />
            </label>
            <label className="ws-outline-field">
              <span>规划卷数</span>
              <input className="ws-input" type="number" min={0} value={draft.overall.planned_arc_count} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, planned_arc_count: Number(event.target.value) } })} />
            </label>
            <label className="ws-outline-field">
              <span>规划章数</span>
              <input className="ws-input" type="number" min={0} value={draft.overall.planned_length} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, planned_length: Number(event.target.value) } })} />
            </label>
            <label className="ws-outline-field">
              <span>扩展路线</span>
              <textarea className="ws-input" rows={3} value={draft.overall.expansion_route} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, expansion_route: event.target.value } })} />
            </label>
            <label className="ws-outline-field">
              <span>主角长期目标</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.protagonist_goal}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, protagonist_goal: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>主线冲突</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.main_conflict}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, main_conflict: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>成长路线</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.growth_path}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, growth_path: event.target.value } })}
              />
            </label>
            <label className="ws-outline-field">
              <span>结局方向</span>
              <textarea
                className="ws-input"
                rows={4}
                value={draft.overall.ending_direction}
                onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, ending_direction: event.target.value } })}
              />
            </label>
            <div className="ws-outline-field ws-outline-field--wide">
              <span>长期主线</span>
              <div className="ws-outline-list">
                {draft.overall.long_term_lines.map((line, index) => (
                  <article className="ws-outline-item" key={`${line.name}-${index}`}>
                    <div className="ws-outline-grid">
                      <label className="ws-outline-field"><span>名称</span><input className="ws-input" value={line.name} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, long_term_lines: draft.overall.long_term_lines.map((item, itemIndex) => itemIndex === index ? { ...item, name: event.target.value } : item) } })} /></label>
                      <label className="ws-outline-field"><span>作用</span><input className="ws-input" value={line.purpose} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, long_term_lines: draft.overall.long_term_lines.map((item, itemIndex) => itemIndex === index ? { ...item, purpose: event.target.value } : item) } })} /></label>
                      <label className="ws-outline-field"><span>起点</span><textarea className="ws-input" rows={2} value={line.start_state} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, long_term_lines: draft.overall.long_term_lines.map((item, itemIndex) => itemIndex === index ? { ...item, start_state: event.target.value } : item) } })} /></label>
                      <label className="ws-outline-field"><span>推进步骤（每行一项）</span><textarea className="ws-input" rows={3} value={line.progression_steps.join("\n")} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, long_term_lines: draft.overall.long_term_lines.map((item, itemIndex) => itemIndex === index ? { ...item, progression_steps: event.target.value.split("\n").map((value) => value.trim()).filter(Boolean) } : item) } })} /></label>
                      <label className="ws-outline-field ws-outline-field--wide"><span>最终兑现</span><textarea className="ws-input" rows={2} value={line.final_payoff} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, long_term_lines: draft.overall.long_term_lines.map((item, itemIndex) => itemIndex === index ? { ...item, final_payoff: event.target.value } : item) } })} /></label>
                    </div>
                  </article>
                ))}
              </div>
            </div>
              </div>
            </details>
            <details className="ws-writing-details ws-outline-field--wide">
              <summary>完结与续写</summary>
              <div className="ws-writing-details__content">
              <p className="ws-card__hint">自动读取已写剧情、人物现状和未回收伏笔，填好收束路线、结局契约与逐章细纲，并切换到收束。正文保留。</p>
              {endingReached ? <p className="ws-card__hint">结尾正文已经存在。再次规划会更新结尾细纲，请在章节大纲中逐章对照正文，记录核对结论后再修订。</p> : null}
              <button className="ws-btn ws-btn--primary" type="button" onClick={() => void handlePlanEnding()} disabled={saving || generating !== null || volumeWorkflowBusy || bootstrapBusy || currentChapterNumber < 1}>
                自动规划结尾
              </button>
              <p className="ws-card__hint">{!story ? "正在读取章节进度…" : endingReached && closingArc ? `以第${closingArc.start_chapter - 1}章为承接点，重新规划第${closingArc.start_chapter}—${closingArc.end_chapter}章结尾细纲。` : `从第${currentChapterNumber + 1}章接着收尾，自动安排需要的章节。`}</p>
              <div className="ws-outline-grid">
                <label className="ws-outline-field">
                  <span>收束路线</span>
                  <small>接下来怎样走到结尾：写清剩余事件和先后顺序。</small>
                  <textarea className="ws-input" aria-label="收束路线" rows={3} placeholder="例如：完成最后的任务，交接责任，再返家休养。" value={draft.overall.closing_route} onChange={(event) => setDraft({ ...draft, overall: { ...draft.overall, closing_route: event.target.value } })} />
                </label>
                <label className="ws-outline-field ws-outline-field--wide">
                  <span>核心结局契约</span>
                  <small>结尾必须兑现的结果与限制：人物去向、未结主线、保留的代价。</small>
                  <textarea
                    aria-label="核心结局契约"
                    className="ws-input"
                    rows={3}
                    placeholder="例如：旧任务完成；人物代价保留；不再开启新危机或下一卷。"
                    value={draft.overall.ending_contract}
                    onChange={(event) =>
                      setDraft({ ...draft, overall: { ...draft.overall, ending_contract: event.target.value } })
                    }
                  />
                </label>
                <div className="ws-outline-field ws-outline-field--wide">
                  <span>长篇策略</span>
                  <small>观察中沿现有规划推进；扩展规划后续新卷；收束按上述路线准备结尾。</small>
                  <div className="ws-outline-strategy" role="radiogroup" aria-label="长篇策略">
                    {([
                      ["observe", "观察中"],
                      ["expand", "扩展"],
                      ["close", "收束"],
                    ] as const).map(([value, label]) => (
                      <label key={value}>
                        <input
                          type="radio"
                          name="outline-strategy"
                          value={value}
                          checked={draft.overall.current_strategy === value}
                          disabled={value === "close" && closeRouteMissing}
                          onChange={() =>
                            setDraft({
                              ...draft,
                              overall: { ...draft.overall, current_strategy: value },
                            })
                          }
                        />
                        <span>{label}</span>
                      </label>
                    ))}
                  </div>
                  {closeRouteMissing ? (
                    <span className="ws-outline-strategy__reason">先填写上面的收束路线，就可以选择收束。</span>
                  ) : null}
                  <p className="ws-card__hint">当前选择：{draft.overall.current_strategy === "close" ? "收束" : draft.overall.current_strategy === "expand" ? "扩展" : "观察中"}；目标完结章：第 {draft.overall.core_ending_chapter} 章。修改后请点击“保存大纲”。</p>
                </div>
              </div>
              {draft.overall.current_strategy === "close" ? <EndingAuditChecklist projectId={projectId} refreshKey={auditRefreshKey} /> : null}
              </div>
            </details>
            </div>
            </> : null}
            <details className="ws-writing-details" id="outline-foreshadowing" open={requestedTab === "foreshadowing" || undefined}>
            <summary>伏笔账本</summary>
            <div className="ws-foreshadowing" role="region" aria-label="伏笔账本">
            <fieldset className="ws-foreshadowing__fieldset" disabled={foreshadowingSaving}>
            <div className="ws-section-head ws-foreshadowing__head">
              <div>
                <p className="ws-card__hint">章节生成后自动记录，只有明确回收或手动修改才关闭。</p>
              </div>
              <div className="ws-foreshadowing__actions">
                {foreshadowingItems.length > 0 ? (
                  <button className="ws-btn" type="button" onClick={addForeshadowing}>新增伏笔</button>
                ) : null}
                <button
                  className="ws-btn ws-btn--primary"
                  type="button"
                  disabled={foreshadowingSaving || foreshadowingLoading}
                  onClick={() => void saveForeshadowing()}
                >
                  {foreshadowingSaving ? "保存中..." : "保存伏笔"}
                </button>
              </div>
            </div>

            <div className="ws-segmented-control ws-foreshadowing__filters" aria-label="伏笔筛选">
              {FORESHADOWING_FILTERS.map((filter) => (
                <button
                  key={filter.id}
                  type="button"
                  aria-pressed={foreshadowingFilter === filter.id}
                  onClick={() => setForeshadowingFilter(filter.id)}
                >
                  {filter.label}
                </button>
              ))}
            </div>

            {foreshadowingMessage ? <p className="ws-outline-message" role="status" aria-live="polite">{foreshadowingMessage}</p> : null}
            {foreshadowingError ? <p className="ws-outline-error" role="alert">{foreshadowingError}</p> : null}
            {foreshadowingLoading ? <p className="ws-card__hint" role="status" aria-live="polite">正在读取伏笔账本...</p> : null}

            {!foreshadowingLoading && visibleForeshadowingItems.length === 0 ? (
              <div className="ws-foreshadowing__empty">
                <p className="ws-card__hint">暂无伏笔记录。</p>
                <button className="ws-btn" type="button" onClick={addForeshadowing}>新增伏笔</button>
              </div>
            ) : null}

            <div className="ws-foreshadowing__list">
              {visibleForeshadowingItems.map(({ item, index }) => (
                <article className="ws-foreshadowing__item" key={index}>
                  <div className="ws-foreshadowing__row-head">
                    <strong>伏笔 {index + 1}</strong>
                    <button
                      className="ws-btn ws-btn--icon"
                      type="button"
                      title="删除伏笔"
                      aria-label="删除伏笔"
                      onClick={() => setForeshadowingItems((current) => current.filter((_, itemIndex) => itemIndex !== index))}
                    >
                      <Trash2 aria-hidden="true" size={17} />
                    </button>
                  </div>
                  <div className="ws-foreshadowing__grid">
                    <label className="ws-outline-field ws-foreshadowing__text">
                      <span>伏笔内容</span>
                      <textarea className="ws-input" rows={3} value={item.text} onChange={(event) => updateForeshadowing(index, { text: event.target.value })} />
                    </label>
                    <label className="ws-outline-field">
                      <span>状态</span>
                      <select className="ws-input" value={item.status} onChange={(event) => updateForeshadowingStatus(index, event.target.value as ForeshadowingStatus)}>
                        {Object.entries(FORESHADOWING_STATUS_LABELS).map(([status, label]) => <option key={status} value={status}>{label}</option>)}
                      </select>
                    </label>
                    <label className="ws-outline-field">
                      <span>首次章</span>
                      <input className="ws-input" type="number" min={0} value={item.first_chapter} onChange={(event) => updateForeshadowing(index, { first_chapter: Number(event.target.value) })} />
                    </label>
                    <label className="ws-outline-field">
                      <span>最近推进章</span>
                      <input className="ws-input" type="number" min={item.first_chapter} value={item.last_touched_chapter} onChange={(event) => updateForeshadowing(index, { last_touched_chapter: Number(event.target.value) })} />
                    </label>
                    {item.status === "resolved" ? (
                      <label className="ws-outline-field">
                        <span>回收章</span>
                        <input className="ws-input" type="number" min={item.last_touched_chapter} value={item.resolved_chapter ?? ""} onChange={(event) => updateForeshadowing(index, { resolved_chapter: event.target.value ? Number(event.target.value) : null })} />
                      </label>
                    ) : null}
                    <label className="ws-outline-field ws-foreshadowing__payoff">
                      <span>回收计划</span>
                      <textarea className="ws-input" rows={3} value={item.payoff_plan} onChange={(event) => updateForeshadowing(index, { payoff_plan: event.target.value })} />
                    </label>
                  </div>
                </article>
              ))}
            </div>
            </fieldset>
            </div>
            </details>
          </div>
        ) : null}

        {draft && activeTab === "arcs" ? (
          <div role="tabpanel" id="outline-panel-arcs" aria-labelledby="outline-tab-arcs">
            <div className="ws-outline-list">
              {draft.arcs.map((arc, index) => {
                const arcState = continuationStart === null
                  ? "regular"
                  : arc.end_chapter <= continuationStart
                    ? "historical"
                    : arc.start_chapter > continuationStart
                      ? "future"
                      : "crossing";
                const historical = arcState === "historical";
                const stateLabel = arcState === "historical" ? "已发生" : arcState === "future" ? "规划中" : arcState === "crossing" ? "边界待修复" : "";
                return (
                <article data-arc-state={arcState} key={arc.id} id={`outline-arc-${arc.id}`}>
                <details className="ws-writing-details ws-chapter-outline" open={arc.id === newArcIdToEdit || undefined}>
                  <summary>
                    <span className="ws-chapter-outline__preview">
                      <strong>第 {index + 1} 卷 · {arc.title || "未命名"}{stateLabel ? ` · ${stateLabel}` : ""}</strong>
                      <small>第 {arc.start_chapter} 至 {arc.end_chapter} 章{arc.id === (workflowVolume ?? activeArc)?.id ? " · 当前卷" : ""}</small>
                      <span>{outlineExcerpt(arc.goal, arc.obstacle, arc.payoff, arc.end_state) || "待填写本卷剧情"}</span>
                    </span>
                  </summary>
                  <div className="ws-outline-item__head">
                    <strong>卷纲细节</strong>
                    {editInBuild ? <Link href={`/projects/${encodedProjectId}/build`}>在开书准备中编辑卷纲</Link>
                    : <button
                      className="ws-btn ws-btn--sm"
                      type="button"
                      disabled={historical}
                      onClick={() => setDraft({ ...draft, arcs: draft.arcs.filter((_, arcIndex) => arcIndex !== index) })}
                    >
                      删除
                    </button>}
                  </div>
                  <fieldset className="ws-outline-grid" disabled={historical || editInBuild}>
                    <label className="ws-outline-field">
                      <span>卷名</span>
                      <input className="ws-input" value={arc.title} onChange={(event) => updateArc(index, { title: event.target.value })} />
                    </label>
                    <label className="ws-outline-field">
                      <span>阶段对手</span>
                      <input className="ws-input" value={arc.stage_antagonist} onChange={(event) => updateArc(index, { stage_antagonist: event.target.value })} />
                    </label>
                    {isGameProject ? (
                      <label className="ws-outline-field">
                        <span>网游长篇阶段</span>
                        <select className="ws-input" value={arc.pacing_stage_id ?? ""} onChange={(event) => updateArc(index, { pacing_stage_id: event.target.value })}>
                          <option value="">暂未指定</option>
                          {GAME_PACING_STAGES.map((stage) => <option key={stage.id} value={stage.id}>{stage.label}</option>)}
                        </select>
                      </label>
                    ) : null}
                    <div className="ws-outline-range">
                      <label className="ws-outline-field">
                        <span>起始章</span>
                        <input
                          className="ws-input"
                          type="number"
                          min={1}
                          value={arc.start_chapter}
                          onChange={(event) => updateArc(index, { start_chapter: Number(event.target.value) })}
                        />
                      </label>
                      <label className="ws-outline-field">
                        <span>结束章</span>
                        <input
                          className="ws-input"
                          type="number"
                          min={1}
                          value={arc.end_chapter}
                          onChange={(event) => updateArc(index, { end_chapter: Number(event.target.value) })}
                        />
                      </label>
                    </div>
                    <label className="ws-outline-field">
                      <span>卷类型</span>
                      <span>
                        <input
                          type="checkbox"
                          checked={arc.is_final_arc ?? false}
                          onChange={(event) => updateArc(index, { is_final_arc: event.target.checked })}
                        />
                        这是收尾卷
                      </span>
                    </label>
                    {([
                      ["goal", "阶段目标"],
                      ["obstacle", "主要阻碍"],
                      ["payoff", "卷尾发生了什么"],
                      ["end_state", "结束状态"],
                    ] as const).map(([field, label]) => (
                      <label className="ws-outline-field" key={field}>
                        <span>{label}</span>
                        <textarea className="ws-input" rows={3} value={arc[field]} onChange={(event) => updateArc(index, { [field]: event.target.value })} />
                      </label>
                    ))}
                    <label className="ws-outline-field">
                      <span>情绪曲线</span>
                      <textarea className="ws-input" rows={3} value={arc.emotional_curve} onChange={(event) => updateArc(index, { emotional_curve: event.target.value })} />
                    </label>
                    <label className="ws-outline-field">
                      <span>这一卷办成的三件事</span>
                      <textarea
                        className="ws-input"
                        rows={4}
                        value={arc.key_results.join("\n")}
                        onChange={(event) => updateArc(index, { key_results: event.target.value.split("\n").map((item) => item.trim()).filter(Boolean) })}
                      />
                    </label>
                    <label className="ws-outline-field">
                      <span>伏笔安排</span>
                      <textarea className="ws-input" rows={3} value={arc.hook_plan} onChange={(event) => updateArc(index, { hook_plan: event.target.value })} />
                    </label>
                    <label className="ws-outline-field">
                      <span>卷尾不可逆变化</span>
                      <textarea className="ws-input" rows={3} value={arc.irreversible_change} onChange={(event) => updateArc(index, { irreversible_change: event.target.value })} />
                    </label>
                    {([[
                      "core_loop", "核心循环"], ["midpoint_turn", "中段转折"], ["climax", "卷末高潮"], ["next_arc_entry", "下卷入口"],
                    ] as const).map(([field, label]) => (
                      <label className="ws-outline-field" key={field}><span>{label}</span><textarea className="ws-input" rows={3} value={arc[field]} onChange={(event) => updateArc(index, { [field]: event.target.value })} /></label>
                    ))}
                    {([[
                      "active_long_term_lines", "推进中的长期线"], ["escalations", "三次升级"], ["relationship_changes", "关系变化"], ["foreshadowing_in", "承接伏笔"], ["foreshadowing_out", "新埋伏笔"],
                    ] as const).map(([field, label]) => (
                      <label className="ws-outline-field" key={field}><span>{label}</span><textarea className="ws-input" rows={3} value={arc[field].join("\n")} onChange={(event) => updateArc(index, { [field]: event.target.value.split("\n").map((item) => item.trim()).filter(Boolean) })} /></label>
                    ))}
                    {isGameProject ? ([
                      ["game_line_payoff", "游戏线阶段结果"],
                      ["reality_line_payoff", "现实线阶段结果"],
                    ] as const).map(([field, label]) => (
                      <label className="ws-outline-field" key={field}>
                        <span>{label}</span>
                        <textarea
                          className="ws-input"
                          rows={3}
                          value={arc[field]}
                          onChange={(event) => updateArc(index, { [field]: event.target.value })}
                        />
                      </label>
                    )) : null}
                    <label className="ws-outline-field">
                      <span>继续路线</span>
                      <textarea
                        className="ws-input"
                        rows={3}
                        value={arc.extension_gate.continue_route}
                        onChange={(event) =>
                          updateArc(index, {
                            extension_gate: { ...arc.extension_gate, continue_route: event.target.value },
                          })
                        }
                      />
                    </label>
                    <label className="ws-outline-field">
                      <span>收束路线</span>
                      <textarea
                        className="ws-input"
                        rows={3}
                        value={arc.extension_gate.close_route}
                        onChange={(event) =>
                          updateArc(index, {
                            extension_gate: { ...arc.extension_gate, close_route: event.target.value },
                          })
                        }
                      />
                    </label>
                    <label className="ws-outline-field ws-outline-field--wide">
                      <span>长期对手留下的痕迹</span>
                      <textarea
                        className="ws-input"
                        rows={3}
                        value={arc.long_term_antagonist_traces.join("\n")}
                        onChange={(event) => updateArc(index, { long_term_antagonist_traces: event.target.value.split("\n").map((item) => item.trim()).filter(Boolean) })}
                      />
                    </label>
                    <div className="ws-outline-field ws-outline-field--wide">
                      <span>本卷剧情节点</span>
                      {(arc.story_nodes ?? []).length > 0 ? (
                        <div className="ws-outline-list">
                          {(arc.story_nodes ?? []).map((node, nodeIndex) => (
                            <article className="ws-outline-item" key={`${arc.id}-node-${node.start_chapter}-${nodeIndex}`}>
                              <div className="ws-outline-item__head">
                                <strong>第 {node.start_chapter}-{node.end_chapter} 章</strong>
                              </div>
                              <div className="ws-outline-grid">
                                {([[
                                  "objective", "人物要办什么事"], ["pressure", "哪里受阻"], ["turn", "哪件事改变了局面"], ["payoff", "这件事最后怎样了"], ["next_effect", "接下来发生什么"],
                                ] as const).map(([field, label]) => (
                                  <label className="ws-outline-field" key={field}>
                                    <span>{label}</span>
                                    <textarea
                                      className="ws-input"
                                      rows={2}
                                      value={node[field]}
                                      onChange={(event) => updateArc(index, {
                                        story_nodes: (arc.story_nodes ?? []).map((item, itemIndex) => (
                                          itemIndex === nodeIndex ? { ...item, [field]: event.target.value } : item
                                        )),
                                      })}
                                    />
                                  </label>
                                ))}
                              </div>
                            </article>
                          ))}
                        </div>
                      ) : (
                        <p>尚未生成剧情节点。每个节点最多覆盖 15 章，生成本卷细纲前需要先补齐。</p>
                      )}
                    </div>
                  </fieldset>
                </details>
                <VolumeTimeline chapters={chaptersByVolume.get(arc.id) ?? []} />
                </article>
                );
              })}
            </div>
            {editInBuild ? <Link className="ws-btn" href={`/projects/${encodedProjectId}/build`}>前往开书准备规划卷纲</Link>
            : <button className="ws-btn" type="button" onClick={addArc}>新增卷纲</button>}
          </div>
        ) : null}

        {draft && !projectLoading && activeTab === "chapters" ? (
          <div role="tabpanel" id="outline-panel-chapters" aria-labelledby="outline-tab-chapters">
            <div className="ws-section-head">
              <h2>{endingReached ? "结尾章纲" : `待写第 ${nextChapter} 章`}</h2>
              {!endingReached && !editInBuild && (!detailRange || nextUnplanned <= detailRange[1]) ? <button className="ws-btn" type="button" onClick={addChapter}>手写第 {nextUnplanned} 章章纲</button> : null}
            </div>
            {recentChapters.map(renderChapter)}
            {!endingReached && !chaptersByNumber.has(nextChapter) ? <p className="ws-card__hint">第 {nextChapter} 章还没有章纲。</p> : null}
            {endingReached && !recentChapters.length ? <p className="ws-card__hint">结尾范围内尚无章纲。</p> : null}
            {laterChapters.length ? <details className="ws-writing-details" open={newChapterNumber !== null && newChapterNumber > lastVisible || undefined}>
              <summary>{endingReached ? "其他已存章纲" : "后续章纲"}（{laterChapters.length} 章）</summary>
              {laterChapters.map(renderChapter)}
            </details> : null}
            {previousChapters.length ? <details className="ws-writing-details">
              <summary>历史章纲（{previousChapters.length} 章）</summary>
              {previousChapters.map(renderChapter)}
            </details> : null}
            {draft.overall.current_strategy === "close" ? <details className="ws-writing-details"><summary>完结核对清单</summary>
              <EndingAuditChecklist projectId={projectId} refreshKey={auditRefreshKey} />
            </details> : null}
          </div>
        ) : null}

        {draft ? (
            <details className="ws-writing-details" open={bootstrapRequested || undefined}>
            <summary>规划工具与生成记录</summary>
            <div className="ws-outline-generation">
            {activeTab === "chapters" && !endingReached && !editInBuild && detailRange && nextUnplanned > detailRange[1] ? (
              <button className="ws-btn ws-btn--sm" type="button" onClick={addChapter}>手写第 {nextUnplanned} 章章纲</button>
            ) : null}
            <label className="ws-outline-field ws-outline-field--wide">
              <span>本次生成补充要求</span>
              <textarea className="ws-input" rows={3} maxLength={1000} value={guidance}
                onChange={(event) => setGuidance(event.target.value)} />
            </label>
            {!endingReached ? <div className="ws-outline-generation__actions">
              {volumeWorkflow?.volume_id && !volumeWorkflow.opening && volumeWorkflow.status !== "detail_complete" ? (
                <button className="ws-btn" type="button" disabled={volumeWorkflowBusy || saving} onClick={() => void handleGenerateVolumeDetail()}>生成本卷完整细纲</button>
              ) : null}
              {editInBuild ? <Link className="ws-btn" href={`/projects/${encodedProjectId}/build`}>调整开书规划</Link>
              : draft.arcs.length === 0 && draft.chapters.length === 0 ? (
                <button className="ws-btn" type="button" disabled={generating !== null || saving} onClick={() => void runGeneration("initial")}>
                  {generating === "initial" ? "生成中..." : "生成大纲"}
                </button>
              ) : (
                <>
                  <button className="ws-btn" type="button" disabled={generating !== null || saving} onClick={() => void runGeneration("regenerate")}>
                    {generating === "regenerate" ? "生成中..." : "重新规划全书大纲"}
                  </button>
                </>
              )}
              {draft.chapters.length > 0 ? (
                <Link className="ws-btn ws-btn--primary" href={`/projects/${encodedProjectId}/world`}>
                  编辑世界观
                </Link>
              ) : null}
            </div> : null}
            {generationCheckpoints && (
              generating !== null
              || generationCheckpoints.phases.some((phase) => phase.status !== "waiting")
            ) ? (
              <section className="ws-outline-generation-progress" aria-label="大纲生成步骤">
                <strong>生成步骤</strong>
                <div className="ws-outline-generation-steps">
                  {generationCheckpoints.phases.map((phase) => (
                    <article key={phase.id}>
                      <b>{OUTLINE_PHASE_LABELS[phase.id]}</b>
                      <p>{OUTLINE_PHASE_STATUS[phase.status] ?? phase.status}</p>
                      {phase.error ? <p className="ws-outline-error">{phase.error}</p> : null}
                      {phase.payload ? (
                        <details>
                          <summary>查看已保存产物</summary>
                          <pre>{JSON.stringify(phase.payload, null, 2)}</pre>
                        </details>
                      ) : null}
                      {phase.status === "failed" && generating === null ? (
                        <button
                          className="ws-btn"
                          type="button"
                          onClick={() => void runGeneration(lastGenerationMode, phase.id)}
                        >
                          从这一步重试
                        </button>
                      ) : null}
                    </article>
                  ))}
                </div>
              </section>
            ) : null}
            {!endingReached && bootstrapStatus ? (
              <section
                className="ws-outline-generation-progress"
                aria-label="续写导入资料补齐"
              >
                <strong>续写导入资料补齐</strong>
                <p>
                  {bootstrapStatus.status === "ready"
                    ? "导入资料已就绪，可以开始正文。"
                    : bootstrapStatus.status === "failed"
                    ? "导入资料补齐失败，请重试。"
                    : "正在补齐导入资料……"}
                </p>
                <div className="ws-outline-generation-steps">
                  {bootstrapStatus.phases.map((phase) => (
                    <article key={phase.id}>
                      <b>{BOOTSTRAP_PHASE_LABELS[phase.id]}</b>
                      <p>{BOOTSTRAP_PHASE_STATUS[phase.status] ?? phase.status}</p>
                      {phase.error ? (
                        <p className="ws-outline-error">{phase.error}</p>
                      ) : null}
                      {phase.artifact && Object.keys(phase.artifact).length > 0 ? (
                        <details>
                          <summary>查看已保存产物</summary>
                          <pre>{JSON.stringify(phase.artifact, null, 2)}</pre>
                        </details>
                      ) : null}
                      {phase.status === "failed" ? (
                        <button
                          className="ws-btn"
                          type="button"
                          disabled={bootstrapBusy}
                          onClick={() => void startBootstrap()}
                        >
                          重试
                        </button>
                      ) : null}
                    </article>
                  ))}
                </div>
                {bootstrapStatus.status === "ready" ? null : (
                  <button
                    className="ws-btn"
                    type="button"
                    disabled={bootstrapBusy}
                    onClick={() => void startBootstrap()}
                  >
                    {bootstrapStatus.status === "failed" ? "重新补齐" : "立即补齐"}
                  </button>
                )}
              </section>
            ) : !endingReached && continuationStart ? (
              <section
                className="ws-outline-generation-progress"
                aria-label="续写导入资料补齐"
              >
                <strong>续写导入资料补齐</strong>
                <p>这是从续写项目跳转过来的旧项目，点击下面的按钮即可补齐导入资料。</p>
                <button
                  className="ws-btn ws-btn--primary"
                  type="button"
                  disabled={bootstrapBusy}
                  onClick={() => void startBootstrap()}
                >
                  补齐导入资料
                </button>
              </section>
            ) : null}
            </div>
            </details>
        ) : null}

      </section>
      </fieldset>
    </div>
  );
}
