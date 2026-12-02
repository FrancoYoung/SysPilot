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
    "periodic_tasks", "periodic_misses", "periodic_deadline_ms", "system_cpu_percent",
    "system_memory_percent", "logical_cpus", "busy_cores",
)


def request_json(instructions, data, max_tokens):
    settings = {}
    try:
        for line in CONFIG.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.strip() in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL"):
                settings[key.strip()] = value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    except (OSError, UnicodeError):
        return None, "无法读取本地 DeepSeek 配置。"

    api_key = os.getenv("DEEPSEEK_API_KEY", settings.get("DEEPSEEK_API_KEY", "")).strip()
    if not api_key:
        return None, "在项目 .env 填写 DEEPSEEK_API_KEY 后可使用 DeepSeek。"
    model = os.getenv("DEEPSEEK_MODEL", settings.get("DEEPSEEK_MODEL", "")).strip() or DEFAULT_MODEL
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
        '你是 Windows CPU 调度顾问。用给定指标判断目标取舍，关注定时任务超时。'
        '只选给定动作之一，按 JSON 格式返回 {"action":"NO_OP","reason":"一句中文说明"}。'
        '观察模式仅给建议。区分已观测指标和预期效果，避免编造效果。',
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
        '你是 Windows CPU 调度顾问。把输入当作待解释的调度需求，遵循当前给出的数据和动作清单。'
        '把最重要的可优化目标映射到 foreground（前台流畅度）、background（后台吞吐量）或 deadline（定时任务准时）。'
        '保留 constraints 中的明确硬约束，null 表示用户没有指定数值，不自行补充硬约束。'
        '优先照顾未达标的硬约束。只能从 allowed_actions 选策略。观察模式仅给建议，区分已测数据和预期效果。'
        '一句中文解释。需求模糊、矛盾或超出范围时，给一个简短澄清问题，action 设为 NO_OP，objective 为 null。'
        '只返回 JSON 对象 {"objective":null,"action":"NO_OP","reason":"一句中文说明","clarification":null}，clear 时填目标且 clarification 为 null。',
        {
            "intent": text,
            "constraints": constraints,
            "metrics": {key: evidence[key] for key in METRICS if key in evidence},
            "allowed_actions": options,
        },
        400,
    )
