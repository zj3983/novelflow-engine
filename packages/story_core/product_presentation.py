"""Author-facing descriptions. Engineering records never cross this boundary."""
from __future__ import annotations

from copy import deepcopy
import re


STATES = {
    "pending": ("尚未开始", "neutral", "准备好后，可以让 AI 完善这一部分。"),
    "ready": ("可以继续", "neutral", "所需内容已准备好，可以继续创作。"),
    "running": ("正在创作", "neutral", "正在处理，请等待完成。"),
    "completed": ("已完成", "success", "这一部分已完成，可以查看或继续。"),
    "waiting": ("等待前置任务", "neutral", "相关内容完成后，这一部分会继续。"),
    "stale": ("需要更新", "warning", "上游设定已修改，需要重新生成这一部分。"),
    "blocked": ("需要先处理", "danger", "请先完成或修改前面的相关内容。"),
    "validation_failed": ("设定还不完整", "danger", "这一部分需要补充，才能继续创作。"),
    "review_required": ("请检查内容", "warning", "请阅读这一部分，并处理需要修改的地方。"),
    "failed": ("本次未完成", "danger", "这次创作未能完成，请处理问题后重试。"),
}


def status(state, message=None):
    label, tone, default = STATES.get(state, ("请检查内容", "warning", "请检查当前内容后继续。"))
    return {"label": label, "tone": tone, "message": message or default}


def problem(value):
    """Translate known errors; never echo exception text or unknown model output."""
    text = str(value or "")
    pairs = (
        (("synopsis_invalid",), "简介需要填写正文和 4–8 个不重复标签。", "每个标签不超过 32 字；未通过校验的内容不会保存。"),
        (("generation_interrupted",), "上次创作已中断，已保存的内容仍然保留。", "请重新发起当前创作；不会自动调用模型。"),
        (("plan_acceptance_required", "plan_not_accepted", "plan_changed"), "当前规划尚未采纳，或采纳后又有修改。", "到全书规划查看最新内容并采纳，再继续写作。"),
        (("pending_candidate", "candidate_pending_confirmation"), "这一章已有等待处理的候选。", "先阅读、修改或确认当前候选。"),
        (("author_requirements_invalid", "author_future_intent_invalid", "author_constraint_too_long"), "填写的创作要求过多或过长。", "请精简后重新保存；当前编辑内容仍在。"),
        (("opening_direction_generation_failed",), "这次故事方向尚未准备好。", "查看模型设置后，重新准备故事方向。"),
        (("chapter.length", "length_failed"), "这章篇幅与设定的目标差距较大。", "按本章目标补充或精简正文，再重新检查。"),
        (("chapter.hook_not_landed",), "章末还没有落实规划中的悬念。", "调整结尾，并重新检查。"),
        (("candidate_review_required",), "这份改稿尚未检查。", "点击重新检查，通过后再确认正文。"),
        (("candidate_review_unavailable",), "这次检查未能完成，改稿已保留。", "检查模型设置后，重新检查当前稿件。"),
        (("candidate_review_planning_missing",), "这份旧候选缺少重新检查所需的章节安排。", "请保留需要的文字，丢弃旧候选后重新生成。"),
        (("candidate_body_invalid",), "正文不能为空或过长。", "请检查输入的章节正文。"),
        (("candidate_guidance_required",), "请填写本次修改要求。", "说明希望修改的情节或表达，再让 AI 修改。"),
        (("stages.missing_change", "missing_change"), "修炼阶段缺少升级条件。", "补充各阶段的升级条件，或让 AI 修复。"),
        (("stages.missing_name",), "修炼阶段缺少名称。", "为各个阶段补充名称。"),
        (("canon.hard_blocker", "hard_block", "quality_failed", "review_result_blocked"), "正文与已确认的故事事实存在冲突。", "请先修改或重新生成候选，再进行确认。"),
        (("model.preflight", "model_preflight", "model_request", "unsupported", "capability", "context_window", "budget"), "当前模型暂时不能完成这项创作。", "请到模型设置中检查该模型的限额。"),
        (("revision", "source_conflict", "source_changed", "project_world_changed", "state_mismatch"), "相关内容已经修改，请重新查看后再操作。", "刷新页面，确认最新内容后再继续。"),
        (("foreshadowing_version_conflict", "relationship_graph_conflict"), "相关故事设定已被修改。", "刷新页面后确认最新关系或伏笔，再重新保存。"),
        (("character_profile_revision_conflict",), "人物设定已被修改。", "刷新人物卡片后确认最新设定，再重新保存。"),
        (("invalid_character_profile", "character_name_immutable"), "人物设定格式不正确。", "检查姓名、年龄、列表和文字长度后重试。"),
        (("world_section_revision_conflict",), "世界设定已被修改。", "刷新当前分组后确认最新内容，再重新保存。"),
        (("confirmed_world_fact_read_only",), "已确认的故事事实不能在这里修改。", "只编辑作者设定；已发生事实保留在对应章节记录中。"),
        (("invalid_world_section", "world_catalog_create_requires_structured_fields"), "世界设定条目格式不正确。", "检查标题和描述后重试；装备与怪物新增需要完整图鉴信息。"),
        (("foreshadowing",), "伏笔信息还不完整，或引用章节已经变化。", "检查伏笔状态和章节来源后重新保存。"),
        (("relationship_origin_immutable",), "已有关系的来源或历史为只读。", "关系创建时记录的原始依据不会被后续状态修改覆盖。"),
        (("relationship",), "人物关系包含无效人物或不完整信息。", "只连接本书已有角色，并检查关系描述后重试。"),
        (("invalid_novel_type", "invalid_writing_style"), "所选作品类型或文风不可用。", "刷新可选项后重新选择。"),
        (("confirmed_relationship_cannot_be_removed",), "这条关系已有正文记录，不能直接删除。", "保留已确认的关系记录，只修改未来关系状态。"),
        (("skill_selection_pack_unavailable", "skill_selection_module_unavailable", "invalid_skill_selection"), "所选写作能力已不可用。", "刷新能力列表并重新选择本书使用的包和模块。"),
        (("skill_selection_pack_module_mismatch",), "写作能力包与已选模块不一致。", "请刷新能力列表，并仅保存实际勾选的模块。"),
        (("global_prompt_confirmation_required", "prompt_template_restore_confirmation_required"), "这个操作会影响模板设置。", "阅读影响范围后明确确认，再执行操作。"),
        (("prompt_template_content_too_long", "prompt_template_lock_failed"), "模板内容无法保存。", "检查模板长度后重试；当前内容仍未修改。"),
        (("dissection_candidate_changed",), "待确认候选已经变化，旧体检报告不能用于这份稿件。", "刷新候选后重新体检，再决定是否使用报告建议。"),
        (("dissection_source_changed",), "所选章节内容已经变化，体检报告尚未生成。", "刷新章节正文后重新发起体检。"),
        (("planning_consumed_content_locked",), "这部分规划已经用于已确认正文，不能直接覆盖。", "只调整尚未采用的章节安排。"),
        (("planning_patch_invalid",), "规划内容格式不完整，尚未保存。", "检查标题、段落和后续章节安排后重试。"),
        (("opening_build_use_workbench",), "这份规划已纳入故事准备流程，当前页不能直接改写分卷和章节安排。", "到故事准备工具更新相关内容后，再重新生成规划。"),
        (("consumed", "locked", "frozen"), "这部分内容已被正文使用，暂时不能直接修改。", "请保留已确认的故事内容，继续当前可用的创作步骤。"),
        (("outline_required", "volume_detail", "not_ready", "chapter_not_planned"), "下一章的规划尚未准备好。", "请先完成本卷规划，再生成正文。"),
        (("in_progress", "running"), "已有创作正在进行。", "请等待当前创作完成。"),
        (("invalid_power_system", "missing_sections"), "力量成长设定还不完整。", "请补充成长规则，或让 AI 修复。"),
    )
    for keys, message, suggestion in pairs:
        if any(key in text for key in keys):
            return {"message": message, "suggestion": suggestion, "tone": "danger"}
    return {"message": "这部分内容还需要检查。", "suggestion": "请补充相关设定，或让 AI 修复后重试。", "tone": "danger"}


def issues(records):
    result = []
    for record in records or []:
        item = problem(record.get("code") if isinstance(record, dict) else record)
        if isinstance(record, dict) and record.get("severity") == "warning":
            item = {**item, "tone": "warning"}
        if item not in result:
            result.append(item)
    return result


def build_issues(records):
    result = []
    for record in records or ():
        code = str(record.get("code") or "")
        if code.startswith("model.preflight_"):
            report = (record.get("details") or {}).get("preflight") or {}
            estimates = report.get("estimates") or {}
            guards = report.get("effective_preflight_guards") or {}
            reason = report.get("reason")
            required = estimates.get("required_input_tokens") or 0
            margin = estimates.get("safety_margin_tokens") or 0
            reserved = estimates.get("reserved_output_tokens") or 0
            if reason == "required_input_over_limit":
                limit = guards.get("input_token_limit") or guards.get("input_guard")
                item = {"message": f"必要输入加安全余量约 {required + margin:,} token，当前输入上限为 {limit:,}。"} if limit else {"message": "必要输入超过当前模型的输入上限。"}
            elif reason == "required_context_over_limit":
                limit = guards.get("context_window") or guards.get("context_guard")
                item = {"message": f"输入、输出预留和安全余量合计约 {required + margin + reserved:,} token，当前窗口为 {limit:,}。"} if limit else {"message": "请求超过当前模型的上下文窗口。"}
            else:
                item = problem(code)
            item.update(tone="danger", suggestion="检查模型配置中的输入和上下文限额，然后重试当前部分。")
        elif code in {
            "opening.seed_goals", "opening.seed_relationship", "opening.character_card", "opening.book_extent",
            "opening.volume_count", "opening.volume_antagonist", "opening.volume_content", "opening.chapter_cast",
        }:
            item = {"message": record["message"], "suggestion": "按提示修改已有内容，或从这个节点重试。", "tone": "danger"}
        elif (code.startswith("world.") and code.endswith(".missing")) or code == "opening.invalid":
            field = str(record.get("path") or "").rsplit(".", 1)[-1]
            label = LABELS.get(field)
            item = {
                "message": f"请检查「{label}」是否填写了具体内容。" if label else "这部分有必填内容缺失或格式不符。",
                "suggestion": "补齐已有内容，或按校验提示重试这个节点。",
                "tone": "danger",
            }
        else:
            item = problem(code)
        if record.get("severity") == "warning":
            item = {**item, "tone": "warning"}
        if item not in result:
            result.append(item)
    return result


LABELS = {
    "story_core": "故事核心", "world_model": "世界设定", "world_rules": "世界规则",
    "power_system": "成长体系", "power_system_spec": "成长体系", "stages": "修炼阶段",
    "change": "升级条件", "name": "名称", "title": "标题", "description": "说明",
    "summary": "概要", "label": "名称", "content": "内容", "rules": "规则",
    "core_rules": "基本规则", "attributes": "能力属性", "limitations": "限制",
    "cost": "代价", "costs": "代价", "requirements": "所需条件", "conditions": "条件",
    "protagonist": "主角", "characters": "人物", "character": "人物", "motivation": "动机",
    "goal": "目标", "conflict": "冲突", "main_conflict": "主要冲突", "hook": "悬念",
    "opening_hook": "开篇悬念", "theme": "主题", "premise": "故事前提", "setting": "背景",
    "chapter": "章节", "chapters": "章节", "chapter_number": "章节序号", "beats": "情节节点",
    "must_not_write": "禁止内容", "must_include": "必须包含的内容", "author_constraints": "创作要求",
    "world_economy": "经济与生活", "world_society": "社会关系", "world_history": "历史背景",
    "economy_rules": "经济与资源规则", "factions": "势力", "locations": "地点", "world_systems": "社会制度",
    "world_geography": "地理环境", "opening_input": "创作想法", "outline_execution_contract": "章节安排",
    "overall": "全书规划", "arcs": "分卷规划", "story": "故事", "start_chapter": "起始章节",
    "end_chapter": "结束章节", "planned_hook": "本章悬念", "next_focus": "后续方向",
    "core_ending_chapter": "核心完结章", "extension_ceiling_chapter": "扩展上限", "planned_length": "预计章数",
    "planned_arc_count": "预计分卷数", "stage_antagonist": "阶段反派", "cast": "出场人物", "relationship_notes": "人物关系",
    "consequences": "后果", "cause": "原因", "effect": "结果", "abilities": "能力",
    "logline": "故事主线", "protagonist_summary": "主角简介", "inciting_incident": "故事起因",
    "long_term_goal": "长远目标", "stakes": "面临的风险", "growth_arc": "成长方向",
    "ending": "最终走向", "ending_direction": "最终走向", "reader_promise": "故事看点",
    "identity": "身份", "location": "所在地", "desire": "愿望", "fear": "担忧",
    "personality": "性格", "appearance": "外貌", "background": "经历",
    "target_words": "目标字数", "chapter_target_words": "每章目标字数",
    "chapter_goal": "本章目标", "chapter_title": "章节名", "chapter_summary": "章节概要",
    "opening": "开场", "outcome": "结果", "turning_point": "转折",
    "required_facts": "必须遵守的事实", "hard_constraints": "作者硬要求",
}


def part_title(task_id, title):
    if task_id.startswith("chapter_outline_"):
        return f"第 {task_id.removeprefix('chapter_outline_')} 章规划"
    if task_id in LABELS:
        return LABELS[task_id]
    # Titles are definition-owned, but old definitions occasionally embed engine names.
    if re.search(r"[A-Za-z_]|契约|物化|诊断|校验|快照|引擎|兼容层", str(title)):
        return "故事内容"
    return str(title or "故事内容")


def editable_payload(payload, diagnostics):
    result = deepcopy(payload)
    codes = str([item.get("code") for item in diagnostics or []])

    def visit(value):
        if isinstance(value, dict):
            for stage in value.get("stages", []) if isinstance(value.get("stages"), list) else []:
                if isinstance(stage, dict):
                    if "missing_change" in codes:
                        stage.setdefault("change", "")
                    if "missing_name" in codes:
                        stage.setdefault("name", "")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(result)
    return result


def editable_fields(payload, key_for):
    """Flatten content into author fields; structural paths stay server-side."""
    fields, paths = [], {}

    def walk(value, path, labels):
        if isinstance(value, dict):
            for name, item in value.items():
                if name.startswith("_") or name in {"schema_version", "task_id", "artifact_revision", "graph_revision", "prompt_call_id", "provider", "protocol", "metadata", "status", "importance", "narrative_function", "role", "role_type", "source", "provenance", "diagnostics", "capabilities", "preflight"}:
                    continue
                # Only named author fields cross the product boundary. Unknown
                # containers can hold known prose fields; unknown scalars stay
                # unchanged in storage instead of becoming generic form inputs.
                if name not in LABELS and not isinstance(item, (dict, list)):
                    continue
                if name not in LABELS and isinstance(item, list) and not any(isinstance(x, (dict, list)) for x in item):
                    continue
                walk(item, path + [name], labels + ([LABELS[name]] if name in LABELS else []))
        elif isinstance(value, list):
            for i, item in enumerate(value):
                walk(item, path + [i], labels + [f"第 {i + 1} 项"])
        elif value is None or isinstance(value, (str, int, float, bool)):
            if isinstance(value, str) and re.fullmatch(r"[a-z]+(?:_[a-z0-9]+)+", value):
                return  # Internal identifiers remain untouched in the saved payload.
            key = key_for(path)
            paths[key] = (path, type(value))
            display = "是" if value is True else "否" if value is False else "" if value is None else str(value)
            fields.append({"key": key, "label": " · ".join(labels[-3:]) or "内容", "value": display,
                           "type": "number" if type(value) in (int, float) else "textarea"})

    walk(payload, [], [])
    return fields, paths


def apply_fields(payload, paths, values):
    if set(values) - set(paths):
        raise ValueError("revision_conflict")
    result = deepcopy(payload)
    for key, text in values.items():
        path, value_type = paths[key]
        value = text
        if value_type is bool:
            if text not in {"是", "否"}:
                raise ValueError("invalid_field")
            value = text == "是"
        elif value_type in (int, float):
            value = value_type(text)
        parent = result
        for part in path[:-1]:
            parent = parent[part]
        if path:
            parent[path[-1]] = value
    return result


def author_advice(quality, *, body=""):
    """Keep actual author advice, excluding diagnostic IDs and transport details."""
    review = quality.get("writing_review") or {}
    findings = [*(review.get("warnings") or []), *(review.get("blocking") or []),
                *((quality.get("review_result") or {}).get("issues") or [])]
    output = []
    forbidden = re.compile(r"artifact|revision|stale|validation_failed|provenance|preflight|canon|json|provider|protocol|authorization|api.?key|https?://|[a-z]+\.[a-z_]+|[A-Za-z0-9_-]{24}", re.I)
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        message = str(finding.get("message") or "").strip()
        if not message or len(message) > 1000 or not re.search(r"[\u4e00-\u9fff]", message) or forbidden.search(message):
            continue
        item = {"message": message, "suggestion": "结合正文与相关章节核对，再修改并重新检查。", "tone": "danger" if finding.get("blocking") else "warning"}
        quote = str(finding.get("quote") or "")
        if quote and len(quote) <= 500 and quote in body:
            item["quote"] = quote
        chapter = finding.get("evidence_chapter")
        if isinstance(chapter, int) and not isinstance(chapter, bool) and chapter > 0:
            item["chapter"] = chapter
        if item not in output:
            output.append(item)
    return output


def prompt_audit_result(result, *, binding_token=""):
    """Project a template check without exposing hashes, issue codes, or runtime details."""
    payload = result.model_dump() if hasattr(result, "model_dump") else result
    if not isinstance(payload, dict):
        return {"statusLabel": "需要重新检查", "summary": {}, "issues": [], "bindingToken": binding_token}
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    issues = []
    for severity, key in (("必须修改", "must_fix"), ("可考虑调整", "suggestions")):
        for item in payload.get(key, []) if isinstance(payload.get(key), list) else []:
            if not isinstance(item, dict):
                continue
            issues.append({
                "severityLabel": severity,
                "title": str(item.get("title") or "提示词检查发现一项内容"),
                "evidence": str(item.get("evidence") or ""),
                "location": str(item.get("location") or "模板正文"),
                "suggestion": str(item.get("suggestion") or "请复核模板内容。"),
                "estimatedReductionCharacters": item.get("estimated_reduction_characters", 0),
            })
    summary_view = {
        "characters": summary.get("characters", 0),
        "lines": summary.get("lines", 0),
        "estimatedRedundantCharacters": summary.get("estimated_redundant_characters", 0),
        "estimatedReductionPercent": summary.get("estimated_reduction_percent", 0),
        "sections": [
            {"title": str(section.get("title") or "内容片段"),
             "characters": section.get("characters", 0),
             "percent": section.get("percent", 0)}
            for section in summary.get("sections", []) if isinstance(section, dict)
        ],
    }
    return {
        "statusLabel": "需要修改" if payload.get("must_fix") else "检查完成",
        "summary": summary_view,
        "issues": issues,
        "bindingToken": binding_token,
    }


def book_dissection_result(report):
    """Keep report prose while omitting transport schema and machine mode fields."""
    if not isinstance(report, dict):
        return {"statusLabel": "没有可查看的报告", "sections": []}
    sections = []
    raw_sections = report.get("sections") if isinstance(report.get("sections"), dict) else {}
    for title, items in raw_sections.items():
        if not isinstance(title, str):
            continue
        paragraphs = [str(item).strip() for item in items if isinstance(item, str) and item.strip()] if isinstance(items, list) else []
        sections.append({"title": title, "items": paragraphs})
    return {
        "statusLabel": "体检完成" if report.get("mode") == "project" else "拆解完成",
        "chapterNumber": report.get("chapter_number") if isinstance(report.get("chapter_number"), int) else None,
        "chapterTitle": str(report.get("chapter_title") or ""),
        "sections": sections,
    }


def candidate_review(candidate, *, store=None):
    from packages.story_core.candidate_editing import assert_review_current, review_digest
    if candidate.review_binding:
        try:
            if store is not None:
                assert_review_current(store, candidate)
            elif (candidate.review_binding.get("state") != "checked"
                  or candidate.review_binding.get("result") != review_digest(candidate)):
                raise ValueError("candidate_review_required")
        except ValueError as exc:
            issue = problem(exc)
            return {"label": "需要重新检查", "tone": "warning", "message": issue["message"]}, [issue], True, False
    from packages.story_core.file_project_store import _assert_explicit_quality_blocking, _assert_auto_chapter_quality
    quality = deepcopy(candidate.quality_report or {})
    blocked = False
    try:
        _assert_explicit_quality_blocking(quality, operation=candidate.operation)
        _assert_explicit_quality_blocking(candidate.submission_payload.get("quality_report"), operation=candidate.operation)
        _assert_auto_chapter_quality(quality, operation=candidate.operation)
    except ValueError:
        blocked = True
    if blocked:
        findings = author_advice(quality, body=candidate.body)
        return {"label": "需要修改", "tone": "danger", "message": "正文还有必须处理的问题，暂时不能采用。"}, findings or [problem("canon.hard_blocker")], True, False
    review = quality.get("review_result") or quality.get("writing_review") or {}
    warning = bool(quality.get("ok") is False or review.get("status") in {"warning", "needs_revision"} or quality.get("quality_warning") or review.get("warnings") or review.get("issues"))
    if warning:
        return {"label": "请复核", "tone": "warning", "message": "正文有修改建议，请阅读后决定是否采用。"}, author_advice(quality, body=candidate.body) or [
            {"message": "这份候选仍有需要打磨的地方。", "suggestion": "请检查情节衔接和人物表现，再决定是否采用。", "tone": "warning"}
        ], False, True
    return {"label": "等待你确认", "tone": "success", "message": "请阅读正文。只有你确认后，才会加入正式章节。"}, [], False, False
