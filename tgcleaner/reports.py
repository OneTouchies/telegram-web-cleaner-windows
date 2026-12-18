"""Экспорт отчётов: TXT, CSV, JSON."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Iterable

from . import VERSION
from .models import LIST_LABEL, TYPE_LABEL
from .plan import STAT_LABELS, account_stats, chat_state, overall_stats
from .store import Store
from .util import atomic_write_text, now_iso


def _rows(store: Store, aid: str) -> list[dict]:
    out = []
    for c in sorted(store.chats(aid), key=lambda c: (c.list, c.title.casefold())):
        code, label, detail = chat_state(store, aid, c)
        item = store.queue_item(aid, c.key) or {}
        out.append({
            "account": store.account_name(aid), "account_id": aid, "list": LIST_LABEL.get(c.list, c.list),
            "type": TYPE_LABEL.get(c.type, c.type), "title": c.title, "preview": c.preview,
            "peer_id": c.peer_id if c.peer_id is not None else "", "state": label, "state_code": code,
            "detail": detail, "decision": store.decision(aid, c.key) or "", "owner": "да" if c.owner else "",
            "last_seen": c.last_seen, "processed_at": item.get("done_at", ""), "attempts": item.get("attempts", ""),
        })
    return out


def build_report(store: Store, aids: Iterable[str]) -> dict:
    aids = list(aids)
    run_id = (store.queue or {}).get("run_id")
    return {
        "app": "Telegram Cleaner", "version": VERSION, "generated": now_iso(), "run_id": run_id,
        "total": overall_stats(store, aids),
        "accounts": [{
            "id": aid, "name": store.account_name(aid), "stats": account_stats(store, aid),
            "chats": _rows(store, aid),
            "operations": [e for e in store.read_history(aid) if run_id is None or e.get("run_id") == run_id],
        } for aid in aids],
    }


def export_json(store: Store, aids: Iterable[str], path: str | Path) -> Path:
    atomic_write_text(path, json.dumps(build_report(store, aids), ensure_ascii=False, indent=1))
    return Path(path)


def export_csv(store: Store, aids: Iterable[str], path: str | Path) -> Path:
    cols = ["account", "list", "type", "title", "peer_id", "state", "detail", "decision", "owner", "preview",
            "last_seen", "processed_at", "attempts"]
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8-sig", newline="") as f:  # utf-8-sig: Excel открывает кириллицу корректно
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", delimiter=";")
        w.writeheader()
        for aid in aids:
            for r in _rows(store, aid):
                w.writerow(r)
    return p


def export_txt(store: Store, aids: Iterable[str], path: str | Path) -> Path:
    rep = build_report(store, aids)
    L = [f"Telegram Cleaner {VERSION} — отчёт от {rep['generated']}", ""]
    L.append("ОБЩАЯ СТАТИСТИКА")
    L += [f"  {label}: {rep['total'].get(k, 0)}" for k, label in STAT_LABELS]
    for acc in rep["accounts"]:
        L += ["", "=" * 70, f"АККАУНТ: {acc['name']}  ({acc['id']})", "=" * 70]
        L += [f"  {label}: {acc['stats'].get(k, 0)}" for k, label in STAT_LABELS]
        L += ["", "  Диалоги:"]
        for r in acc["chats"]:
            L.append(f"   [{r['state']}] {r['list']} · {r['type']} · {r['title']}" + (f" — {r['detail']}" if r["detail"] else ""))
        if acc["operations"]:
            L += ["", "  История операций:"]
            for e in acc["operations"]:
                L.append(f"   {e.get('ts', '')} {e.get('result', '')}: {e.get('title', '')} — {e.get('action', '')}"
                         + (f" ({e['detail']})" if e.get("detail") else ""))
    atomic_write_text(path, "\n".join(L) + "\n")
    return Path(path)


EXPORTERS = {"txt": export_txt, "csv": export_csv, "json": export_json}
