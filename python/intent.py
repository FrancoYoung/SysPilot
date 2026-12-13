import re
import unicodedata


OBJECTIVES = {
    "foreground": "优先降低前台延迟",
    "background": "优先提高后台吞吐量",
    "deadline": "优先减少定时任务超时",
    "balanced": "兼顾前台流畅与后台吞吐",
    "memory": "优先释放后台物理内存（降低内存优先级 + 修剪工作集）",
}
CLARIFICATION = "你想优先保障前台流畅、兼顾前后台（跨核隔离）、释放后台内存、提高后台吞吐，还是保障定时任务准时？"
CONSTRAINT_CLARIFICATION = "请把数值目标写成前台 P95 不超过多少毫秒、后台每秒至少完成多少任务，或定时任务最多超时几次。"
TERMS = {
    "foreground": re.compile(r"前台|界面|动画|交互|卡顿|流畅|p95|开会|共享屏幕|打游戏|直播|视频|别卡|不要卡"),
    "background": re.compile(r"后台|批处理|吞吐量|编译|构建|导出|渲染|下载|跑数据"),
    "deadline": re.compile(r"定时|保存|截止|超时|准时|按时"),
    "memory": re.compile(r"内存|爆内存|吃内存|占内存|释放内存|腾出内存|工作集|ram|rss|oom"),
}
BALANCED_HINTS = re.compile(r"兼顾|同时|两不误|别停|不要停|不停|别影响后台|不能饿死|保住后台|隔离|分核|迁核|开会|共享屏幕|打游戏|直播|别杀|不要杀|别把[^,，。]{0,10}杀")
CONSTRAINTS = {
    "max_periodic_misses": (
        "deadline", re.compile(r"(?:最多|不超过|不能超过|≤|<=)\s*(?:超时\s*)?(\d+)\s*次"),
    ),
    "max_foreground_p95_ms": (
        "foreground", re.compile(r"(?:不超过|不能超过|不得超过|控制在|至多|最多|≤|<=)\s*(\d+(?:\.\d+)?)\s*(?:毫秒|ms)"),
    ),
    "min_background_tasks_per_second": (
        "background", re.compile(r"(?:至少|不低于|不能低于|≥|>=)\s*(?:完成\s*)?(\d+(?:\.\d+)?)\s*个?任务"),
    ),
}
HARD_DEADLINE = re.compile(
    r"(?<!不是)(?<!不)(?:必须|务必|一定要|(?<!想)要)\s*(?:按时|准时|不超时)"
    r"|(?:不能|不得|不要|不允许)\s*(?:有|出现)?(?:任何|一次)?\s*超时|零超时"
)
TOLERANCE = re.compile(r"可以接受|可以慢|可慢|无所谓|不用管|不要管|不重要|可以牺牲|离开工位|挂机")
PRIORITY = re.compile(r"优先|最重要|第一位|全力")
UNSUPPORTED = re.compile(r"杀掉|杀死|终止|强制关闭|结束进程|关闭进程|暂停进程|卸载|删除|关机|重启")
NEGATED_UNSUPPORTED = re.compile(
    r"(?:别|不要|不用|不能|不得|勿|不希望|避免|不要把|别把|不能把)(?:把|将|去|直接)?[^,，。;；!！?\n]{0,12}(?:杀掉|杀死|终止|强制关闭|结束进程|关闭进程|暂停进程)"
)
NEGATED_PRIORITY = re.compile(
    r"(?:不要|不用|不必|不需要|无需|无须|别)(?:把|让|给)?(?:前台|后台|定时任务|保存)?优先"
    r"|(?:不要|不用|不必|不需要|无需|无须|别)(?:降低|下调|调低|提高|上调|调高|调整|改变|修改)[^,。;!?]{0,12}优先级"
)


def normalize(text):
    return unicodedata.normalize("NFKC", text).lower()


def unsupported_intent(text):
    text = normalize(text)
    cleaned = NEGATED_UNSUPPORTED.sub(" ", text)
    return bool(UNSUPPORTED.search(cleaned) or NEGATED_PRIORITY.search(text))


def extract_constraints(text):
    text = normalize(text)
    constraints = dict.fromkeys(CONSTRAINTS)
    for clause in re.finditer(r"[^,。;!?\n]+", text):
        value = clause.group()
        for key, (objective, pattern) in CONSTRAINTS.items():
            if not TERMS[objective].search(value):
                continue
            if objective == "background" and not re.search(r"每秒|[/／]\s*秒", value):
                continue
            numbers = []
            for match in pattern.finditer(value):
                number = int(match[1]) if objective == "deadline" else float(match[1])
                if not 0 <= number <= 1_000_000:
                    return None
                numbers.append(number)
            if numbers:
                previous = constraints[key]
                choose = max if objective == "background" else min
                constraints[key] = choose(numbers if previous is None else [previous, *numbers])
        if TERMS["deadline"].search(value) and HARD_DEADLINE.search(value) and not re.search(r"尽量|最好", value):
            constraints["max_periodic_misses"] = 0

    return constraints


def describe_intent(objective, constraints):
    checks = {}
    misses = constraints["max_periodic_misses"]
    p95 = constraints["max_foreground_p95_ms"]
    throughput = constraints["min_background_tasks_per_second"]
    if misses is not None:
        checks["deadline"] = "定时任务零超时" if misses == 0 else f"定时任务最多超时 {misses} 次"
    if p95 is not None:
        checks["foreground"] = f"前台 P95 不超过 {p95:g} 毫秒"
    if throughput is not None:
        checks["background"] = f"后台每秒至少完成 {throughput:g} 个任务"
    goal = f"优先验证{checks.pop(objective)}" if objective in checks else OBJECTIVES[objective]
    return {"summary": "，".join([goal, *checks.values()]), "objective": objective, "constraints": constraints}


def local_intent(text, constraints):
    text = normalize(text)
    active = set()
    priority = set()
    tolerated = set()
    for clause in re.split(r"[,，。;；!！?\n]", text):
        objectives = {objective for objective, terms in TERMS.items() if terms.search(clause)}
        if TOLERANCE.search(clause):
            tolerated.update(objectives)
            continue
        active.update(objectives)
        if PRIORITY.search(clause):
            priority.update(objectives)

    # Background mentioned only as the culprit ("后台别把界面卡住") should map to foreground
    if "foreground" in active and "background" in active and re.search(r"后台[^,，。]{0,8}(?:卡|慢|抢|影响|降|别把)", text):
        active.discard("background")

    # Recognize explicit memory optimization intent
    if "memory" in active and "foreground" not in active and "background" not in active:
        return describe_intent("memory", constraints)
    if "memory" in active and "memory" in priority:
        return describe_intent("memory", constraints)

    # Recognize realistic balanced / meeting / isolation intent (keep foreground smooth without starving background)
    if ("foreground" in active and BALANCED_HINTS.search(text)) or (
        "foreground" in active and "background" in active and "background" not in tolerated and not priority
    ):
        return describe_intent("balanced", constraints)

    if "memory" in active and "foreground" in active:
        return describe_intent("balanced", constraints)

    if "memory" in active:
        return describe_intent("memory", constraints)

    if constraints["max_periodic_misses"] is not None and len(active) > 1 and not priority:
        active.discard("deadline")
    choices = priority or active
    if len(choices) != 1:
        return None
    return describe_intent(choices.pop(), constraints)
