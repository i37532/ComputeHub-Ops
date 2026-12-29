from __future__ import annotations
import json
import tempfile
from pathlib import Path
from .runtime import (Ticket, AgentHarness, HarnessConfig, LLMResponse, ScriptedScenarioProvider,
                      ToolCallItem, encode, TITLES)
from .skills import next_probe, decide, supports

INSTRUCTIONS = """[QUOTA TASK]
调查一笔算力包抢领结果。工具只读且已绑定订单。先查 order 和 stock，不把 QUEUED、404 或包级库存差当成单笔结论。
已确认但缓存偏高要核对 warmup。查无订单要比对 delivery 与 compensation。
投递采样仅在 10 秒内有效。未确认、积压、无补偿，等待超过 30 秒为 DELIVERY_DELAY，否则 IN_FLIGHT。
已确认消费且对应落库补偿待处理为 PERSIST_FAILED。预热时初始值偏高且对账仍偏高为 WARMUP_DRIFT。
正常已落库为 CONFIRMED。证据缺失或互相冲突时选 UNKNOWN。禁止写入。
只输出 JSON，包括 cause 和 evidence。evidence 为你实际读取的工具名数组，必须包括 order 和 stock。
"""

def planner(rules, explore):
    """Deterministic offline control policy. It sees only prior tool outputs."""
    def step(messages, tools, i):
        obs = {m["name"]:json.loads(m["content"]) for m in messages if m["role"] == "tool"}
        probe = next_probe(obs, rules, explore)
        if probe:
            return LLMResponse("", [ToolCallItem(f"r{i}", probe, "{}")])
        return LLMResponse(encode({"cause":decide(obs, rules),"evidence":list(obs)}))
    return ScriptedScenarioProvider(step, model="offline-policy")


async def diagnose(ticket: Ticket, rules, *, explore=False, provider=None):
    model = provider or planner(rules, explore)
    with tempfile.TemporaryDirectory(prefix="quota-") as wd:
        cfg = HarnessConfig(workspace_root=Path(wd), model=model.model,
                            provider="mock" if provider is None else "openai_compat", api_key="",
                            max_steps=7, token_budget=12000, read_only=True, enable_memory=False,
                            guide_py_outline=False, skill_text=INSTRUCTIONS + "\n" + encode(rules))
        run = await AgentHarness(cfg, provider=model, registry=ticket.registry()).run(
            "页面提示抢领已提交，请核实这笔订单和库存是否一致。")
    cause, cites, valid = "UNKNOWN", [], False
    try:
        answer = json.loads(run.final_answer)
        raw = answer["cause"]
        cites = answer["evidence"]
        if (run.status == "COMPLETED" and isinstance(raw, str) and raw in TITLES
                and isinstance(cites, list) and all(isinstance(k,str) for k in cites)
                and supports(raw,ticket.observed,cites)):
            valid, cause = True, raw
    except (ValueError,TypeError,KeyError):
        pass
    return {"cause":cause,"verified":valid,"evidence":cites if valid else [],
            "status":run.status,"events":ticket.events,"steps":run.steps_used,"policy":model.model,
            "tokens":run.prompt_tokens + run.completion_tokens if provider else None}
