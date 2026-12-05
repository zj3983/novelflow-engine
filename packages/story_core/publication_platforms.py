from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


PublicationPlatformId = Literal["fanqie", "qidian", "jjwxc", "qimao"]
ReaderChannelId = Literal["male", "female"]
PlatformWritingStage = Literal["opening", "planning", "prose", "synopsis"]

READER_CHANNEL_NAMES = {"male": "男频", "female": "女频"}
READER_CHANNEL_GUIDANCE = {
    "male": "把主要期待落到主角怎样解决眼前问题。写清他依据什么做选择，行动怎样改变了能力、处境或下一步的机会。",
    "female": "把主要期待落到人物自己想争取什么。写清两边各自的选择，以及选择怎样改变主角的处境、关系或决定权。",
}


@dataclass(frozen=True)
class PublicationPlatform:
    id: PublicationPlatformId
    name: str
    description: str
    example: str
    opening: str
    planning: str
    prose: str
    synopsis: str
    reader_focus: dict[ReaderChannelId, str]
    opening_chapters: tuple[str, str, str]

    def option(self) -> dict[str, object]:
        return {
            "id": self.id, "name": self.name, "description": self.description, "example": self.example,
            "reader_focus": self.reader_focus, "opening_chapters": list(self.opening_chapters),
        }


PUBLICATION_PLATFORMS = {
    platform.id: platform
    for platform in (
        PublicationPlatform(
            id="fanqie",
            name="番茄小说",
            description="开头摆出反常事件，接着让主角出手，尽快给读者看见第一个结果。",
            example="停运单刚贴上，林岚就把票根摊在柜台上。“你说空车，那这七张票是谁买的？”罗师傅翻到日期，叫住了准备收车的司机。",
            opening=(
                "用开场正在发生的一件反常事亮出本书看点。写清主角现在要做什么、打算先试哪一步，"
                "以及读者在开篇就能看到的一个结果。只交代看懂这个动作所需的背景。"
            ),
            planning=(
                "首章先安排主角面对麻烦并做出第一次有效尝试。把解释留到主角第一次碰到相关规则时。"
                "把开场提出的一个小问题在本章答掉，章末从这个结果带出已经规划的下一步。"
            ),
            prose=(
                "依照场景顺序，开场先写主角遇到的麻烦和紧接着做的动作。把必要背景放在第一次用到它的位置。"
                "本章约定的第一个结果一出来，就写清现场发生了什么变化，从这个变化接到下个问题。"
            ),
            synopsis="用一件反常的事开头，紧接着说主角当下要解决什么、会怎么出手。用一个具体结果让读者看见本书的看点。",
            reader_focus={
                "male": "尽早展示主角如何用已有的本领或筹码解一个眼前难题。让一次出手立刻带来可见的结果。",
                "female": "尽早写清主角在处境或关系里想拿回什么。用一次拒绝、行动或选择让结果改变对方的反应。",
            },
            opening_chapters=(
                "让读者在开场看见麻烦和主角的第一次应对。首章兑现一个小结果，章末留下这个结果引出的麻烦。",
                "接着首章的后果，让主角在变化了的条件下再出手。给读者看到这一次成了什么、付出什么或哪里行不通。",
                "安排一次足以证实开篇卖点的结果，让它改变接下来主角要做的事。章末把下一步写具体。",
            ),
        ),
        PublicationPlatform(
            id="qidian",
            name="起点中文网",
            description="给读者看主角怎样验证办法、在哪里受限，以及这次成果怎样帮到下一步。",
            example="林岚把零点前后的两本账摊开，请罗师傅随手挑一天。七张票根对上了。要保住以后的班次，她还得找到上个月的原表。",
            opening=(
                "给主角一个能在后续反复运用或改进的办法。用一次有效尝试展示它在什么条件下管用、在哪里会受限。"
                "写清这次成果怎样打开更长线的问题。成长可以来自本领、事业或认知。"
            ),
            planning=(
                "卷纲写清主角被哪条限制卡住，靠什么验证办法，最后获得哪项能力、资源或行动资格。"
                "让下一阶段能用得上这一阶段的结果。重要伏笔先以当时有用的细节出现，再在后续转折揭开它的另一层意义。"
            ),
            prose=(
                "关键判断先给读者一个能看懂的依据。写出主角怎样验证、从哪一步发现限制，"
                "再用新的行动机会或具体收获表现进展。书里已有的长线疑问，由现场的一处线索带出来。"
            ),
            synopsis="从主角眼前解不开的难题写起，交代他找到的办法及其限制，再让首次成果指向下一阶段的问题。",
            reader_focus={
                "male": "把判断、验证和本领增长接起来。让本次拿到的资源、知识或行动资格成为下一次行动的条件。",
                "female": "让阶段成长和人物选择一起发生。事业、技艺或认知每走一步，都写清它会怎样影响后续的合作、关系或自主决定。",
            },
            opening_chapters=(
                "用一场眼前的困局露出值得追下去的长线问题。给出主角判断局面时抓住的一条真实线索。",
                "安排主角亲手验证一种办法。用成败对照写清它的适用条件、代价和眼下能换来的进展。",
                "让前两章所得进入一个更明确的阶段目标。章末留下有证据支撑、值得主角继续追查的规则或限制。",
            ),
        ),
        PublicationPlatform(
            id="jjwxc",
            name="晋江文学城",
            description="让两个人各有打算，用一句话、一次退让或一个动作写出关系怎么变。",
            example="罗师傅把账本往回抽。林岚松了手。“您挑一天，我只找那天的票。”他看了她一会儿，把票柜钥匙推到了她面前。",
            opening=(
                "找出决定开局的两个人，分别写清他们想守住什么。让开篇里的一次选择、隐瞒或让步"
                "改变他们接下来愿不愿意开口、帮忙或信任彼此。按原题材安排感情线，无 CP 可用亲情、同盟或对手关系。"
            ),
            planning=(
                "在关键场景里写清谁知道什么、谁有顾虑、谁先改了决定。标明场景前后信任或立场的变化，"
                "下一场让这份变化影响人物是否开口、帮忙或站队。"
            ),
            prose=(
                "对话让每个人带着各自的目的开口。用一句没说完的话、一次收回的手或主动交出的东西，"
                "表现本章既定的态度变化。让另一人的实际回应落下这次转折。"
            ),
            synopsis="把两个人很难让步的分歧摆出来，点出主角必须做的选择，以及这个选择会改变哪段关系。沿用作品既定的感情线设定。",
            reader_focus={
                "male": "让一次任务、查证或交锋同时改变两个人的合作条件。用随后的拒绝、支持或站队展示关系变化。",
                "female": "让双方各带自己的目的和界限。写清主角作出的选择，以及这个选择怎样改变对方的行动。沿用既定的感情线或无 CP 安排。",
            },
            opening_chapters=(
                "让开局的关键人物各自带着一件想守住的事，借同一场事件露出立场差。留一个细节让读者看出两人的处境。",
                "承接上次碰撞，让一方的让步、隐瞒或选择改变另一方的回答。把态度写在说话方式或下一步行动里。",
                "让关系的变化带来实质后果，例如愿意合作、改口或公开站队。章末留一次有来由的选择或尚未说出口的问题。",
            ),
        ),
        PublicationPlatform(
            id="qimao",
            name="七猫中文网",
            description="先写清谁即将吃亏、会损失什么，再让主角扭转局面，写出谁受益。",
            example="母亲九点下工。夜车一撤，她和工友就得凑钱打车。林岚核清了票账。售票窗重新打开，母亲头一个把零钱递了进去。",
            opening=(
                "先把快要发生的损失落到人身上，写清谁会失去钱、机会、住处或眼前的退路。"
                "交代谁能改变局面、主角决定拿什么去争，第一次争取的结果会落到谁身上。"
            ),
            planning=(
                "安排一件迫近的损失，并写清由谁来决定。主角的行动要给对方一个改变决定的具体理由。"
                "把已有的反转落到可观察的结果上，例如钱退给了谁、谁拿回了资格、哪件事终于能办成。"
            ),
            prose=(
                "开场用期限、开销或会受影响的人写实压力。关键对话围绕谁能改哪项决定、改了会怎样来写。"
                "局面转过来以后，跟到一个当事人身上，写出那个人实际拿回了什么、接下来能做什么。"
            ),
            synopsis="先说清谁面临眼前损失，以及这个损失会带来什么。交代主角如何主动争取，把读者期待落在具体处境能怎样翻转。",
            reader_focus={
                "male": "写清损失和谁能改变决定。让主角拿出证据、能力或筹码，改变一项具体的资源、资格或处境。",
                "female": "把处境压力落到一段具体关系和一件真会失去的东西上。让主角主动争取，并写出当事人经历回报后的反应。",
            },
            opening_chapters=(
                "交代谁即将失去什么、谁有权决定。给主角一个立刻能争取的小目标，并写清第一次争取的结果。",
                "延续已有压力，把主角手里的筹码放进一次具体交涉。让对方为何改口、拒绝或加条件有明确根据。",
                "把已铺好的回报写到受影响的人身上，让读者看见实际损失或处境怎样变了。章末交代下一件还需要保住的事。",
            ),
        ),
    )
}


def publication_platform_context(
    platform_id: PublicationPlatformId | None,
    stage: PlatformWritingStage,
    *,
    reader_channel_id: ReaderChannelId | None = None,
    chapter_number: int | None = None,
) -> dict[str, str] | None:
    if platform_id is None and reader_channel_id is None:
        return None
    context: dict[str, str] = {}
    if platform_id is not None:
        platform = PUBLICATION_PLATFORMS[platform_id]
        context.update(id=platform.id, name=platform.name, guidance=getattr(platform, stage))
        if stage == "planning" and chapter_number is None:
            context["opening_chapters"] = "\n".join(
                f"第{number}章：{focus}" for number, focus in enumerate(platform.opening_chapters, 1)
            )
        elif stage in {"planning", "prose"} and chapter_number is not None and 1 <= chapter_number <= 3:
            context["chapter_focus"] = platform.opening_chapters[chapter_number - 1]
    if reader_channel_id is not None:
        context["reader_channel"] = READER_CHANNEL_NAMES[reader_channel_id]
        context["reader_focus"] = (
            READER_CHANNEL_GUIDANCE[reader_channel_id]
            if platform_id is None else PUBLICATION_PLATFORMS[platform_id].reader_focus[reader_channel_id]
        )
    return context


def render_publication_guidance(context: dict[str, str]) -> str:
    lines = []
    for key, label in (("name", "目标发表平台"), ("reader_channel", "读者频道"),
                       ("guidance", "平台写法"), ("reader_focus", "该频道侧重"),
                       ("chapter_focus", "开篇本章任务")):
        if key in context:
            lines.append(f"{label}：{context[key]}")
    return "\n".join(lines)
