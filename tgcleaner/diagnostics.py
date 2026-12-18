"""Диагностика меню (ТЗ 5.2, уровень 3).

Если нужного действия нет ни в контекстном меню, ни в меню открытого чата, программа сохраняет в `diagnostics/`:
  * <имя>.json — причина, тип диалога, для каждого уровня полный список пунктов меню с названиями и атрибутами
    (текст, сырой текст с кодами глифов иконок, aria-label, title, role, класс, иконка, data-*, danger/disabled);
  * <имя>_L1.html, <имя>_L2.html — компактный DOM-фрагмент меню (глифы иконок помечены {U+XXXX});
  * <имя>_L1.png, <имя>_L2.png — снимок самого меню, если его удалось сделать.
Файлы лежат только на этом компьютере. В json есть название чата и его ID — перед пересылкой проверьте их.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import VERSION
from .util import atomic_write_json, atomic_write_text, clean_unicode, now_iso

FILES_PER_REPORT = 5  # json + до двух html и двух png


def _safe(s: object) -> str:
    return re.sub(r"[^\w.\-]+", "_", str(s), flags=re.UNICODE).strip("_")[:40] or "x"


def _prune(folder: Path, keep_reports: int) -> None:
    """Хранит только последние keep_reports отчётов (по числу json-файлов); старые удаляются вместе со снимками."""
    try:
        reports = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime)
        for old in reports[: max(0, len(reports) - max(1, keep_reports))]:
            for f in folder.glob(old.stem + ".*"):
                f.unlink(missing_ok=True)
            for f in folder.glob(old.stem + "_L*"):
                f.unlink(missing_ok=True)
    except OSError:
        pass


def _level_json(pr: dict) -> dict:
    d = pr.get("dump") or {}
    return {
        "level": pr.get("level"), "where": pr.get("where"), "menu_opened": bool(pr.get("opened")),
        "error": pr.get("error", ""), "container": d.get("container"), "targets": d.get("targets"),
        "chat_state": d.get("chat"), "url": d.get("url"), "containers_seen": d.get("containers_seen"),
        "recognised": pr.get("recognised", []), "items": d.get("items") or [],
        "header_button": pr.get("header_button"), "page": pr.get("page"),
    }


def save_menu_diagnostic(folder: Path, *, account_no: int, pid: int, title: str, queue_type: str, live_type: str,
                         reason: str, probes: list[dict], keep: int = 100) -> Optional[str]:
    """Сохраняет диагностику. Возвращает имя json-файла (относительно папки данных) или None, если записать не удалось."""
    try:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_acc{account_no:02d}_p{_safe(pid)}"
        n = 1
        while (folder / f"{stem}.json").exists():
            n += 1
            stem = f"{stem.rsplit('_x', 1)[0]}_x{n}"
        levels = []
        for pr in probes:
            lv = _level_json(pr)
            tag = f"L{pr.get('level')}"
            d = pr.get("dump") or {}
            if d.get("html"):
                atomic_write_text(folder / f"{stem}_{tag}.html", d["html"])
                lv["html_file"] = f"{stem}_{tag}.html"
            if pr.get("shot"):
                (folder / f"{stem}_{tag}.png").write_bytes(pr["shot"])
                lv["screenshot_file"] = f"{stem}_{tag}.png"
            levels.append(lv)
        atomic_write_json(folder / f"{stem}.json", clean_unicode({
            "version": VERSION, "time": now_iso(), "account": account_no, "peer_id": pid, "title": title,
            "queue_type": queue_type, "live_type": live_type, "reason": reason, "levels": levels}))
        _prune(folder, keep)
        return f"{folder.name}/{stem}.json"
    except Exception:
        return None
