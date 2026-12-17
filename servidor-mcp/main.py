"""MCP Streamable HTTP, revisão 2026-07-28, com SDK oficial."""
import json
import logging
import os

import uvicorn
from mcp import types
from mcp.server import Server
from mcp.server.request_state import RequestStateBoundary, RequestStateSecurity
from mcp.shared.exceptions import MCPError
from starlette.middleware.base import BaseHTTPMiddleware

from salas import RegraDaSala, Salas

LOG = logging.getLogger("ponte.mcp")
STATE_KEY = "escolha_de_sala"
URI = "politica://uso"
DOMAIN = Salas()
STRING = {"type": "string", "minLength": 1}


def schema(*names):
    return {"type": "object", "properties": {n: STRING for n in names},
            "required": list(names), "additionalProperties": False}


SALAS_SCHEMA = {"type": "object", "required": ["salas"], "properties": {
    "salas": {"type": "array", "items": {"type": "object",
              "required": ["id", "nome", "capacidade", "recursos"], "properties": {
                  "id": STRING, "nome": STRING, "capacidade": {"type": "integer"},
                  "recursos": {"type": "array", "items": STRING}}}}}}
TOOLS = {
    "listar_salas": types.Tool(name="listar_salas", description="Lista as salas.",
                               input_schema=schema(), output_schema=SALAS_SCHEMA),
    "consultar_disponibilidade": types.Tool(
        name="consultar_disponibilidade", description="Consulta se o intervalo está livre.",
        input_schema=schema("sala", "inicio", "fim")),
    "reservar_sala": types.Tool(name="reservar_sala", description="Reserva uma sala.",
                               input_schema=schema("sala", "inicio", "fim", "responsavel")),
}
RESOURCE = types.Resource(uri=URI, name="politica-de-uso", mime_type="text/markdown")


def invalid(message):
    return MCPError(code=-32602, message=message)


def complete(data):
    return types.CallToolResult(content=[types.TextContent(
        type="text", text=json.dumps(data, ensure_ascii=False))], structured_content=data)


async def list_tools(ctx, params):
    return types.ListToolsResult(tools=list(TOOLS.values()))


async def list_resources(ctx, params):
    return types.ListResourcesResult(resources=[RESOURCE])


async def read_resource(ctx, params):
    if str(params.uri) != URI:
        raise invalid("Resource inexistente")
    return types.ReadResourceResult(contents=[types.TextResourceContents(
        uri=URI, mime_type="text/markdown", text=DOMAIN.politica)])


def pause(ctx, args, alternatives):
    meta = (ctx.params or {}).get("_meta", {})
    elicitation = meta.get("io.modelcontextprotocol/clientCapabilities", {}).get("elicitation") or {}
    if not isinstance(elicitation.get("form"), dict):
        raise MCPError(code=-32021, message="Elicitation form mode é obrigatória",
                       data={"requiredCapabilities": {"elicitation": {"form": {}}}})
    return types.InputRequiredResult(request_state=json.dumps(
        {"pedido": args, "alternativas": alternatives}), input_requests={
        STATE_KEY: types.ElicitRequest(params=types.ElicitRequestFormParams(
            mode="form", message="A sala está ocupada. Escolha uma alternativa.",
            requested_schema={"type": "object", "properties": {
                "sala": {"type": "string", "enum": alternatives}}, "required": ["sala"]}))})


def resume(params):
    state = json.loads(params.request_state)
    responses = params.input_responses or {}
    if set(responses) != {STATE_KEY} or not isinstance(responses[STATE_KEY], types.ElicitResult):
        raise invalid("Resposta à escolha inválida")
    response = responses[STATE_KEY]
    if response.action in ("decline", "cancel"):
        return complete({"reservado": False, "motivo": "Alternativas recusadas"})
    choice = (response.content or {}).get("sala")
    if response.action != "accept" or choice not in state["alternativas"]:
        raise invalid("Escolha fora das alternativas")
    args = {**state["pedido"], "sala": choice}
    result = DOMAIN.gravar(**args)
    if result is None:
        raise RegraDaSala("Sala alternativa nao esta mais disponivel")
    return complete(result)


async def call_tool(ctx, params):
    args = params.arguments or {}
    try:
        if params.name == "listar_salas":
            return complete({"salas": DOMAIN.salas})
        if params.name == "consultar_disponibilidade":
            ini, fim = DOMAIN.intervalo(**args)
            conflicts = DOMAIN.conflitos(args["sala"], ini, fim)
            return complete({"disponivel": not conflicts, "conflitos": conflicts})
        if params.name != "reservar_sala":
            raise invalid("Tool inexistente")
        if params.request_state is not None:
            return resume(params)
        if params.input_responses is not None:
            raise invalid("Resposta sem requestState")
        with DOMAIN.lock:
            result = DOMAIN.gravar(**args)
            if result:
                return complete(result)
            ini, fim = DOMAIN.intervalo(args["sala"], args["inicio"], args["fim"])
            alternatives = DOMAIN.alternativas(args["sala"], ini, fim)
            if not alternatives:
                raise RegraDaSala("Sem alternativas disponiveis no intervalo")
            return pause(ctx, args, alternatives)
    except ValueError as exc:
        return types.CallToolResult(is_error=True, content=[
            types.TextContent(type="text", text=str(exc))])


class WireLog(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        if request.method == "POST" and request.url.path == "/mcp":
            try:
                body = await request.json()
                meta = body["params"].get("_meta", {})
                LOG.info("method=%s id=%s traceparent=%s", json.dumps(body.get("method")),
                         json.dumps(body.get("id")), json.dumps(meta.get("traceparent")))
            except (KeyError, ValueError, TypeError, AttributeError):
                LOG.info("method=? id=? traceparent=? (envelope incompleto)")
        return await call_next(request)


def build_app():
    try:
        key = bytes.fromhex(os.environ.get("REQUEST_STATE_SECRET", ""))
    except ValueError:
        key = b""
    if len(key) < 32:
        raise SystemExit("REQUEST_STATE_SECRET deve conter ao menos 32 bytes aleatórios em hex.")
    server = Server("central-de-salas", version="1.0.0", on_list_tools=list_tools,
                    get_tool_input_schema=lambda n: TOOLS[n].input_schema if n in TOOLS else None,
                    on_call_tool=call_tool, on_list_resources=list_resources,
                    on_read_resource=read_resource)
    server.middleware.append(RequestStateBoundary(
        RequestStateSecurity(keys=[key], ttl=600), default_audience="central-de-salas"))
    app = server.streamable_http_app(json_response=True, stateless_http=True)
    app.add_middleware(WireLog)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    uvicorn.run(build_app(), host="127.0.0.1", port=int(os.getenv("MCP_PORT", "7301")))
