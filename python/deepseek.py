import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


CONFIG = Path(__file__).resolve().parent.parent / ".env"
URL = "https://api.deepseek.com/chat/completions"
DEFAULT_MODEL = "deepseek-flash"
METRICS = (
    "phase", "foreground_p95_ms", "baseline_p95_ms", "background_tasks_per_second",
    "background_memory_mb", "periodic_tasks", "periodic_misses", "periodic_deadline_ms",
    "system_cpu_percent", "system_memory_percent", "logical_cpus", "busy_cores", "top_processes",
)


def _read_config():
    settings = {}
    try:
        for line in CONFIG.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip() in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"):
                settings[key.strip()] = value.strip().strip("\"'")
    except (FileNotFoundError, OSError, UnicodeError):
        pass
    api_key = os.getenv("DEEPSEEK_API_KEY", settings.get("DEEPSEEK_API_KEY", "")).strip()
    model = os.getenv("DEEPSEEK_MODEL", settings.get("DEEPSEEK_MODEL", "")).strip() or DEFAULT_MODEL
    return api_key, model


def ai_status_info():
    api_key, model = _read_config()
    return {"configured": bool(api_key), "model": model if api_key else None}


def request_json(instructions, data, max_tokens):
    api_key, model = _read_config()
    if not api_key:
        return None, "在项目 .env 填写 DEEPSEEK_API_KEY 后可使用 DeepSeek。"
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "max_tokens": max_tokens,
    }
    try:
        request = Request(URL, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
        })
        with urlopen(request, timeout=10) as response:
            message = json.load(response)["choices"][0]["message"]["content"]
        result = json.loads(message)
        if not isinstance(result, dict):
            return None, "DeepSeek 返回了无法解析的结果。"
        return result, None
    except HTTPError as error:
        return None, f"DeepSeek 请求失败（HTTP {error.code}）。"
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return None, "DeepSeek 暂不可用或返回了无法解析的结果。"


def recommend(goal, evidence, options):
    result, status = request_json(
        '你是 Windows 11 智能资源调度 Agent。根据实测指标选择最优调度策略。'
        '只选 allowed_actions 之一，返回 JSON {"action":"NO_OP","reason":"一句通俗中文说明，不要出现英文枚举名"}。'
        '观察模式请结合 top_processes 与系统负载给出具体可落地的建议。',
        {"goal": goal, "metrics": {key: evidence[key] for key in METRICS if key in evidence}, "allowed_actions": options},
        300,
    )
    if result is None:
        return None, status
    action, reason = result.get("action"), result.get("reason")
    if not isinstance(action, str) or action not in options or not isinstance(reason, str) or not reason.strip():
        return None, "DeepSeek 返回的策略超出本轮可用范围。"
    return (action, reason.strip()[:240]), None


def interpret_intent(text, evidence, options, constraints):
    return request_json(
        '你是 Windows 11 Agentic OS 智能资源调度顾问，负责把用户的日常体验诉求翻译为具体的操作系统调度策略。'
        '目标 objective 只能选：foreground（优先前台流畅）、background（优先后台吞吐）、deadline（优先定时任务准时）、'
        'balanced（兼顾前台流畅与后台进度，如开会/游戏时不想停后台，适合跨核隔离+EcoQoS）、'
        'memory（优先释放后台物理内存，如内存紧张/卡顿，适合降内存优先级+修剪工作集）。'
        '动作 action 必须从 allowed_actions 中选择，含义：'
        'DOWNGRADE_BACKGROUND=降低后台CPU优先级；'
        'MIGRATE_BACKGROUND_CORES=将后台迁至独立核心并开启Windows EcoQoS（兼顾前台与后台）；'
        'TRIM_BACKGROUND_MEMORY=降低后台内存优先级并修剪工作集释放物理内存；'
        'ISOLATE_AND_TRIM=组合策略（跨核隔离+EcoQoS+释放后台内存，最适合CPU和内存同时有压力的办公/会议场景）；'
        'PROTECT_DEADLINE=提高定时任务优先级；UPGRADE_BACKGROUND/RESTORE_BACKGROUND=提高或恢复后台优先级；NO_OP=观察或保持现状。'
        '在系统观察模式（phase=system）下，如果用户需求清晰，也应给出 objective 并结合 top_processes 给出具体的中文诊断建议与后续演练引导，不要在 reason 里出现 NO_OP 等内部英文枚举词。'
        '只有当需求严重模糊或超出本工具能力时，才设置 clarification 并把 objective 设为 null、action 设为 NO_OP。'
        '严格返回 JSON 对象 {"objective":"foreground","action":"NO_OP","reason":"1-2句自然中文解释，解释权衡","clarification":null}。',
        {
            "intent": text,
            "constraints": constraints,
            "metrics": {key: evidence[key] for key in METRICS if key in evidence},
            "allowed_actions": options,
        },
        420,
    )
