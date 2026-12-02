"""Строгая проверка границы JSON → доменная модель, без изменения входа."""
import json
from datetime import datetime
from typing import Any

from .errors import SubmissionError
from .models import AIDeclaration, Assignment, Requirement, Submission


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise SubmissionError("invalid_json", key, "Повтор ключа JSON")
        result[key] = value
    return result


def _constant(value: str) -> Any:
    raise SubmissionError("invalid_json", "$", f"Недопустимая константа {value}")


def decode_json(raw: str) -> Any:
    try:
        return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise SubmissionError("invalid_json", "$", str(exc)) from exc


def object_fields(value: Any, fields: set[str], path: str = "$") -> dict[str, Any]:
    if not isinstance(value, dict):
        raise SubmissionError("schema_error", path, "Ожидается объект")
    extra = value.keys() - fields
    missing = fields - value.keys()
    if extra:
        raise SubmissionError("schema_error", f"{path}.{sorted(extra)[0]}", "Неизвестное поле")
    if missing:
        raise SubmissionError("schema_error", f"{path}.{sorted(missing)[0]}", "Обязательное поле отсутствует")
    return value


def string(value: Any, field: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str) or (nonempty and not value.strip()):
        raise SubmissionError("schema_error", field, "Ожидается непустая строка" if nonempty else "Ожидается строка")
    return value


def nullable_string(value: Any, field: str) -> str | None:
    return None if value is None else string(value, field)


def boolean(value: Any, field: str) -> bool:
    if type(value) is not bool:
        raise SubmissionError("schema_error", field, "Ожидается bool без приведения типов")
    return value


def aware_timestamp(value: Any, field: str) -> str:
    value = string(value, field)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise SubmissionError("schema_error", field, "Ожидается ISO 8601 datetime") from exc
    if parsed.utcoffset() is None:
        raise SubmissionError("schema_error", field, "Обязателен часовой пояс")
    return value


def parse_submission(value: Any) -> Submission:
    """Аннотации не проверяют JSON; здесь выполняются runtime-проверки."""
    fields = {"schema_version", "submission_id", "student_id", "assignment_id", "submitted_at",
              "text", "code", "template_id", "ai_declaration"}
    data = object_fields(value, fields)
    version = data["schema_version"]
    if type(version) is not int:
        raise SubmissionError("schema_error", "schema_version", "Ожидается int; bool запрещён")
    if version != 1:
        raise SubmissionError("unsupported_version", "schema_version", "Поддерживается версия 1")
    ids = {key: string(data[key], key) for key in ("submission_id", "student_id", "assignment_id")}
    timestamp = aware_timestamp(data["submitted_at"], "submitted_at")
    text = string(data["text"], "text", nonempty=False)
    code = string(data["code"], "code", nonempty=False)
    if not text.strip() and not code.strip():
        raise SubmissionError("schema_error", "text/code", "Текст или код должны быть непустыми")
    template = nullable_string(data["template_id"], "template_id")
    ai = object_fields(data["ai_declaration"], {"used", "tool", "purpose", "verified_by_student"}, "ai_declaration")
    used = boolean(ai["used"], "ai_declaration.used")
    verified = boolean(ai["verified_by_student"], "ai_declaration.verified_by_student")
    tool = nullable_string(ai["tool"], "ai_declaration.tool")
    purpose = nullable_string(ai["purpose"], "ai_declaration.purpose")
    if used and (tool is None or purpose is None):
        raise SubmissionError("schema_error", "ai_declaration", "При used=true обязательны tool и purpose")
    return Submission(version, ids["submission_id"], ids["student_id"], ids["assignment_id"],
                      timestamp, text, code, template, AIDeclaration(used, tool, purpose, verified))


def parse_assignments(value: Any) -> tuple[Assignment, ...]:
    if not isinstance(value, list):
        raise SubmissionError("schema_error", "assignments", "Ожидается массив заданий")
    result: list[Assignment] = []
    seen: set[str] = set()
    for raw in value:
        data = object_fields(raw, {"assignment_id", "allowed_template", "requirements"})
        key = string(data["assignment_id"], "assignment_id")
        if key in seen:
            raise SubmissionError("schema_error", "assignment_id", "Повтор задания")
        seen.add(key)
        template = data["allowed_template"]
        if template is not None:
            template = string(template, "allowed_template", nonempty=False)
        if not isinstance(data["requirements"], list):
            raise SubmissionError("schema_error", "requirements", "Ожидается массив")
        requirements: list[Requirement] = []
        req_ids: set[str] = set()
        for raw_req in data["requirements"]:
            req = object_fields(raw_req, {"requirement_id", "description", "pattern"}, "requirements")
            rid = string(req["requirement_id"], "requirement_id")
            if rid in req_ids:
                raise SubmissionError("schema_error", "requirement_id", "Повтор требования")
            req_ids.add(rid)
            requirements.append(Requirement(rid, string(req["description"], "description"), string(req["pattern"], "pattern")))
        result.append(Assignment(key, template, tuple(requirements)))
    return tuple(result)
