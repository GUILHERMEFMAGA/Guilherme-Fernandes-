"""Tool registry, argument validation and safe execution."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from core.cancel import CancelToken, Cancelled
from core.text import fold, truncate

log = logging.getLogger(__name__)


class ToolError(Exception):
    """Expected failure; the message is shown to the user and to the model."""


class RetryableError(ToolError):
    """Transient failure where nothing changed yet, so one automatic retry is safe."""


@dataclass
class ToolResult:
    ok: bool
    message: str
    data: dict | None = None
    untrusted: bool = False  # data came from files or the web
    denied: bool = False  # the user refused the confirmation
    skipped: bool = False
    confirmation: str | None = None  # "approved" | "denied" | None


@dataclass
class Prepared:
    """Output of a tool's safety/planning phase, computed before any confirmation."""

    args: dict
    confirm: str | None = None  # question the user must answer, if any
    spoken: str | None = None  # shorter version of the question for TTS


@dataclass
class Session:
    """State shared between tool calls."""

    console_mode: bool = False
    last_window: int | None = None  # last window opened/focused by the assistant
    turn_window: int | None = None  # same, but only for the current request


@dataclass
class ToolContext:
    config: Any
    desktop: Any
    paths: Any
    timers: Any
    cancel: CancelToken
    confirm: Callable[[str, str | None], bool]
    session: Session = field(default_factory=Session)
    tainted: bool = False  # untrusted content was read during this request


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[[dict, ToolContext], ToolResult]
    risk: str = "act"  # "read" | "act" | "destructive"
    prepare: Callable[[dict, ToolContext], Prepared] | None = None
    once: bool = False  # never repeat an identical successful call within a request


def schema(properties: dict | None = None, required: tuple[str, ...] = ()) -> dict:
    return {"type": "object", "properties": properties or {}, "required": list(required)}


def _coerce(name: str, value: Any, rule: dict) -> Any:
    """Accept harmless type slips from small models ("50" for 50); reject the rest."""
    kind = rule.get("type", "string")
    wrong = ValueError(f"o parâmetro '{name}' deve ser do tipo {kind}")
    if kind == "string":
        if isinstance(value, (bool, dict, list)):
            raise wrong
        value = str(value)
        if len(value) > rule.get("maxLength", 20_000):
            raise ValueError(f"o parâmetro '{name}' é grande demais")
    elif kind == "integer":
        if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*%?\s*", value):
            value = int(value.strip().rstrip("% "))
        elif isinstance(value, float) and value.is_integer():
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int):
            raise wrong
    elif kind == "number":
        if isinstance(value, str):
            try:
                value = float(value.strip().rstrip("% ").replace(",", "."))
            except ValueError:
                raise wrong from None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise wrong
    elif kind == "boolean":
        if isinstance(value, str):
            lowered = fold(value)
            if lowered in ("true", "sim", "yes", "1"):
                value = True
            elif lowered in ("false", "nao", "no", "0"):
                value = False
        if not isinstance(value, bool):
            raise wrong
    else:
        raise wrong

    if "enum" in rule:
        match = next((option for option in rule["enum"] if fold(str(option)) == fold(str(value))), None)
        if match is None:
            raise ValueError(f"'{name}' deve ser um destes: {', '.join(map(str, rule['enum']))}")
        value = match
    if "minimum" in rule and value < rule["minimum"]:
        raise ValueError(f"'{name}' não pode ser menor que {rule['minimum']}")
    if "maximum" in rule and value > rule["maximum"]:
        raise ValueError(f"'{name}' não pode ser maior que {rule['maximum']}")
    return value


def validate_arguments(parameters: dict, raw: Any) -> dict:
    """Return clean arguments or raise ``ValueError`` with a Portuguese explanation."""
    if raw is None or raw == "":
        raw = {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError("os argumentos não são um JSON válido") from None
    if not isinstance(raw, dict):
        raise ValueError("os argumentos devem ser um objeto JSON")
    properties = parameters.get("properties", {})
    required = parameters.get("required", [])
    unknown = [key for key in raw if key not in properties]
    if unknown:
        accepted = ", ".join(properties) or "nenhum"
        raise ValueError(f"parâmetro(s) desconhecido(s): {', '.join(unknown)}. Aceitos: {accepted}")
    clean: dict = {}
    for name, rule in properties.items():
        value = raw.get(name)
        if value is None or value == "":
            if name in required:
                raise ValueError(f"falta o parâmetro obrigatório '{name}'")
            if "default" in rule:
                clean[name] = rule["default"]
            continue
        clean[name] = _coerce(name, value, rule)
    return clean


def summarize_arguments(args: dict) -> str:
    return ", ".join(f"{key}={truncate(str(value), 60)!r}" for key, value in args.items()
                     if not key.startswith("_"))


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool name: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def schemas(self) -> list[dict]:
        return [
            {"type": "function",
             "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in self._tools.values()
        ]

    def check(self, name: str, raw_arguments: Any) -> tuple[dict | None, str | None]:
        """Validate a model tool call: ``(clean_args, None)`` or ``(None, error)``."""
        tool = self.get(name or "")
        if tool is None:
            return None, f"ferramenta desconhecida '{name}'. Use apenas: {', '.join(self.names())}."
        try:
            return validate_arguments(tool.parameters, raw_arguments), None
        except ValueError as exc:
            return None, f"argumentos inválidos para {name}: {exc}."

    def execute(self, name: str, args: dict, ctx: ToolContext) -> ToolResult:
        """Plan, confirm when needed, run (retrying transient errors once)."""
        tool = self._tools[name]
        confirmation: str | None = None
        try:
            ctx.cancel.raise_if_cancelled()
            prepared = tool.prepare(args, ctx) if tool.prepare else Prepared(args)
            question, spoken = prepared.confirm, prepared.spoken
            if question is None and ctx.tainted and tool.risk != "read":
                question = (f"Li um conteúdo externo (arquivo ou internet) neste pedido. "
                            f"Posso executar {name}({summarize_arguments(args)})?")
                spoken = "Li um conteúdo externo neste pedido. Posso executar essa ação?"
            if question is not None:
                if not ctx.confirm(question, spoken):
                    ctx.cancel.raise_if_cancelled()
                    return ToolResult(False, "O usuário não confirmou. Nada foi feito.", denied=True,
                                      confirmation="denied")
                confirmation = "approved"
            ctx.cancel.raise_if_cancelled()
            try:
                result = tool.run(prepared.args, ctx)
            except RetryableError as exc:
                log.info("Retrying %s once after: %s", name, exc)
                ctx.cancel.sleep(0.7)
                result = tool.run(prepared.args, ctx)
        except Cancelled:
            raise
        except ToolError as exc:
            result = ToolResult(False, str(exc))
        except Exception as exc:  # a broken tool must never crash the assistant
            log.exception("Tool %s crashed", name)
            result = ToolResult(False, f"Erro inesperado em {name}: {exc}")
        result.confirmation = confirmation
        return result
