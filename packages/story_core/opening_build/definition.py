"""Explicit expansion of the same project graph, never a second state machine."""
from dataclasses import replace

from packages.story_core.build_graph.definition import BuildGraphDefinition
from packages.story_core.outline_templates import OUTLINE_EVENT_GUIDANCE
from packages.story_core.world_build.definition import _task, build_world_build_graph
from .contracts import output_model


CHAPTER_COUNT = 3
INITIAL_CHAPTER_COUNT = 1


def opening_graph(project, *, bind_topology=True, chapter_count=INITIAL_CHAPTER_COUNT):
    if isinstance(chapter_count, bool) or not isinstance(chapter_count, int) or chapter_count < INITIAL_CHAPTER_COUNT:
        raise ValueError("opening_chapter_window_invalid")
    world = build_world_build_graph(project)
    specs = dict(world.specs)

    def add(task_id, title, dependencies=(), *, kind="model", instructions="", tokens=6000):
        model = output_model(task_id)
        fields = tuple(model.model_fields) if model else (task_id,)
        specs[task_id] = _task(
            task_id, title, dependencies=tuple(dependencies),
            reads=tuple(path for dep in dependencies for path in specs[dep].task.owns),
            owns=(f"build.opening.{task_id}",), kind=kind,
            validator_id=f"opening.{task_id}", output_fields=fields,
            output_schema=model.model_json_schema() if model else {},
            instructions=instructions, max_tokens=tokens,
        )

    add("opening_input", "作者开局输入", kind="imported")
    add("story_core", "故事核心", ("opening_input",), instructions=(
        "完整定义故事承诺、主角目标、核心冲突、失败代价和结局方向。作者明确提出的卷章目标和首章要求保留在 reader_promise 中。"
    ), tokens=4000)
    add("character_seeds", "角色种子", ("story_core",), instructions=(
        "生成4至6名具名角色，包含主角、阶段反派、长期反派和配角。"
        "每人的 immediate_goal 写近期行动，motivation 写行动原因，禁止重复或填待查。"
        "每人的 relationship_notes 至少一条连接本名单中另一人的具体关系，写清历史、态度与共同利益或冲突。"
    ))
    root = specs["world_input"]
    specs["world_input"] = replace(root, kind="deterministic", task=replace(
        root.task, dependencies=("opening_input", "story_core", "character_seeds"),
        reads=("build.opening.opening_input", "build.opening.story_core", "build.opening.character_seeds"),
        context_policy={**root.task.context_policy, **({"opening_topology": {
            "plugin_id": world.plugin_id, "power_progression_mode": world.power_progression_mode,
        }} if bind_topology else {})},
    ))
    add("detailed_characters", "详细角色", ("character_seeds", *world.definition.ordered_task_ids), instructions=(
        "保留角色种子的原名、分类和有依据的关系。为每人补足身份、经历、生活、动机、行为和声音。"
        "核心和开篇主要角色需要完整卡片。填写来历 origin、职业 occupation、短期目标、失败代价和两句独立的示例台词。"
        "所有人物至少有一条指向名单内另一人的具体关系。动机解释为什么，短期目标写要做什么。"
    ), tokens=14000)
    add("relationships", "角色关系", ("detailed_characters",), instructions="只在已提交角色之间定义关系。source和target使用角色姓名，禁止自环，id唯一。")
    add("longform_story_engine", "长篇故事引擎", ("story_core", "detailed_characters", "relationships", "story_engine_compat"), instructions="以既有世界约束和人物关系建立可持续的冲突循环、升级与最终兑现。")
    add("book_outline", "全书大纲", ("story_core", "longform_story_engine"), instructions=(
        f"{OUTLINE_EVENT_GUIDANCE}"
        "填写故事、主题、前后台故事、目标、结局画面、主角目标、冲突、成长和结局方向。"
        f"整体至少覆盖最初{CHAPTER_COUNT}章。明确填写核心完结章 core_ending_chapter、"
        "扩展上限 extension_ceiling_chapter、预计章数 planned_length 和分卷数 planned_arc_count。"
        "预计章数介于核心完结章和扩展上限之间。每个非终卷至少50章，按故事体量定卷数。遵守故事核心记录的作者卷章目标。"
    ))
    add("volume_plan", "分卷规划", ("book_outline", "detailed_characters", "longform_story_engine"), instructions=(
        f"{OUTLINE_EVENT_GUIDANCE}"
        "从第1章连续覆盖全书，各卷期望数量与总纲一致，终卷停在核心完结章。除终卷外每卷至少50章。"
        "填写情绪曲线、钩子、不可逆变化、恰好三个关键结果、长期反派痕迹和覆盖区间的剧情节点。"
        "首卷的 stage_antagonist 只填已登记的阶段反派原名，人物作用写在冲突字段中。"
    ), tokens=10000)
    add("event_chains", "事件链", ("volume_plan", "relationships"), instructions=(
        f"{OUTLINE_EVENT_GUIDANCE}为每卷给出约每15章一个story node，完整覆盖分卷区间。"
        "每个节点写清谁想办什么事、哪里受阻、哪件事改变了局面、接下来谁会做什么。"
    ), tokens=10000)
    previous = None
    for number in range(1, chapter_count + 1):
        task_id = f"chapter_outline_{number}"
        deps = ("book_outline", "volume_plan", "event_chains", "detailed_characters", "relationships")
        if previous:
            deps += (previous,)
        add(task_id, f"第{number}章细纲", deps, instructions=(
            f"{OUTLINE_EVENT_GUIDANCE}"
            f"只输出第{number}章并承接上章结果。写明具体目标、障碍、行动、转折、兑现、结尾钩子，并填写 payoff_contract 和 chapter_sop。"
            "cast 只填在本章登场且有角色卡的人物原名。匿名路人、录音和转述可在行动中描述。"
        ), tokens=5000)
        previous = task_id
    add("outline_execution_contract", "章节执行契约", (
        "story_core", "book_outline", "volume_plan", "event_chains", "detailed_characters",
        *(f"chapter_outline_{n}" for n in range(1, chapter_count + 1)),
    ), kind="deterministic")
    definition = BuildGraphDefinition(graph_id=world.definition.graph_id, tasks=tuple(spec.task for spec in specs.values()))
    return replace(world, definition=definition, specs=specs)
