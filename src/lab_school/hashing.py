"""Стабильный SHA-256 канонического JSON; исходные строки не нормализуются."""
import hashlib
import json
from dataclasses import asdict
from typing import Any
from .models import Submission


def stable_hash(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def submission_hash(value: Submission) -> str:
    return stable_hash(asdict(value))
