"""Импорт профилей и отметок из v4.19 (папка %USERPROFILE%\\TelegramCleanerWeb).

Профили браузера остаются на месте и подключаются по абсолютному пути — повторный вход не требуется.
Отметки v4.19 хранились по хэшу названия+превью, поэтому переносятся как подсказки и применяются
после первого сканирования только при однозначном совпадении названия.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from .store import Store
from .util import read_json


def default_legacy_root() -> Path:
    return Path.home() / "TelegramCleanerWeb"


def detect(root: str | Path | None = None) -> Optional[Path]:
    r = Path(root) if root else default_legacy_root()
    return r if (r / "accounts.json").exists() else None


def import_v4(store: Store, root: str | Path) -> dict:
    root = Path(root)
    accounts = read_json(root / "accounts.json", []) or []
    keep = read_json(root / "keep_state.json", {}) or {}
    scans = read_json(root / "scan_results.json", {}) or {}
    existing = {a.legacy_id for a in store.accounts if a.legacy_id}
    report = {"accounts": 0, "hints": 0, "skipped": 0, "missing_profiles": []}
    for acc in accounts:
        legacy_id = str(acc.get("id", ""))
        if not legacy_id or legacy_id in existing:
            report["skipped"] += 1
            continue
        prof = root / "profiles" / str(acc.get("folder", ""))
        if not prof.exists():
            report["missing_profiles"].append(str(acc.get("name", legacy_id)))
        new = store.add_account(str(acc.get("name") or legacy_id), profile_dir=str(prof.resolve()), legacy_id=legacy_id)
        report["accounts"] += 1
        rows = {r.get("key"): r for r in (scans.get(legacy_id) or []) if isinstance(r, dict)}
        hints = []
        for k, v in keep.items():
            if not v or "|" not in k:
                continue
            kid, rkey = k.split("|", 1)
            if kid != legacy_id:
                continue
            r = rows.get(rkey)
            if r and r.get("title"):
                hints.append({"list": "archive" if r.get("folder") == "Архив" else "main",
                              "title": r["title"], "preview": r.get("preview", "")})
        if hints:
            store.set_legacy_hints(new.id, hints)
            report["hints"] += len(hints)
    return report
