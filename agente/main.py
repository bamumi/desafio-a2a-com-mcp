"""Servidor JSON-RPC A2A 1.0 e host MCP HTTP sem callbacks."""
import asyncio
import copy
import json
import logging
import os
import re
from dataclasses import dataclass, field
from uuid import uuid4

import httpx2
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

VERSION = "2026-07-28"
MCP = os.getenv("MCP_URL", "http://127.0.0.1:7301/mcp")
PORT = int(os.getenv("A2A_PORT", "7300"))
A2A = os.getenv("A2A_PUBLIC_URL", f"http://127.0.0.1:{PORT}/a2a")
STATES = ("COMPLETED", "CANCELED", "FAILED")
PATTERN = re.compile(r"reservar sala=(\S+) inicio=(\S+) fim=(\S+) responsavel=(\S.*)")
TRACE = re.compile(r"00-(?!0{32})[0-9a-f]{32}-(?!0{16})[0-9a-f]{16}-[0-9a-f]{2}")
LOG = logging.getLogger("ponte.a2a")


class RPCError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def uid(prefix):
    return f"{prefix}-{uuid4().hex}"


async def mcp(client, method, trace, **params):
    meta = {
        "io.modelcontextprotocol/protocolVersion": VERSION,
        "io.modelcontextprotocol/clientCapabilities": {"elicitation": {"form": {}}},
        "io.modelcontextprotocol/clientInfo": {"name": "agente-central-de-salas", "version": "1.0.0"},
        "traceparent": trace,
    }
    headers = {"MCP-Protocol-Version": VERSION, "Mcp-Method": method,
               "Accept": "application/json, text/event-stream"}
    if name := params.get("name") or params.get("uri"):
        headers["Mcp-Name"] = name
    id_ = uid("mcp")
    response = await client.post(MCP, headers=headers, json={
        "jsonrpc": "2.0", "id": id_, "method": method, "params": {**params, "_meta": meta}})
    body = response.json()
    if body.get("id") != id_ or "error" in body or "result" not in body:
        raise RPCError(-32603, "O servidor MCP recusou a chamada")
    return body["result"]


@dataclass
class Task:
    trace: str
    id: str = field(default_factory=lambda: uid("task"))
    context: str = field(default_factory=lambda: uid("ctx"))
    status: dict = field(default_factory=lambda: {"state": "TASK_STATE_SUBMITTED"})
    history: list = field(default_factory=list)
    artifacts: list = field(default_factory=list)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tool: str = ""
    version: str = ""
    args: dict = field(default_factory=dict)
    pending: tuple | None = None

    def set(self, state, text=None):
        self.status = {"state": f"TASK_STATE_{state}"}
        if text is not None:
            msg = {"messageId": uid("msg"), "role": "ROLE_AGENT", "parts": [{"text": text}],
                   "taskId": self.id, "contextId": self.context}
            self.status["message"] = msg
            self.history.append(msg)

    def view(self):
        return copy.deepcopy({"id": self.id, "contextId": self.context,
                              "status": self.status, "history": self.history,
                              "artifacts": self.artifacts})

    def apply(self, result):
        if result.get("resultType") == "input_required":
            (key, question), = result["inputRequests"].items()
            field = question["params"]["requestedSchema"]["properties"]["sala"]
            options = field["enum"] if "enum" in field else [field["const"]]
            self.pending = (key, result["requestState"], options)
            self.set("INPUT_REQUIRED", "alternativas: " + ", ".join(options))
            return
        self.pending = None
        if result.get("isError"):
            text = " ".join(p["text"] for p in result["content"] if p.get("type") == "text")
            self.set("FAILED", text)
            return
        data = result["structuredContent"]
        if data["reservado"] is False:
            self.set("CANCELED", data["motivo"])
            return
        artifact = {k: data[k] for k in ("reserva", "sala", "inicio", "fim", "responsavel")}
        artifact["politica"] = self.version
        self.artifacts.append({"artifactId": uid("art"), "name": "reserva",
                               "parts": [{"text": json.dumps(artifact, ensure_ascii=False)}]})
        self.set("COMPLETED", f"Reserva {data['reserva']} confirmada na {data['sala']}.")


TASKS = {}


async def send(params, trace):
    try:
        raw = params["message"]
        if raw["role"] != "ROLE_USER" or not isinstance(raw["messageId"], str):
            raise ValueError
        text = raw["parts"][0]["text"].strip()
        msg = {"messageId": raw["messageId"], "role": "ROLE_USER", "parts": [{"text": text}]}
        task_id = raw.get("taskId")
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as exc:
        raise RPCError(-32602, "Mensagem inválida") from exc

    if task_id is None:
        match = PATTERN.fullmatch(text)
        if not match:
            raise RPCError(-32602, "Use reservar sala=<id> inicio=<iso8601> fim=<iso8601> responsavel=<nome>")
        t = Task(trace)
        TASKS[t.id] = t
        t.args = dict(zip(("sala", "inicio", "fim", "responsavel"), match.groups()))
    else:
        t = TASKS.get(task_id)
        if t is None:
            raise RPCError(-32001, "Task não encontrada")
    async with t.lock:
        if t.status["state"] in {f"TASK_STATE_{s}" for s in STATES}:
            raise RPCError(-32602, "Task em estado terminal")
        t.history.append({**msg, "taskId": t.id, "contextId": t.context})
        try:
            async with httpx2.AsyncClient(trust_env=False, timeout=10.0) as client:
                if task_id is None:
                    t.set("WORKING")
                    listed = await mcp(client, "tools/list", t.trace)
                    t.tool = next(tool["name"] for tool in listed["tools"] if tool["name"] == "reservar_sala")
                    policy = await mcp(client, "resources/read", t.trace, uri="politica://uso")
                    t.version = policy["contents"][0]["text"].splitlines()[0].split(":", 1)[1].strip()
                    t.apply(await mcp(client, "tools/call", t.trace, name=t.tool, arguments=t.args))
                else:
                    if t.pending is None:
                        raise RPCError(-32602, "Task não aguarda resposta")
                    key, token, options = t.pending
                    choice = text.removeprefix("escolha=") if text.startswith("escolha=") else None
                    if choice != "recusar" and choice not in options:
                        t.set("INPUT_REQUIRED", "alternativas: " + ", ".join(options))
                        return t.view()
                    response = {"action": "decline"} if choice == "recusar" else {
                        "action": "accept", "content": {"sala": choice}}
                    t.set("WORKING")
                    t.apply(await mcp(client, "tools/call", t.trace, name=t.tool, arguments=t.args,
                                      requestState=token, inputResponses={key: response}))
        except (RPCError, httpx2.HTTPError, KeyError, ValueError, StopIteration):
            LOG.warning("Falha no MCP na Task %s", t.id)
            t.pending = None
            t.set("FAILED", "Não foi possível concluir a chamada MCP.")
        return t.view()


async def card(request):
    modes = ["text/plain"]
    return JSONResponse({
        "name": "Central de Salas", "description": "Reserva salas de reunião da Hill Valley Tech.",
        "version": "1.0.0", "supportedInterfaces": [
            {"url": A2A, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
        "capabilities": {"streaming": False, "pushNotifications": False, "extendedAgentCard": False},
        "defaultInputModes": modes, "defaultOutputModes": modes,
        "skills": [{"id": "reservar-sala", "name": "Reservar sala",
                    "description": "Reserva uma sala ou pede escolha entre alternativas.",
                    "tags": ["salas", "agenda"], "inputModes": modes, "outputModes": modes}],
    })


async def rpc(request):
    id_ = None
    try:
        try:
            body = await request.json()
        except ValueError as exc:
            raise RPCError(-32700, "JSON inválido") from exc
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or not isinstance(
                body.get("id"), (str, int)) or isinstance(body.get("id"), bool):
            raise RPCError(-32600, "Request inválido")
        id_ = body["id"]
        params = body.get("params", {})
        if not isinstance(params, dict):
            raise RPCError(-32602, "Parâmetros inválidos")
        if body.get("method") == "SendMessage":
            trace = request.headers.get("traceparent", "")
            if not TRACE.fullmatch(trace):
                trace = f"00-{uuid4().hex}-{uuid4().hex[:16]}-01"
            result = {"task": await send(params, trace)}
        elif body.get("method") == "GetTask":
            t = TASKS.get(params.get("id"))
            if t is None:
                raise RPCError(-32001, "Task não encontrada")
            result = t.view()
        else:
            raise RPCError(-32601, "Método inexistente")
        return JSONResponse({"jsonrpc": "2.0", "id": id_, "result": result})
    except (RPCError, TypeError) as exc:
        code, msg = (exc.code, str(exc)) if isinstance(exc, RPCError) else (-32602, "Parâmetros inválidos")
        return JSONResponse({"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": msg}})


app = Starlette(routes=[Route("/.well-known/agent-card.json", card),
                        Route("/a2a", rpc, methods=["POST"])])

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT)
