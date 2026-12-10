#!/usr/bin/env python3
"""Utilitários compartilhados de estado, lock, fuso horário e segurança entre canais."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import ipaddress
import json
import math
import os
from pathlib import Path
from typing import Any, Callable, Iterator
import urllib.parse
import uuid
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def redact_secrets(text: str, *secrets: str) -> str:
    sanitized = text
    for secret in secrets:
        if secret:
            sanitized = sanitized.replace(secret, "***REDACTED***")
    return sanitized


def normalize_produto_id(value: Any) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip().upper()
    return cleaned or None


def parse_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    norm = str(value).strip().lower()
    if norm in ("true", "1", "yes", "sim"):
        return True
    if norm in ("false", "0", "no", "nao"):
        return False
    return default


def parse_hour_bound(value: int, flag: str) -> int:
    if not 0 <= value <= 24:
        raise ValueError(f"{flag} deve estar entre 0 e 24 (recebido: {value}).")
    return value


def get_timezone(tz_name: str) -> ZoneInfo | timezone:
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=-3), name="America/Sao_Paulo")


def parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def is_within_daily_window(local_now: datetime, start_hour: int, end_hour: int) -> bool:
    if start_hour == end_hour:
        return True
    cur_min = local_now.hour * 60 + local_now.minute
    start_min = start_hour * 60
    end_min = end_hour * 60
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def is_valid_public_http_url(url: str) -> bool:
    if not url or any(ch.isspace() for ch in url):
        return False
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    host = parsed.hostname.lower().strip(".")
    if host in ("localhost", "ip6-localhost") or host.endswith((".local", ".internal")):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)
    except ValueError:
        return "." in host


def resolve_safe_project_file(raw_path: Any, root_dir: Path | None = None) -> Path | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    base = (root_dir or Path.cwd()).resolve()
    candidate = (base / raw_path.strip()).resolve()
    if base not in candidate.parents or not candidate.is_file():
        return None
    try:
        if candidate.stat().st_size <= 0:
            return None
    except OSError:
        return None
    return candidate


@contextmanager
def state_file_lock(state_path: Path) -> Iterator[None]:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_path.parent / f".{state_path.name}.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_fp:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)


def load_json_dict(path: Path, default: dict[str, Any], required_key: str) -> dict[str, Any]:
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Falha ao ler JSON '{path}': {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get(required_key), dict):
        raise RuntimeError(f"Estrutura inválida em '{path}' (chave '{required_key}' ausente).")
    if required_key == "offers":
        if not isinstance(data.get("meta"), dict):
            data["meta"] = {}
        data.setdefault("version", 1)
    return data


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def find_state_entry(
    state_offers: dict[str, Any], slug: str, produto_id: str | None
) -> tuple[str | None, dict[str, Any] | None]:
    if slug in state_offers and isinstance(state_offers[slug], dict):
        return slug, state_offers[slug]
    target_id = normalize_produto_id(produto_id)
    if target_id:
        for existing_slug, entry in state_offers.items():
            if not isinstance(entry, dict):
                continue
            if normalize_produto_id(entry.get("produto_id")) == target_id:
                return existing_slug, entry
    return None, None


def should_publish_channel(
    current_price_cents: int,
    prev_state: dict[str, Any] | None,
    posted_at_key: str,
    posted_price_key: str,
    drop_alert_key: str,
    min_drop_percent: float,
) -> tuple[bool, str]:
    if not prev_state or not prev_state.get(posted_at_key):
        return True, "nova_oferta"

    if parse_bool(prev_state.get(drop_alert_key), default=False):
        return False, "alerta_queda_ja_enviado"

    last_cents = prev_state.get(posted_price_key)
    if isinstance(last_cents, int) and last_cents > 0 and current_price_cents < last_cents:
        drop_pct = ((last_cents - current_price_cents) / last_cents) * 100.0
        if math.isfinite(drop_pct) and drop_pct >= min_drop_percent:
            return True, f"queda_preco (-{drop_pct:.1f}%)"
        return False, "queda_abaixo_do_minimo"

    return False, "ja_publicada"


def mutate_offer_state_locked(
    state_path: Path,
    slug: str,
    produto_id: str | None,
    mutator: Callable[[dict[str, Any], dict[str, Any]], None],
) -> None:
    """Recarrega o estado sob lock exclusivo, aplica apenas as mudanças do canal e grava atomicamente."""
    with state_file_lock(state_path):
        state = load_json_dict(state_path, {"version": 1, "meta": {}, "offers": {}}, "offers")
        state_offers: dict[str, Any] = state["offers"]
        prev_slug, existing = find_state_entry(state_offers, slug, produto_id)

        if prev_slug and prev_slug != slug and existing is not None:
            entry = dict(state_offers.pop(prev_slug))
        elif isinstance(existing, dict):
            entry = dict(existing)
        else:
            entry = {}

        norm_id = normalize_produto_id(produto_id) or normalize_produto_id(entry.get("produto_id"))
        entry["produto_id"] = norm_id
        mutator(state, entry)
        state_offers[slug] = entry
        atomic_write_json(state_path, state)