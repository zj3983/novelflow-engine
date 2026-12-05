# 网文写作工具如何区分发表平台

核查日期为 2026 年 12 月 2 日。依据公开源码和项目流程文档，追踪建书、保存、生成与审稿入口。下文的风格和篇幅偏好来自这些写作工具的配置。

## AI Webnovel Writing Platform

建书时独立存储 `targetPlatform` 和 `genre`，平台可提供默认体量。四站的模板分别设置首屏、章内节奏、人物重点、章末承接和避坑项。起点让规则异常引出长线问题，番茄先出危机并安排即时反馈，七猫把每章的小目标和回报写明，晋江让关系变化或新认知推进章节。 [建书持久化](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/app/api/projects/route.ts#L85-L134) [四站写作模板](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/lib/platforms/writingStyleTemplates.ts#L19-L90)

正文生成和审稿分别从项目所选的平台取配置。生成使用开头规则和具体写法，审稿结合已写正文使用平台审稿重点。另有一套章卡快评，通过字段、长度和平台大类关键词计分。番茄与七猫共用免费阅读类的评分信号，修改建议再细到各自的模板。 [正文调用](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/lib/ai/chapterDraftGeneration.ts#L51-L81) [审稿调用](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/lib/ai/chapterReviewGeneration.ts#L47-L80) [各站审稿重点与分类](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/lib/platforms/platformProfiles.ts#L34-L73) [章卡计分](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/lib/chapters/platformStyleScore.ts#L108-L186)

## Oh Story

按平台和频道区分读者偏好。它让七猫男频先沿用番茄男频的写法，再用近期样本校准。七猫女频另写情感拉扯和章末情绪重点。挑对标书时匹配平台、题材和作品类型。 [读者指南和对标口径](https://github.com/zenstory-ai/oh-story-claudecode/blob/7f2eb1c11d61bc23c2ded5d2ee6ebf00dccb2cdf/skills/story-setup/references/agent-references/genre-readers.md#L23-L74)

写到单章时，按本章基调取对标书里的情绪设计、节奏和少量参考片段。作者这次的要求、本书已定文风优先于对标材料，流派包进一步补充题材写法。 [参考材料选取](https://github.com/zenstory-ai/oh-story-claudecode/blob/7f2eb1c11d61bc23c2ded5d2ee6ebf00dccb2cdf/skills/story-setup/references/agent-references/benchmark-style-load.md#L18-L57) [正文流程与优先级](https://github.com/zenstory-ai/oh-story-claudecode/blob/7f2eb1c11d61bc23c2ded5d2ee6ebf00dccb2cdf/skills/story-long-write/references/flow-drafting.md#L23-L50)

## general-novel-skill

建书脚本分别接受 `--genre` 和 `--platform`，题材定位和读者契约各有文件，正文以本书的样板文风为准。其流程把平台用于章长、更新安排和开篇偏好，前三章写作再读该平台基线。章长参考值由项目提供，实际字数预算以该章通过确认的章意图为准。 [建书输入与产物](https://github.com/xiaoyuCR7/general-novel-skill/blob/659a74b3e07be3e29f3b96b36e944dff94306b6b/references/workflow/book-init.md#L10-L70) [初始化脚本](https://github.com/xiaoyuCR7/general-novel-skill/blob/659a74b3e07be3e29f3b96b36e944dff94306b6b/scripts/init_book.py#L61-L91) [章长与开篇基线](https://github.com/xiaoyuCR7/general-novel-skill/blob/659a74b3e07be3e29f3b96b36e944dff94306b6b/references/platforms/platform-guide.md#L7-L40) [写章流程](https://github.com/xiaoyuCR7/general-novel-skill/blob/659a74b3e07be3e29f3b96b36e944dff94306b6b/references/workflow/chapter-loop.md#L194-L210)

## InkOS

长篇建书中题材自由填，中文目标平台可选番茄、起点、飞卢和其他。题材和平台一起存进作品元数据与配置，基础设定和正文提示都读它们。正文采用共用写作协议，另读本书规则和文风指南。 [新建表单](https://github.com/Narcooo/inkos/blob/21bc2d2a9cde9cdbb31a40b970cd96229d35cf71/packages/studio/src/pages/BookCreate.tsx#L55-L124) [作品配置保存](https://github.com/Narcooo/inkos/blob/21bc2d2a9cde9cdbb31a40b970cd96229d35cf71/packages/core/src/pipeline/runner.ts#L318-L362) [基础设定提示](https://github.com/Narcooo/inkos/blob/21bc2d2a9cde9cdbb31a40b970cd96229d35cf71/packages/core/src/agents/architect.ts#L129-L142) [写作提示](https://github.com/Narcooo/inkos/blob/21bc2d2a9cde9cdbb31a40b970cd96229d35cf71/packages/core/src/agents/writer-prompts.ts#L6-L36)

共用的商业连载写法也具体到动作。首屏先给事件压力，第二章让读者看到主角怎样用手里的条件并承担结果，第三章把近期目标落在行动里。审稿指引要求结合平台、题材、受众、语调和作者要求判断，报告要能指出原文证据与可能的阅读影响。 [前三章写法](https://github.com/Narcooo/inkos/blob/21bc2d2a9cde9cdbb31a40b970cd96229d35cf71/packages/core/skills/inkos-long-writing/references/reader-contract-and-progression.md#L3-L17) [审稿工作流](https://github.com/Narcooo/inkos/blob/21bc2d2a9cde9cdbb31a40b970cd96229d35cf71/packages/core/skills/inkos-story-review/SKILL.md#L7-L18)

## Webnovel Writer

初始化收集题材、目标读者和平台。脚本把受众与平台保存为开书元信息，题材模板会写进世界观。润色按题材和章纲所处阶段调整，例如都市、直播、电竞加强信息反馈、人物反应与反制。 [开书采集](https://github.com/lingfengQAQ/webnovel-writer/blob/04e485d0d4d34524b83e219be5d0482557c53334/webnovel-writer/skills/webnovel-init/SKILL.md#L112-L116) [元信息保存](https://github.com/lingfengQAQ/webnovel-writer/blob/04e485d0d4d34524b83e219be5d0482557c53334/webnovel-writer/scripts/init_project.py#L310-L350) [题材模板](https://github.com/lingfengQAQ/webnovel-writer/blob/04e485d0d4d34524b83e219be5d0482557c53334/docs/guides/genres.md#L38-L55) [分题材润色](https://github.com/lingfengQAQ/webnovel-writer/blob/04e485d0d4d34524b83e219be5d0482557c53334/webnovel-writer/skills/webnovel-write/references/style-adapter.md#L41-L75)

市场定位资料把作品定位拆成三件事。先写这本书的题材和读者能持续得到什么，再写目标平台上的读者期待，最后写比同类作品多了什么。资料把已有平台画像标作历史样例，使用时要重新核验规则和榜单。 [资料时效](https://github.com/lingfengQAQ/webnovel-writer/blob/04e485d0d4d34524b83e219be5d0482557c53334/webnovel-writer/skills/webnovel-init/references/creativity/market-positioning.md#L1-L15) [定位和对标办法](https://github.com/lingfengQAQ/webnovel-writer/blob/04e485d0d4d34524b83e219be5d0482557c53334/webnovel-writer/skills/webnovel-init/references/creativity/market-positioning.md#L222-L277)

## Uni667 AI_NovelGenerator

番茄和七猫共用一份免费阅读画像，起点和 QQ 阅读共用一份男频画像，晋江对应女频仙侠画像。画像包含读者期待、章节要求、避坑、钩子偏好和诊断取向。写章提示同时接收该画像、目标读者、偏好的阅读方向和本书文风。 [画像映射与字段](https://github.com/Uni667/AI_NovelGenerator/blob/436a7757ab03daf4eb4a2bb975f96af8046eb345/novel_generator/commercial_profiles.py#L16-L55) [写章提示装配](https://github.com/Uni667/AI_NovelGenerator/blob/436a7757ab03daf4eb4a2bb975f96af8046eb345/novel_generator/chapter_pipeline/prompt_builder.py#L151-L169)

## 与 NovelFlow 的对照

NovelFlow 已经独立保存平台，建书页能切换同一情节的样例。平台指引分别进入开篇方向、规划、正文和简介。当前平台配置的阶段枚举覆盖这四处。 [建书页](../../apps/web/app/projects/new/page.tsx) [平台配置](../../packages/story_core/publication_platforms.py) [开篇方向](../../packages/story_core/opening_directions.py) [规划任务](../../packages/story_core/world_build/tasks.py) [正文提示](../../packages/story_core/agents/writer/prompt.py) [简介生成](../../packages/story_core/publishing_assets.py)

公开项目把平台差异落到了具体环节。Oh Story 在定位时匹配频道、题材和近期同类样本。AI Webnovel Writing Platform 为首屏、章内推进、章末和审稿分别设要求。general-novel-skill 建书时就将平台与预期章长、更新安排关联起来。 [分频道和找样本](https://github.com/zenstory-ai/oh-story-claudecode/blob/7f2eb1c11d61bc23c2ded5d2ee6ebf00dccb2cdf/skills/story-setup/references/agent-references/genre-readers.md#L23-L74) [节奏与兑现设计](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/lib/platforms/writingStyleTemplates.ts#L19-L90) [审稿取向](https://github.com/xihabaike-glitch/ai-webnovel-writing-platform/blob/3799dd41743332d864367f9f1f41c7c472e89937/src/lib/ai/buildChapterReviewPrompt.ts#L43-L68) [章长和排产](https://github.com/xiaoyuCR7/general-novel-skill/blob/659a74b3e07be3e29f3b96b36e944dff94306b6b/references/workflow/book-init.md#L10-L25)
