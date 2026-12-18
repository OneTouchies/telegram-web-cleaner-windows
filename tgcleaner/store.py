"""Локальное хранилище: аккаунты, найденные диалоги, отметки, очередь, история, резервные копии.

Все файлы лежат в пользовательской папке данных (или в TGCLEANER_HOME); по умолчанию — вне папки исходников.
  data/accounts.json, chats.json, keep_state.json, cleanup_queue.json, settings.json, history.jsonl
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional

from . import MAX_ACCOUNTS
from .events import EventBus
from .models import Account, ChatRecord, IS
from .settings import Settings
from .util import atomic_write_json, clean_unicode, now_iso, read_json


class Store:
    def __init__(self, home: str | Path, bus: EventBus | None = None):
        self.home = Path(home)
        self.lock = threading.RLock()
        self.dirs = {n: self.home / n for n in ("profiles", "data", "logs", "backups", "exports", "diagnostics")}
        for d in self.dirs.values():
            d.mkdir(parents=True, exist_ok=True)
        self.bus = bus or EventBus(self.dirs["logs"])
        data = self.dirs["data"]
        self.p_accounts = data / "accounts.json"
        self.p_chats = data / "chats.json"
        self.p_keep = data / "keep_state.json"
        self.p_queue = data / "cleanup_queue.json"
        self.p_history = data / "history.jsonl"
        self.p_settings = data / "settings.json"

        self.settings = Settings.load(self.p_settings)
        raw = read_json(self.p_accounts, {}) or {}
        self.accounts: list[Account] = [Account.from_dict(d) for d in raw.get("accounts", [])]
        self.accounts.sort(key=lambda a: (a.order, a.id))

        self._chats: dict[str, dict] = {}
        for aid, blob in ((read_json(self.p_chats, {}) or {}).get("accounts", {})).items():
            self._chats[aid] = {
                "meta": blob.get("meta", {}),
                "chats": {d["key"]: ChatRecord.from_dict(d) for d in blob.get("chats", []) if "key" in d},
            }
        keep = read_json(self.p_keep, {}) or {}
        self._dec: dict[str, dict] = keep.get("accounts", {})
        self._legacy: dict[str, list] = keep.get("legacy", {})
        self.queue: Optional[dict] = read_json(self.p_queue, None)
        self._qidx: dict[str, dict] = {}
        self._reindex()
        self._chats_dirty = False
        self._chats_saved_at = 0.0

    # ------------------------------------------------------------------ настройки
    def save_settings(self) -> None:
        with self.lock:
            self.settings.save(self.p_settings)

    # ------------------------------------------------------------------ аккаунты
    def _save_accounts(self) -> None:
        atomic_write_json(self.p_accounts, {"version": 1, "accounts": [a.to_dict() for a in self.accounts]})

    def get_account(self, aid: str) -> Optional[Account]:
        return next((a for a in self.accounts if a.id == aid), None)

    def account_name(self, aid: str) -> str:
        a = self.get_account(aid)
        return a.name if a else aid

    def account_number(self, aid: str) -> int:
        for i, a in enumerate(self.accounts, 1):
            if a.id == aid:
                return i
        return 0

    def add_account(self, name: str, profile_dir: str | None = None, legacy_id: str = "") -> Account:
        with self.lock:
            if len(self.accounts) >= MAX_ACCOUNTS:
                raise ValueError(f"Достигнут предел: {MAX_ACCOUNTS} аккаунтов")
            used = {a.id for a in self.accounts}
            n = 1
            while f"account_{n:02d}" in used:
                n += 1
            aid = f"account_{n:02d}"
            acc = Account(
                id=aid, name=(name or aid).strip() or aid,
                profile_dir=profile_dir or f"profiles/{aid}",
                order=max([a.order for a in self.accounts], default=0) + 1,
                created=now_iso(), legacy_id=legacy_id,
            )
            self.accounts.append(acc)
            self._save_accounts()
            if not Path(profile_dir or "").is_absolute():
                self.profile_path(acc).mkdir(parents=True, exist_ok=True)
            return acc

    def update_account(self, aid: str, **kw) -> None:
        with self.lock:
            a = self.get_account(aid)
            if not a:
                return
            for k, v in kw.items():
                if hasattr(a, k):
                    setattr(a, k, v)
            self._save_accounts()

    def remove_account(self, aid: str) -> None:
        """Убирает аккаунт из программы. Папка профиля браузера остаётся на диске."""
        with self.lock:
            self.accounts = [a for a in self.accounts if a.id != aid]
            self._chats.pop(aid, None)
            self._dec.pop(aid, None)
            self._legacy.pop(aid, None)
            self._save_accounts()
            self._save_keep()
            self.flush_chats(force=True)

    def move_account(self, aid: str, delta: int) -> None:
        with self.lock:
            i = next((k for k, a in enumerate(self.accounts) if a.id == aid), None)
            j = None if i is None else i + delta
            if i is None or j is None or not (0 <= j < len(self.accounts)):
                return
            self.accounts[i], self.accounts[j] = self.accounts[j], self.accounts[i]
            for k, a in enumerate(self.accounts, 1):
                a.order = k
            self._save_accounts()

    def profile_path(self, acc: Account) -> Path:
        p = Path(acc.profile_dir)
        return p if p.is_absolute() else self.home / p

    # ------------------------------------------------------------------ диалоги
    def _acc(self, aid: str) -> dict:
        return self._chats.setdefault(aid, {"meta": {}, "chats": {}})

    def chats(self, aid: str) -> list[ChatRecord]:
        with self.lock:
            return list(self._acc(aid)["chats"].values())

    def get_chat(self, aid: str, key: str) -> Optional[ChatRecord]:
        with self.lock:
            return self._acc(aid)["chats"].get(key)

    def scan_meta(self, aid: str) -> dict:
        with self.lock:
            return self._acc(aid)["meta"]

    def begin_scan(self, aid: str) -> int:
        with self.lock:
            meta = self._acc(aid)["meta"]
            meta["scan_no"] = int(meta.get("scan_no", 0)) + 1
            meta.setdefault("lists", {})
            self._chats_dirty = True
            return meta["scan_no"]

    def end_list_scan(self, aid: str, lk: str, count: int, complete: bool, present: bool = True) -> None:
        with self.lock:
            meta = self._acc(aid)["meta"]
            meta.setdefault("lists", {})[lk] = {"count": count, "complete": complete, "present": present,
                                                   "scan_no": int(meta.get("scan_no", 0)), "at": now_iso()}
            self._chats_dirty = True

    def upsert_chat(self, aid: str, rec: ChatRecord) -> bool:
        """Добавляет или обновляет запись. Возвращает True, если диалог новый."""
        with self.lock:
            chats = self._acc(aid)["chats"]
            old = chats.get(rec.key)
            now = now_iso()
            if old is None:
                rec.first_seen = rec.first_seen or now
                rec.last_seen = now
                chats[rec.key] = rec
                self._chats_dirty = True
                return True
            keep_type = rec.type == "unknown" and old.type != "unknown"
            for name in ("list", "title", "preview", "username", "pinned", "muted", "scan_no"):
                setattr(old, name, getattr(rec, name))
            if not keep_type:
                old.type, old.subtype, old.owner = rec.type, rec.subtype, rec.owner
                old.type_source, old.protected = rec.type_source, rec.protected
            old.last_seen = now
            self._chats_dirty = True
            return False

    def finish_scan(self, aid: str, scan_no: int, protect_keys: Iterable[str] = ()) -> int:
        """После полного сканирования обоих списков убираем диалоги, которых больше нет."""
        with self.lock:
            protect = set(protect_keys)
            chats = self._acc(aid)["chats"]
            gone = [k for k, c in chats.items() if c.scan_no < scan_no and k not in protect]
            for k in gone:
                del chats[k]
            self._acc(aid)["meta"]["scanned_at"] = now_iso()
            self._acc(aid)["meta"]["complete_no"] = scan_no
            self._chats_dirty = True
            self.flush_chats(force=True)
            return len(gone)

    def flush_chats(self, force: bool = False) -> None:
        with self.lock:
            if not self._chats_dirty:
                return
            if not force and time.monotonic() - self._chats_saved_at < 2.0:
                return
            blob = {aid: {"meta": v["meta"], "chats": [c.to_dict() for c in v["chats"].values()]}
                    for aid, v in self._chats.items()}
            atomic_write_json(self.p_chats, {"version": 1, "accounts": blob})
            self._chats_dirty = False
            self._chats_saved_at = time.monotonic()

    # ------------------------------------------------------------------ отметки
    def _save_keep(self) -> None:
        atomic_write_json(self.p_keep, {"version": 1, "accounts": self._dec, "legacy": self._legacy})

    def decision(self, aid: str, key: str) -> Optional[str]:
        with self.lock:
            d = self._dec.get(aid, {}).get(key)
            return d.get("d") if d else None

    def decisions(self, aid: str) -> dict[str, str]:
        with self.lock:
            return {k: v.get("d") for k, v in self._dec.get(aid, {}).items()}

    def set_decisions(self, aid: str, keys: Iterable[str], value: Optional[str]) -> None:
        """value: 'keep' (оставить) | 'delete' (в очередь очистки) | None (сбросить решение)."""
        keys = list(keys)
        with self.lock:
            acc = self._dec.setdefault(aid, {})
            chats = self._acc(aid)["chats"]
            for k in keys:
                if value is None:
                    acc.pop(k, None)
                else:
                    c = chats.get(k)
                    acc[k] = {"d": value, "t": now_iso(), "title": c.title if c else acc.get(k, {}).get("title", "")}
            self._save_keep()
            if value == "keep" and self.queue:  # сохранённый чат никогда не остаётся в очереди
                touched = False
                for it in self.queue_items(aid):
                    if it["key"] in keys and it["status"] == IS.PENDING:
                        it["status"], it["error"], touched = IS.SKIPPED, "Отмечен «оставить»", True
                    # PROCESSING принадлежит рабочему потоку: он проверяет решение
                    # повторно непосредственно перед финальным подтверждением Telegram.
                if touched:
                    self.save_queue()

    # --- подсказки из v4.19: применяются после первого сканирования ---
    def legacy_hints(self, aid: str) -> list:
        with self.lock:
            return list(self._legacy.get(aid, []))

    def set_legacy_hints(self, aid: str, hints: list) -> None:
        with self.lock:
            if hints:
                self._legacy[aid] = hints
            else:
                self._legacy.pop(aid, None)
            self._save_keep()

    # ------------------------------------------------------------------ очередь
    def _reindex(self) -> None:
        self._qidx = {}
        if self.queue:
            for aid, blob in self.queue.get("accounts", {}).items():
                self._qidx[aid] = {it["key"]: it for it in blob.get("items", [])}

    def set_queue(self, q: Optional[dict]) -> None:
        with self.lock:
            self.queue = q
            self._reindex()
            self.save_queue()

    def save_queue(self) -> None:
        with self.lock:
            if self.queue is None:
                if self.p_queue.exists():
                    self.p_queue.unlink()
                return
            atomic_write_json(self.p_queue, self.queue)

    def queue_items(self, aid: str) -> list[dict]:
        with self.lock:
            if not self.queue:
                return []
            return self.queue.get("accounts", {}).get(aid, {}).get("items", [])

    def queue_item(self, aid: str, key: str) -> Optional[dict]:
        with self.lock:
            return self._qidx.get(aid, {}).get(key)

    def queue_account(self, aid: str) -> Optional[dict]:
        with self.lock:
            return (self.queue or {}).get("accounts", {}).get(aid)

    def update_item(self, aid: str, key: str, **fields) -> None:
        with self.lock:
            it = self.queue_item(aid, key)
            if it is not None:
                it.update(fields)
                self.save_queue()

    # ------------------------------------------------------------------ история
    def log_history(self, entry: dict) -> None:
        entry = clean_unicode(dict(entry))
        entry.setdefault("ts", now_iso())
        line = json.dumps(entry, ensure_ascii=False)
        with self.lock:
            with self.p_history.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

    def read_history(self, aid: str | None = None, run_id: str | None = None) -> list[dict]:
        out: list[dict] = []
        with self.lock:
            if not self.p_history.exists():
                return out
            with self.p_history.open("r", encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if (aid is None or e.get("account_id") == aid) and (run_id is None or e.get("run_id") == run_id):
                        out.append(e)
        return out

    # ------------------------------------------------------------------ резервные копии
    def backup(self, tag: str = "auto") -> Optional[Path]:
        with self.lock:
            dest = self.dirs["backups"] / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{tag}"
            try:
                dest.mkdir(parents=True, exist_ok=True)
                for p in self.dirs["data"].glob("*.json*"):
                    if ".corrupt-" not in p.name and not p.name.endswith(".tmp"):
                        shutil.copy2(p, dest / p.name)
                dirs = sorted(d for d in self.dirs["backups"].iterdir() if d.is_dir())
                for old in dirs[: max(0, len(dirs) - self.settings.backups_keep)]:
                    shutil.rmtree(old, ignore_errors=True)
                return dest
            except OSError:
                return None
