"""One parser for provider logging, harness verification and offline review."""
from dataclasses import dataclass
import json
import re
from .runtime import TITLES, TOOLS

# Keep the original business instructions unchanged. No per-ticket labels or examples.
CONTRACT = (
    "\n最终答案必须是单个 JSON 对象，不能加 Markdown 代码块、解释或其他字段。"
    "\ncause 必须原样填写以下六个英文代码之一，禁止写中文或句子："
    + "、".join(TITLES)
    + "。\nevidence 必须是实际查过的工具名组成的 JSON 数组，工具名只能是："
    + "、".join(TOOLS) + "。"
)
FENCE = re.compile(r"\x60{3}(?:json)?[ \t]*\r?\n(.+?)\r?\n[ \t]*\x60{3}", re.I | re.S)


@dataclass(frozen=True)
class Answer:
    encoding: str
    error: str | None = None
    cause: str | None = None
    evidence: tuple[str, ...] = ()


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def parse_answer(text, *, legacy=False):
    """No substring search, inferred enum, guessed citation, or fallback to UNKNOWN."""
    if not isinstance(text, str) or not text.strip():
        return Answer("invalid", "empty")
    block = None if legacy else FENCE.fullmatch(text.strip())
    encoding = "fenced_json" if block else "json"
    try:
        if legacy:
            obj = json.loads(text)
        else:
            obj = json.loads(block[1] if block else text, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return Answer("invalid", "invalid_json")
    if not isinstance(obj, dict) or "cause" not in obj:
        return Answer(encoding, "missing_cause")
    cause = obj["cause"]
    if not isinstance(cause, str) or cause not in TITLES:
        return Answer(encoding, "unknown_cause")
    evidence = obj.get("evidence")
    if not isinstance(evidence, list) or not all(isinstance(k, str) and k in TOOLS for k in evidence):
        return Answer(encoding, "invalid_evidence", cause)
    if not legacy and set(obj) != {"cause", "evidence"}:
        return Answer(encoding, "unexpected_fields", cause)
    return Answer(encoding, None, cause, tuple(evidence))
