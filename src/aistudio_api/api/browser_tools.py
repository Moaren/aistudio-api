"""Adapt client function declarations to the Playground's text-only reply surface."""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass

from fastapi import HTTPException
from jsonschema import Draft202012Validator, SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable


def _schema(value: object) -> object:
    """Translate Gemini Schema types; property names and enum values are data."""
    if not isinstance(value, dict):
        return value
    result = dict(value)
    kind = result.get("type")
    if isinstance(kind, str):
        result["type"] = (
            [kind.lower(), "null"] if result.get("nullable") else kind.lower()
        )
    for key in ("properties", "$defs", "definitions", "patternProperties"):
        if isinstance(result.get(key), dict):
            result[key] = {name: _schema(child) for name, child in result[key].items()}
    for key in (
        "items",
        "additionalProperties",
        "not",
        "if",
        "then",
        "else",
        "contains",
    ):
        if isinstance(result.get(key), dict):
            result[key] = _schema(result[key])
    for key in ("anyOf", "oneOf", "allOf", "prefixItems"):
        if isinstance(result.get(key), list):
            result[key] = [_schema(child) for child in result[key]]
    return result


@dataclass
class BrowserFunctions:
    required: bool
    marker: str
    definitions: list[dict]
    validators: dict[str, Draft202012Validator]

    def prompt(self, transcript: str) -> str:
        choice = (
            "You must request at least one of the listed functions. Start directly with the JSON object."
            if self.required
            else f"Answer normally in plain text if no function is needed. To request functions, "
            f"start the reply with the exact prefix {self.marker} followed by the JSON object."
        )
        return (
            f"{choice}\nThe function request format is "
            '{"calls":[{"name":"FUNCTION_NAME","args":{}}]}. '
            "Use the actual declared names and arguments from the conversation. "
            "For a function request return only the protocol response, without Markdown, "
            "code fences or commentary. The client executes the calls and returns the results.\n"
            f"Available functions: {json.dumps(self.definitions, ensure_ascii=False)}\n\n"
            f"Conversation:\n{transcript}"
        )

    def parts(self, text: str) -> list[dict[str, object]]:
        data = text.strip()
        if not self.required:
            if not data.startswith(self.marker):
                raise HTTPException(502, "网页没有返回可识别的函数调用标记")
            data = data[len(self.marker) :].strip()
        lines = data.splitlines()
        if (
            len(lines) >= 3
            and lines[0].lower() in ("```", "```json")
            and lines[-1] == "```"
        ):
            data = "\n".join(lines[1:-1])
        try:
            packet = json.loads(data)
            # Reject non-finite numbers accepted by the Python decoder.
            json.dumps(packet, allow_nan=False)
        except (ValueError, RecursionError):
            raise HTTPException(502, "网页回复没有给出有效的函数调用 JSON") from None
        calls = packet.get("calls") if isinstance(packet, dict) else None
        if not isinstance(calls, list) or not calls:
            raise HTTPException(502, "网页回复缺少函数调用")
        parts = []
        for call in calls:
            name = call.get("name") if isinstance(call, dict) else None
            if not isinstance(name, str) or name not in self.validators:
                raise HTTPException(502, "网页请求的函数不在本次允许列表内")
            args = call.get("args", {})
            try:
                valid = isinstance(args, dict) and self.validators[name].is_valid(args)
            except (Unresolvable, RecursionError):
                raise HTTPException(400, "无法在本地解析函数参数声明中的引用") from None
            if not valid:
                raise HTTPException(502, f"网页返回的 {name} 参数与声明不符")
            parts.append({"functionCall": {"name": name, "args": args}})
        return parts


def browser_functions(body: dict[str, object]) -> BrowserFunctions | None:
    config = body.get("toolConfig", body.get("tool_config")) or {}
    calling = (
        config.get("functionCallingConfig", config.get("function_calling_config", {}))
        if isinstance(config, dict)
        else None
    )
    if not isinstance(calling, dict):
        raise HTTPException(400, "无效的工具配置")
    mode = calling.get("mode", "AUTO")
    if mode not in ("MODE_UNSPECIFIED", "AUTO", "NONE", "ANY", "VALIDATED"):
        raise HTTPException(400, "未知的函数调用模式")
    allowed = calling.get(
        "allowedFunctionNames", calling.get("allowed_function_names", [])
    )
    if not isinstance(allowed, list) or not all(isinstance(n, str) for n in allowed):
        raise HTTPException(400, "无效的允许函数列表")
    tools = body.get("tools") or []
    if not isinstance(tools, list):
        raise HTTPException(400, "工具声明必须是列表")
    definitions = []
    validators = {}
    for tool in tools:
        declarations = (
            tool.get("function_declarations", tool.get("functionDeclarations"))
            if isinstance(tool, dict)
            else None
        )
        if not isinstance(declarations, list) or len(tool) != 1:
            raise HTTPException(
                400, "浏览器接单暂不支持此内置工具；网页搜索由 AI Studio 控制"
            )
        for decl in declarations:
            name = decl.get("name") if isinstance(decl, dict) else None
            if not isinstance(name, str) or not name:
                raise HTTPException(400, "函数声明缺少名称")
            if mode == "NONE" or (allowed and name not in allowed):
                continue
            if name in validators:
                raise HTTPException(400, "函数声明名称重复")
            schema = _schema(
                decl.get(
                    "parametersJsonSchema",
                    decl.get(
                        "parameters_json_schema",
                        decl.get(
                            "parameters",
                            {"type": "object", "additionalProperties": False},
                        ),
                    ),
                )
            )
            if not isinstance(schema, (dict, bool)):
                raise HTTPException(400, f"{name} 的参数声明无效")
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError:
                raise HTTPException(400, f"{name} 的参数声明无效") from None
            validators[name] = Draft202012Validator(schema, registry=Registry())
            definitions.append(decl)
    if mode != "NONE" and set(allowed).difference(validators):
        raise HTTPException(400, "允许列表中包含未声明的函数")
    if mode == "ANY" and not definitions:
        raise HTTPException(400, "强制调用需要至少一个已声明的函数")
    if not definitions:
        return None
    return BrowserFunctions(
        mode == "ANY", "CALL-" + secrets.token_hex(8) + ":", definitions, validators
    )
