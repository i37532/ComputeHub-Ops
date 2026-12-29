"""Use the two sibling projects directly. No installations or global config changes."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
import http.client
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
for env, default in (("HARNESS_ROOT", "AIandAgent"), ("HARBOR_ROOT", "AgentHarbor")):
    folder = Path(os.getenv(env, str(BASE.parent / default)))
    if folder.is_dir():
        sys.path.insert(0, str(folder))

from glm_harness import (AgentHarness, HarnessConfig, ToolRegistry, ScriptedScenarioProvider,
                         LLMResponse, ToolCallItem)
from agentharbor.llm import chat
from agentharbor.evolution import gate

TOOLS = {
    "order": "Read the ticket's order from the order repository. 404 does not prove failure.",
    "stock": "Reconcile the package's stock and order counts. Shared across tenants.",
    "delivery": "Read message acknowledgment, ageSec, package pending count and sampleAgeSec.",
    "compensation": "Check for an outstanding ORDER_PERSIST record for this order only.",
    "warmup": "Read the amount loaded and database stock at the last stock initialization."
}
TITLES = dict(CONFIRMED="订单已确认", IN_FLIGHT="正常处理中", DELIVERY_DELAY="投递积压",
              PERSIST_FAILED="落库失败", WARMUP_DRIFT="预热库存偏差", UNKNOWN="证据不足")
ADVICE = {
    "CONFIRMED": "目标订单已落库。若有包级差额，单独核对其他在途订单。",
    "IN_FLIGHT": "仍在约定等待期内，按订单号复查，避免重复提交。",
    "DELIVERY_DELAY": "检查消费者进度与队列积压，确认原消息状态后再处理。",
    "PERSIST_FAILED": "核对该订单的补偿记录和数据库状态，交由负责人审批。",
    "WARMUP_DRIFT": "核验预热时快照与后续订单。不要直接覆盖库存。",
    "UNKNOWN": "暂不判断成功或失败，补采同一订单的投递、补偿或预热记录。"
}

def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Ticket:
    """Scope is bound outside the model. No arbitrary SQL, shell, URL or order argument."""
    def __init__(self, row):
        self.row = row
        self.events = []
        self.observed = {}

    def fetch(self, name):
        return self.row.get(name) or {"unavailable": True}

    def registry(self):
        registry = ToolRegistry()

        def bind(name):
            def read() -> str:
                stamp = time.time_ns()
                start = time.monotonic_ns()
                data = self.fetch(name)
                self.observed[name] = data
                self.events.append({"n": len(self.events) + 1, "tool": name, "data": data,
                                    "unix_ns": stamp, "duration_us": max(1, (time.monotonic_ns() - start) // 1000)})
                return encode(data)
            return read
        for name, desc in TOOLS.items():
            registry.register(bind(name), name=name, description=desc, read_only=True, idempotent=True)
        return registry


class LocalQuota(Ticket):
    """GET-only adapter for an existing ComputeHub service listening on loopback."""
    def __init__(self, port: int, package: int, order: str):
        if not 0 < port < 65536 or package < 1 or not re.fullmatch(r"CH-\d+-[A-Za-z0-9]+", order):
            raise ValueError("Expected local port, positive package ID and a CH-<package>-<id> order")
        if order.split("-")[1] != str(package):
            raise ValueError("Order/package mismatch")
        super().__init__({"orderNo": order, "packageId": package})
        self.port = port

    def fetch(self, name):
        if name not in ("order", "stock"):
            return {"unavailable": True}
        pid, no = self.row["packageId"], self.row["orderNo"]
        endpoint = f"orders/{no}" if name == "order" else f"reconcile/{pid}"
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            c.request("GET", "/api/quota/" + endpoint)
            response = c.getresponse()
            if name == "order" and response.status == 404:
                return {"http": 404, "status": "NOT_FOUND"}
            if response.status != 200:
                return {"unavailable": True}
            obj = json.loads(response.read(65536))
            if not isinstance(obj, dict) or obj.get("packageId") != pid:
                return {"unavailable": True}
            if name == "order":
                if obj.get("orderNo") != no or obj.get("status") not in {"CONFIRMED","QUEUED","CANCELLED"}:
                    return {"unavailable": True}
                return {"http": 200, "status": obj["status"]}
            keys = ("redisStock", "dbAvailableStock", "orderCount", "distinctTenants")
            if not all(type(obj.get(k)) is int and obj[k] >= 0 for k in keys):
                return {"unavailable": True}
            return {k: obj[k] for k in keys}
        except (ValueError, OSError, http.client.HTTPException):
            return {"unavailable": True}
        finally:
            c.close()


class Compatible:
    """Only selected explicitly by the model CLI; never part of the default demo."""
    def __init__(self, url, model):
        self.model = model
        self.settings = dict(base_url=url, api_key=os.getenv("COMPUTEHUB_MODEL_KEY", ""),
                             temperature=0, timeout=45)

    async def generate(self, messages, tools, step_idx=1):
        # Strip the harness's local workspace path from the outgoing system prompt.
        messages = [dict(m) for m in messages]
        messages[0]["content"] = messages[0]["content"].split("[QUOTA TASK]")[-1]
        data = await asyncio.to_thread(chat, messages=messages, tools=tools,
                                       model=self.model, settings=self.settings)
        msg = data["choices"][0]["message"]
        calls = []
        for i, c in enumerate(msg.get("tool_calls") or []):
            fn = c["function"]
            args = fn.get("arguments") or "{}"
            calls.append(ToolCallItem(c.get("id") or f"c{step_idx}_{i}", fn["name"],
                                      args if isinstance(args, str) else encode(args)))
        usage = data.get("usage") or {}
        return LLMResponse(msg.get("content") or "", calls, usage.get("prompt_tokens") or 0,
                           usage.get("completion_tokens") or 0, self.model)
