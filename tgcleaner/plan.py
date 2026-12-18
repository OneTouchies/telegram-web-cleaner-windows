"""Очередь очистки: кто в неё попадает, как строится прогон, как восстанавливаться после сбоя, статистика.

Правило: ☑ «оставить» никогда не попадает в очередь. Диалог попадает в очередь, только если
  1) решение «удалить» принято явно (или включена опция «включить нерешённые» в окне предпросмотра),
  2) у диалога есть уникальный peer id, определён тип, это не защищённый чат,
  3) это не группа/канал, где вы владелец (Delete Group/Delete Channel запрещены).
Всё остальное — «Требует проверки» и не трогается.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Iterable, Optional

from .classify import ACTION_LABEL
from .models import CT, IS, ITEM_LABEL, ChatRecord
from .settings import Settings
from .store import Store
from .util import now_iso


def eligibility(chat: ChatRecord, settings: Settings) -> tuple[bool, str]:
    if chat.protected or chat.type in (CT.SAVED, CT.SERVICE):
        return False, "Системный чат — не обрабатывается"
    if chat.peer_id is None or chat.identity != "peer":
        return False, "Нет уникального ID — определить чат однозначно нельзя"
    if chat.type == CT.UNKNOWN:
        return False, "Тип диалога не определён"
    if chat.owner and chat.type in (CT.GROUP, CT.CHANNEL):
        return False, "Вы владелец — Delete Group/Delete Channel запрещены; сообщество не затрагивается"
    return True, ""


def chat_state(store: Store, aid: str, chat: ChatRecord) -> tuple[str, str, str]:
    """(код, подпись, пояснение) — то, что видно в колонке «Статус»."""
    dec = store.decision(aid, chat.key)
    item = store.queue_item(aid, chat.key)
    if item and item["status"] == IS.DONE:
        return "done", ITEM_LABEL[IS.DONE], item.get("detail", "")
    if dec == "keep":
        return "kept", "Сохранён", ""
    if chat.protected:
        return "protected", "Защищён", "Системный чат"
    if item:
        st = item["status"]
        code = {IS.PENDING: "queued", IS.PROCESSING: "processing", IS.ERROR: "error", IS.SKIPPED: "skipped",
                IS.NOT_FOUND: "not_found", IS.DRY_OK: "dry_ok"}.get(st, "queued")
        return code, ITEM_LABEL.get(st, st), item.get("error") or item.get("detail", "")
    ok, reason = eligibility(chat, store.settings)
    if not ok:
        return "review", "Требует проверки", reason
    if dec == "delete":
        return "queued", "В очереди", ""
    return "review", "Требует проверки", "Решение не принято: отметьте «оставить» или отправьте в очередь"


def select_targets(store: Store, aid: str, include_undecided: bool = False, only_errors: bool = False) -> list[ChatRecord]:
    prev_err = set()
    if only_errors and store.queue:
        prev_err = {it["key"] for it in store.queue_items(aid) if it["status"] == IS.ERROR}
    out = []
    complete_no = int(store.scan_meta(aid).get("complete_no", 0))
    if complete_no <= 0 or not scan_is_complete(store, aid):
        return []
    for c in store.chats(aid):
        # Допускаются только записи последнего ПОЛНОГО сканирования обоих списков.
        if c.scan_no != complete_no:
            continue
        dec = store.decision(aid, c.key)
        if dec == "keep":
            continue
        ok, _ = eligibility(c, store.settings)
        if not ok:
            continue
        if only_errors:
            if c.key not in prev_err:
                continue
        elif dec != "delete" and not include_undecided:
            continue
        out.append(c)
    return out


def preview(store: Store, aids: Iterable[str], include_undecided: bool = False, only_errors: bool = False) -> dict:
    res = {"accounts": {}, "total": _blank_counts()}
    for aid in aids:
        chats = store.chats(aid)
        targets = select_targets(store, aid, include_undecided, only_errors)
        tkeys = {c.key for c in targets}
        row = _blank_counts()
        row["found"] = len(chats)
        for c in chats:
            if store.decision(aid, c.key) == "keep" or c.protected:   # защищённые (Избранное, служебные) тоже остаются
                row["kept"] += 1
            elif c.key in tkeys:
                row["to_delete"] += 1
                row["by_type"][c.type] = row["by_type"].get(c.type, 0) + 1
            else:
                ok, reason = eligibility(c, store.settings)
                row["review"] += 1
                if not ok:
                    row["blocked"] += 1
                else:
                    row["undecided"] += 1
        res["accounts"][aid] = row
        for k, v in row.items():
            if k == "by_type":
                for t, n in v.items():
                    res["total"]["by_type"][t] = res["total"]["by_type"].get(t, 0) + n
            else:
                res["total"][k] += v
    return res


def _blank_counts() -> dict:
    return {"found": 0, "kept": 0, "to_delete": 0, "review": 0, "blocked": 0, "undecided": 0, "by_type": {}}


def build_run(store: Store, aids: list[str], *, include_undecided: bool = False, only_errors: bool = False,
              dry_run: bool = False, pause_between_accounts: bool = False, skip_preflight: bool = False,
              restrict_keys: Optional[dict[str, set[str]]] = None) -> dict:
    prev = {aid: {it["key"]: it for it in store.queue_items(aid)} for aid in aids}
    accounts = {}
    for aid in aids:
        targets = select_targets(store, aid, include_undecided, only_errors)
        if restrict_keys is not None:
            allowed = restrict_keys.get(aid, set())
            targets = [c for c in targets if c.key in allowed]
        chats = store.chats(aid)
        kept = sum(1 for c in chats if store.decision(aid, c.key) == "keep" or c.protected)
        items = []
        for c in targets:
            old = prev.get(aid, {}).get(c.key, {})
            items.append({
                "key": c.key, "peer_id": c.peer_id, "list": c.list, "type": c.type, "title": c.title,
                "preview": c.preview, "owner": c.owner, "decision": store.decision(aid, c.key),
                "scan_no": c.scan_no, "status": IS.PENDING, "attempts": old.get("attempts", 0),
                "error": "", "detail": "", "stage": "", "verify": False, "done_at": "",
            })
        accounts[aid] = {"status": "pending", "error": "", "found": len(chats), "kept": kept, "items": items,
                         "started": "", "finished": ""}
    q = {
        "version": 1, "run_id": datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4],
        "created": now_iso(), "mode": "dry_run" if dry_run else "cleanup", "state": "created",
        "options": {"include_undecided": include_undecided, "only_errors": only_errors,
                    "pause_between_accounts": pause_between_accounts, "skip_preflight": skip_preflight},
        "order": list(aids), "accounts": accounts,
    }
    return q


def scan_is_complete(store: Store, aid: str) -> bool:
    """Оба списка профиля должны иметь завершённый статус одного complete_no."""
    meta = store.scan_meta(aid) or {}
    complete_no = int(meta.get("complete_no", 0))
    current_no = int(meta.get("scan_no", 0))
    lists = meta.get("lists", {})
    if complete_no <= 0 or current_no != complete_no:
        return False
    main = lists.get("main", {})
    archive = lists.get("archive", {})
    return bool(main.get("complete") is True and archive.get("complete") is True
                and int(main.get("scan_no", complete_no)) == complete_no
                and int(archive.get("scan_no", complete_no)) == complete_no)


def needs_recovery(store: Store) -> Optional[dict]:
    """Есть ли незавершённая очередь, которую безопасно предлагать к восстановлению."""
    q = store.queue
    if not q or q.get("state") in ("finished", "review_required", "preflight_failed", "preflight"):
        return None
    remaining, per = 0, {}
    for aid, blob in q.get("accounts", {}).items():
        if blob.get("status") == "skipped":
            continue
        n = sum(1 for it in blob.get("items", []) if it["status"] in (IS.PENDING, IS.PROCESSING))
        if n:
            per[aid] = n
            remaining += n
    if not remaining:
        return None
    return {"run_id": q["run_id"], "remaining": remaining, "accounts": per, "mode": q.get("mode"), "state": q.get("state")}


def prepare_resume(store: Store) -> None:
    """Операции, прерванные посреди работы, нельзя считать ни выполненными, ни невыполненными: сначала проверяем."""
    with store.lock:
        q = store.queue
        if not q:
            return
        for blob in q.get("accounts", {}).values():
            for it in blob.get("items", []):
                if it["status"] == IS.PROCESSING:
                    it["status"] = IS.PENDING
                    it["verify"] = True
            if blob.get("status") in ("running", "error"):
                blob["status"] = "pending"
        q["state"] = "resuming"
        store.save_queue()


def account_stats(store: Store, aid: str) -> dict:
    items = store.queue_items(aid)
    blob = store.queue_account(aid) or {}
    chats = store.chats(aid)
    kept = blob.get("kept") if blob else sum(1 for c in chats if store.decision(aid, c.key) == "keep" or c.protected)
    st = {
        "found": blob.get("found", len(chats)), "kept": kept,
        "deleted_personal": 0, "deleted_bots": 0, "left_groups": 0, "left_channels": 0,
        "skipped": 0, "errors": 0, "remaining": 0, "dry_ok": 0,
    }
    for it in items:
        s, t = it["status"], it["type"]
        if s == IS.DONE:
            if t == CT.BOT:
                st["deleted_bots"] += 1
            elif t == CT.GROUP:
                st["left_groups"] += 1
            elif t == CT.CHANNEL:
                st["left_channels"] += 1
            else:
                st["deleted_personal"] += 1
        elif s in (IS.SKIPPED, IS.NOT_FOUND):
            st["skipped"] += 1
        elif s == IS.ERROR:
            st["errors"] += 1
        elif s in (IS.PENDING, IS.PROCESSING):
            st["remaining"] += 1
        elif s == IS.DRY_OK:
            st["dry_ok"] += 1
    return st


def overall_stats(store: Store, aids: Iterable[str] | None = None) -> dict:
    total: dict = {}
    for aid in (aids if aids is not None else [a.id for a in store.accounts]):
        for k, v in account_stats(store, aid).items():
            total[k] = total.get(k, 0) + v
    return total


STAT_LABELS = [
    ("found", "Всего найдено"), ("kept", "Сохранено"), ("deleted_personal", "Удалено личных переписок"),
    ("deleted_bots", "Удалено ботов"), ("left_groups", "Покинуто групп"), ("left_channels", "Покинуто каналов"),
    ("skipped", "Пропущено"), ("errors", "Ошибок"), ("remaining", "Осталось необработанных"),
]


def apply_legacy_hints(store: Store, aid: str) -> int:
    """Переносит отметки «оставить» из v4.19: только при однозначном совпадении названия в том же списке."""
    from .util import norm_title
    hints = store.legacy_hints(aid)
    if not hints:
        return 0
    chats = store.chats(aid)
    keep_keys, left = [], []
    for h in hints:
        nt = norm_title(h.get("title"))
        cand = [c for c in chats if c.list == h.get("list") and norm_title(c.title) == nt]
        if len(cand) == 1 and cand[0].identity == "peer":
            if store.decision(aid, cand[0].key) is None:
                keep_keys.append(cand[0].key)
        elif not cand:
            left.append(h)  # возможно, этот чат появится при следующем сканировании
        # несколько совпадений — решение за пользователем (остаётся «Требует проверки»)
    if keep_keys:
        store.set_decisions(aid, keep_keys, "keep")
    store.set_legacy_hints(aid, left)
    return len(keep_keys)
