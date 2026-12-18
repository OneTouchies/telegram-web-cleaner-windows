"""Движок 1.0.0: сканирование списков и очистка по алгоритму «фиксированный слот» (ТЗ, раздел 7).

Главные правила безопасности:
  * диалог определяется по уникальному peer id из data-peer-id, название и превью — только дополнительная проверка;
  * координаты берутся заново перед каждым действием, старые никогда не используются;
  * удаление подтверждается только после проверки типа меню и окна, успех — только после исчезновения строки;
  * при любом сомнении операция отменяется, а чат остаётся нетронутым.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from .classify import (ACTION_LABEL, CANCEL_RX, OWNER_ACTIONS, POPUP_TITLE_RX, REQUIRED_ACTION, SERVICE_PEER_IDS,
                       action_matches_type, choose_menu_action, classify_peer, forbidden_reason, is_also_checkbox,
                       item_labels, match_action, type_from_action)
from .diagnostics import save_menu_diagnostic
from .events import EventBus, OpAborted, ProfileError, RunControl, StopRequested
from .models import CT, IS, LIST_LABEL, LK, STAGES, TYPE_LABEL, ChatRecord, make_key
from .settings import Settings
from .store import Store
from .util import norm_text, norm_title, now_iso, short
from .webk import WebK, row_at

MAX_ATTEMPTS = 2  # сколько раз за запуск пробуем один и тот же диалог, если строка не исчезла

_SAVED_TITLE_RX = re.compile(r"^(saved messages|избранное)$", re.I)


@dataclass
class Ctx:
    """Всё, что нужно движку для работы с одним аккаунтом."""
    store: Store
    bus: EventBus
    ctl: RunControl
    s: Settings
    aid: str
    wk: WebK
    me: Optional[int] = None
    run_id: str = ""
    dry_run: bool = False
    consec_errors: int = 0
    done_count: int = 0
    cur: dict = field(default_factory=dict)

    @property
    def num(self) -> int:
        return self.store.account_number(self.aid)

    def say(self, text: str, level: str = "info") -> None:
        self.bus.log(f"Аккаунт {self.num} — {text}", self.aid, level)

    def remaining(self) -> int:
        return sum(1 for it in self.store.queue_items(self.aid) if it["status"] in (IS.PENDING, IS.PROCESSING))

    def panel(self, op: str = "", chat: str = "", stage: str = "", left=None, done=None) -> None:
        self.wk.live(panel={"account": f"Аккаунт {self.num} · {self.store.account_name(self.aid)}", "op": op,
                            "chat": chat, "stage": stage, "done": self.done_count if done is None else done,
                            "left": self.remaining() if left is None else left})

    def stage(self, idx: int) -> None:
        name = STAGES[idx]
        self.bus.emit("stage", self.aid, key=self.cur.get("key"), idx=idx, name=name, title=self.cur.get("title", ""))
        self.panel(self.cur.get("op", ""), self.cur.get("title", ""), f"{idx + 1}/{len(STAGES)} · {name}")


def _safe(fn: Callable, *a):
    try:
        return fn(*a)
    except StopRequested:
        raise
    except Exception:
        return None


# ====================================================================================== СКАНИРОВАНИЕ
def build_record(row: dict, lst: str, scan_no: int, me: Optional[int]) -> ChatRecord:
    pid = row.get("pid")
    try:
        peer_id = int(pid) if pid not in (None, "") else None
    except (TypeError, ValueError):
        peer_id = None
    cl = classify_peer(peer_id, row.get("info"), me)
    title = row.get("title") or ""
    if cl["type"] not in (CT.SAVED, CT.SERVICE) and _SAVED_TITLE_RX.match(norm_text(title)):
        cl.update(type=CT.SAVED, protected=True, subtype="saved", source=cl["source"] or "title")  # страховка без внутреннего кэша
    return ChatRecord(
        key=make_key(peer_id, lst, title), peer_id=peer_id, list=lst, type=cl["type"], title=title,
        preview=row.get("preview") or "", subtype=cl["subtype"], username=cl["username"], owner=cl["owner"],
        type_source=cl["source"], identity="peer" if peer_id is not None else "weak", protected=cl["protected"],
        pinned=bool(row.get("pinned")), muted=bool(row.get("muted")), scan_no=scan_no)


def probe_type(ctx: Ctx, row: dict) -> Optional[str]:
    """Тип по контекстному меню (только чтение: пункты не нажимаются). Нужен, если Web K не отдаёт тип группы/канала."""
    wk = ctx.wk
    pid = str(row["pid"])
    try:
        wk.click(row["pt"], right=True)
        m = wk.wait_for(lambda: _menu_for(wk, pid), ctx.s.menu_timeout_sec)
        if not m:
            return None
        for it in m["items"]:
            for lab in item_labels(it):
                a = match_action(lab)
                if a:
                    return type_from_action(a, int(pid))
        return None
    finally:
        wk.close_menu()


def scan_list(ctx: Ctx, lst: str, scan_no: int) -> tuple[int, bool]:
    """Прокручивает один список сверху вниз. Каждый найденный диалог сразу попадает в хранилище и в таблицу."""
    wk, s, store, aid = ctx.wk, ctx.s, ctx.store, ctx.aid
    label = LIST_LABEL[lst]
    wk.scroll(to="top")
    wk.idle(s.scan_scroll_pause_sec)
    seen: set[str] = set()
    stable, last_sh, steps, search_fixes = 0, -1, 0, 0
    while True:
        ctx.ctl.checkpoint()
        snap = wk.snapshot(types=True, visible=True)
        _expect_mode(snap, lst, label)
        if snap.get("search") and search_fixes < 3:  # открыт поиск — его строки чатами не считаются
            search_fixes += 1
            wk.press("Escape")
            wk.idle(0.5)
            continue
        me = snap.get("me") or ctx.me
        new_here = 0
        for row in snap.get("rows", []):
            pid = row.get("pid")
            if not pid or pid in seen:
                continue
            seen.add(pid)
            rec = build_record(row, lst, scan_no, me)
            if (rec.type == CT.UNKNOWN and rec.identity == "peer" and s.probe_types_if_needed and row.get("hit")):
                t = probe_type(ctx, row)
                if t and t != CT.UNKNOWN:
                    rec.type, rec.type_source = t, "menu"
            is_new = store.upsert_chat(aid, rec)
            ctx.bus.emit("chat_found", aid, chat=rec.to_dict(), new=is_new)
            new_here += 1
            if s.scan_dwell_ms:
                wk.live(peer=int(pid))
                ctx.panel(f"Сканирование: {label}", rec.title, f"найдено: {len(seen)}", left="—", done=len(seen))
                wk.idle(s.scan_dwell_ms / 1000.0)
        store.flush_chats()
        ctx.bus.emit("scan_progress", aid, lst=lst, count=len(seen))
        sc = snap.get("sc")
        if not sc:
            ctx.say(f"{label} — контейнер прокрутки не распознан; сканирование помечено неполным.", "warn")
            return len(seen), False
        if sc.get("atBottom"):
            stable = stable + 1 if (new_here == 0 and sc.get("sh") == last_sh) else 0
            last_sh = sc.get("sh")
            if stable >= 3:  # дно, новых строк нет: Web K догрузил всё
                return len(seen), True
            wk.idle(0.8)
            continue
        stable, last_sh = 0, sc.get("sh")
        wk.scroll(by=max(80, int(sc.get("ch", 400) * 0.8)))
        wk.idle(s.scan_scroll_pause_sec)
        steps += 1
        if steps > 20000:
            return len(seen), False


def scan_account(ctx: Ctx, protect=()) -> dict:
    """Основной список и архив сканируются отдельно (ТЗ, раздел 4)."""
    wk, store, aid = ctx.wk, ctx.store, ctx.aid
    scan_no = store.begin_scan(aid)
    wk.dismiss_all()
    _safe(wk.close_archive)
    wk.ensure_all_folder()
    ctx.say("основной список — начинаю сканирование.")
    n_main, ok_main = scan_list(ctx, LK.MAIN, scan_no)
    store.end_list_scan(aid, LK.MAIN, n_main, ok_main)
    ctx.say(f"основной список — найдено диалогов: {n_main}.")
    ctx.ctl.checkpoint()
    present, n_arch, ok_arch = wk.open_archive(), 0, True
    if present:
        ctx.say("архив — начинаю сканирование.")
        try:
            n_arch, ok_arch = scan_list(ctx, LK.ARCHIVE, scan_no)
        finally:
            if not wk.close_archive():
                ok_arch = False
                ctx.say("архив не удалось штатно закрыть; сканирование неполное.", "warn")
        ctx.say(f"архив — найдено диалогов: {n_arch}.")
    else:
        cached = [c for c in store.chats(aid) if c.list == LK.ARCHIVE and c.key not in set(protect)]
        archive_row = (wk.snapshot() or {}).get("archiveRow")
        if cached or archive_row:
            ok_arch = False
            n_arch = len(cached)
            reason = (
                f"в хранилище осталось {n_arch} прежних архивных записей"
                if cached else
                "строка Archived Chats видна, но перейти внутрь архива не удалось"
            )
            ctx.say(f"архив не подтверждён: {reason}. Сохраняю прежние данные; сканирование неполное.", "warn")
        else:
            # Empty is accepted only when the Telegram main-list snapshot
            # positively reports no Archived Chats folder row and no cached
            # archive records remain. This is stricter than a generic open failure.
            ctx.say("строка архива не найдена и прежних архивных записей нет — архив подтверждён как пустой.", "warn")
    store.end_list_scan(aid, LK.ARCHIVE, n_arch, ok_arch, present)
    complete = ok_main and ok_arch
    gone = store.finish_scan(aid, scan_no, protect_keys=protect) if complete else 0
    if not complete:
        ctx.say("сканирование неполное — записи прошлых проходов не удаляются.", "warn")
    store.update_account(aid, last_scan=now_iso())
    wk.live(peer=None, panel=None, slot=None)
    res = {"main": n_main, "archive": n_arch, "archive_present": present, "complete": complete, "gone": gone,
           "scan_no": scan_no}
    ctx.bus.emit("scan_done", aid, **res)
    return res


# ====================================================================================== ОЧИСТКА
def _expect_mode(snap: dict, lst: str, label: str) -> None:
    if not snap.get("ok") or snap.get("mode") != lst:
        raise ProfileError(f"Список «{label}» не отображается (на экране: {snap.get('mode') or 'ничего'}).",
                           restartable=True)


def _menu_for(wk: WebK, pid_s: str) -> Optional[dict]:
    m = wk.menu()
    return m if m.get("open") and m.get("targets") == [pid_s] else None


def _delete_popup(wk: WebK) -> Optional[dict]:
    p = wk.popup()
    return p if p.get("open") and p.get("isDelete") else None


def _title_ok(title: str, desc: str) -> bool:
    nt, nd = norm_title(title), norm_title(desc)
    return (nt in nd) if nt else (bool(title) and title in desc)


def _locate_ready(ctx: Ctx, pid: int) -> dict:
    for _ in range(2):
        loc = ctx.wk.locate(pid)
        if loc.get("count", 0) > 1:
            raise OpAborted("Несколько строк с одним ID — неоднозначно, операция не выполняется")
        if loc.get("count") == 1 and loc.get("inView") and loc.get("hit") and not loc.get("menuOpen"):
            return loc
        ctx.wk.idle(0.8, soft=False)
    raise OpAborted("Строка не найдена или недоступна для клика")


def _row_gone(ctx: Ctx, pid: int, lst: str) -> bool:
    """Проверяет исходный DOM-контейнер списка, а не только текущий видимый экран."""
    for _ in range(2):
        state = ctx.wk.peer_presence(pid, lst)
        if not state.get("ready") or state.get("count") != 0:
            return False
        ctx.wk.idle(0.5, soft=False)
    return True


def _set_check(ctx: Ctx, index: int, want: bool) -> dict:
    wk = ctx.wk
    p = wk.popup()
    if not p.get("open") or index >= len(p.get("checks", [])):
        raise OpAborted("Окно подтверждения изменилось при переключении флажка")
    c = p["checks"][index]
    if c["checked"] == want:
        return p
    wk.click(c["box"] if c["box"].get("ok") else c["row"])
    wk.idle(0.35, soft=False)
    p = wk.popup()
    if not p.get("open") or index >= len(p.get("checks", [])):
        raise OpAborted("Окно подтверждения пропало при переключении флажка")
    if p["checks"][index]["checked"] != want:
        wk.call("toggleCheck", {"index": index})  # запасной способ, если щелчок мыши не переключил
        wk.idle(0.3, soft=False)
        p = wk.popup()
        if not p.get("open") or p["checks"][index]["checked"] != want:
            raise OpAborted("Не удалось переключить флажок в окне подтверждения")
    return p


def _validate_popup(ctx: Ctx, action: str, title: str, pop: dict) -> None:
    if pop.get("count", 1) != 1:
        raise OpAborted("Открыто несколько окон одновременно")
    if not POPUP_TITLE_RX[action].search(norm_text(pop.get("title", ""))):
        raise OpAborted(f"Тип окна не совпадает: «{pop.get('title', '')}», ожидалось окно для действия "
                        f"«{ACTION_LABEL[action]}»")
    if ctx.s.strict_popup_title_check and not _title_ok(title, pop.get("desc", "")):
        raise OpAborted("Название чата в окне подтверждения не совпадает со строкой — отмена")


def _ensure_checkboxes(ctx: Ctx, rec: Optional[ChatRecord], action: str, pop: dict) -> dict:
    s = ctx.s
    checks = pop.get("checks", [])
    idx: Optional[int] = None
    if action == "delete_chat":
        idx = next((i for i, c in enumerate(checks) if is_also_checkbox(c["label"])), None)
        if idx is None:
            if s.require_delete_for_both:
                raise OpAborted("Telegram не предлагает «Also delete for …»: удаление у обеих сторон невозможно; чат не тронут")
            ctx.say("флажка «удалить и у собеседника» нет; по настройке допускается локальное удаление.", "warn")
        else:
            pop = _set_check(ctx, idx, True)
        for i, c in enumerate(pop["checks"]):  # прочие флажки нам не нужны
            if i != idx and c["checked"]:
                pop = _set_check(ctx, i, False)
    else:  # выход из группы или канала: «удалить для всех» должно быть выключено
        if any(is_also_checkbox(c["label"]) for c in checks):
            raise OpAborted("В окне выхода из группы/канала неожиданный флажок «Also delete for…»")
        for i in range(len(checks)):
            if pop["checks"][i]["checked"]:
                pop = _set_check(ctx, i, False)
    final = wk_popup = ctx.wk.popup()
    if not final.get("open") or not final.get("isDelete"):
        raise OpAborted("Окно подтверждения пропало")
    if action == "delete_chat" and idx is not None and not wk_popup["checks"][idx]["checked"]:
        raise OpAborted("Флажок «Also delete for …» не включён")
    if action != "delete_chat" and any(c["checked"] for c in final.get("checks", [])):
        raise OpAborted("В окне выхода остался включённый флажок — отмена")
    return final


def _hist(ctx: Ctx, it: dict, result: str, st: dict, reason: str, t0: float) -> None:
    ctx.store.log_history({
        "run_id": ctx.run_id, "account_id": ctx.aid, "account": ctx.num, "key": it["key"], "peer_id": it.get("peer_id"),
        "title": ctx.cur.get("title") or it.get("title", ""), "type": it.get("type"), "list": it.get("list"),
        "action": st.get("action", ""), "result": result, "reason": reason,
        "stage": STAGES[st["reached"]] if st.get("reached", -1) >= 0 else "", "dry_run": ctx.dry_run,
        "seconds": round(time.monotonic() - t0, 1)})


_CLASS = {CT.PERSONAL: "delete", CT.BOT: "delete", CT.GROUP: "leave", CT.CHANNEL: "leave"}


def _resolve_type(ctx: Ctx, pid: int, queue_type: str) -> tuple[str, str]:
    """Актуальный тип диалога прямо перед действием (ТЗ 5.2, раздел 2).

    Берётся из внутренних данных Web K. Если они недоступны — остаётся тип из очереди, определённый при сканировании.
    Тип «личный ↔ бот» и «группа ↔ канал» уточняется по живым данным; переход между «удалить чат» и «покинуть»
    (например, из личного в группу) означает, что очередь устарела: операция отменяется.
    """
    try:
        info = (ctx.wk.peer_info(pid) or {}).get("info")
    except ProfileError:
        raise
    except Exception:
        info = None
    live = classify_peer(pid, info, ctx.me)
    if live["source"] != "internal":
        return queue_type, "очередь"
    lt = live["type"]
    if lt in (CT.SAVED, CT.SERVICE):
        raise OpAborted("Защищённый диалог (Избранное или служебный чат)", status="skipped")
    if lt == queue_type:
        return lt, "данные Web K"
    if lt in _CLASS and _CLASS.get(lt) == _CLASS.get(queue_type):
        ctx.say(f"тип уточнён: в очереди «{TYPE_LABEL.get(queue_type, queue_type)}», сейчас «{TYPE_LABEL.get(lt, lt)}» — "
                f"действие выбирается по актуальному типу.", "warn")
        return lt, "данные Web K"
    raise OpAborted(f"Тип диалога изменился: в очереди «{TYPE_LABEL.get(queue_type, queue_type)}», сейчас "
                    f"«{TYPE_LABEL.get(lt, lt)}» — очередь устарела, операция отменена.")


def _labels(items: list[dict], limit: int = 14) -> str:
    out = []
    for x in items[:limit]:
        labs = item_labels(x)
        out.append((labs[0] if labs else "<без подписи>")[:50])
    more = f" … (+{len(items) - limit})" if len(items) > limit else ""
    return ", ".join(out) + more if out else "пункты не прочитаны"


def _chat_menu_for(wk: WebK, pid_s: str) -> Optional[dict]:
    """Меню шапки принимается только если открыт именно этот чат и ни одна строка списка не держит своё контекстное меню."""
    m = wk.menu()
    if not (m.get("open") and not m.get("targets")):
        return None
    st = wk.chat_state()
    return m if st.get("peer") == pid_s and not st.get("conflict") else None


def _probe(ctx: Ctx, level: int, where: str, m: Optional[dict], choice=None, **extra) -> dict:
    """Снимок открытого меню для диагностики. Вызывается только при неудаче уровня, пока меню ещё на экране."""
    pr: dict = {"level": level, "where": where, "opened": bool(m), **extra}
    if choice is not None:
        pr["recognised"] = [{"label": a, "action": b} for a, b in choice.seen]
    try:
        if m:
            d = ctx.wk.menu_dump()
            pr["dump"] = d
            pr["shot"] = ctx.wk.menu_screenshot(d)
        else:
            pr["page"] = ctx.wk.diagnose()
    except ProfileError:
        raise
    except Exception as e:
        pr["error"] = str(e)[:200]
    return pr


def _menu_fail(ctx: Ctx, pid: int, title: str, queue_type: str, live_type: str, reason: str, probes: list[dict]) -> OpAborted:
    """Уровень 3: сохранить диагностику, записать причину в журнал и вернуть ошибку операции."""
    path = save_menu_diagnostic(ctx.store.dirs["diagnostics"], account_no=ctx.num, pid=pid, title=title,
                                queue_type=queue_type, live_type=live_type, reason=reason, probes=probes,
                                keep=ctx.s.diagnostics_keep)
    full = reason + (f" Диагностика сохранена: {path}." if path else " Диагностику сохранить не удалось.")
    ctx.say(full, "error")
    return OpAborted(full)


def delete_one(ctx: Ctx, it: dict, row: dict) -> str:
    """Удаляет (или покидает) один диалог. Возвращает 'done' или 'dry_ok'; бросает OpAborted, если ничего не удалено."""
    wk, s, store, aid = ctx.wk, ctx.s, ctx.store, ctx.aid
    key, pid = it["key"], int(it["peer_id"])
    title = row.get("title") or it.get("title", "")
    ctx.cur = {"key": key, "title": title, "op": ""}
    st = {"reached": -1, "action": "", "confirmed": False}
    t0 = time.monotonic()
    store.update_item(aid, key, status=IS.PROCESSING, attempts=int(it.get("attempts", 0)) + 1, error="", detail="",
                      stage=STAGES[0])
    try:
        res = _delete_steps(ctx, it, row, pid, title, st)
    except OpAborted as e:
        _safe(wk.dismiss_all)
        _hist(ctx, it, e.status, st, e.reason, t0)
        raise
    except StopRequested:
        _safe(wk.dismiss_all)
        if not st["confirmed"]:  # до подтверждения ничего не изменилось — вернуть пункт в очередь
            store.update_item(aid, key, status=IS.PENDING, stage="")
        raise
    _hist(ctx, it, res, st, "", t0)
    return res


def _delete_steps(ctx: Ctx, it: dict, row: dict, pid: int, title: str, st: dict) -> str:
    wk, s, store, aid = ctx.wk, ctx.s, ctx.store, ctx.aid
    key, pid_s, ctype = it["key"], str(pid), it.get("type") or CT.UNKNOWN
    rec = store.get_chat(aid, key)
    lst = it["list"]

    def stage(i: int) -> None:
        st["reached"] = i
        store.update_item(aid, key, stage=STAGES[i])
        ctx.stage(i)

    # 0. Подготовка: защитные проверки до любого клика
    stage(0)
    if (ctx.me and pid == ctx.me) or pid in SERVICE_PEER_IDS or (rec and (rec.protected or rec.type in (CT.SAVED, CT.SERVICE))):
        raise OpAborted("Защищённый диалог (Избранное или служебный чат)", status="skipped")
    if store.decision(aid, key) == "keep":
        raise OpAborted("Отмечен «оставить»", status="skipped")
    if ctype in (CT.UNKNOWN, CT.SAVED, CT.SERVICE):
        raise OpAborted("Тип диалога не определён", status="skipped")
    if str(row.get("pid")) != pid_s:
        raise OpAborted("Строка не соответствует цели очереди")
    if norm_title(title) != norm_title(it.get("title", "")):
        ctx.say(f"название изменилось: «{short(it.get('title', ''), 40)}» → «{short(title, 40)}» (ID тот же).", "warn")
    wk.dismiss_all()  # на экране не должно быть чужих меню и окон

    # 1. Строка найдена — координаты берём заново
    loc = _locate_ready(ctx, pid)
    ctx.say(f"найден чат: {short(title, 60)}.")
    wk.live(peer=pid)
    stage(1)

    # Актуальный тип — до открытия любого меню; действие выбирается только по нему
    live_type, type_src = _resolve_type(ctx, pid, ctype)
    ctype = live_type
    wanted = REQUIRED_ACTION.get(ctype)
    if not wanted:
        raise OpAborted("Тип диалога не определён", status="skipped")
    ctx.say(f"тип диалога: {TYPE_LABEL.get(ctype, ctype).lower()} (источник: {type_src}); нужное действие: "
            f"{ACTION_LABEL[wanted].lower()}.")

    probes: list[dict] = []
    entry, action, via = None, "", ""

    # 2. Уровень 1 — контекстное меню этой строки (класс menu-open у правильного peer id)
    wk.click(loc["pt"], right=True)
    m = wk.wait_for(lambda: _menu_for(wk, pid_s), s.menu_timeout_sec)
    level1_ok = False
    if m:
        ctx.say("контекстное меню открыто.")
        stage(2)
        choice = choose_menu_action(m["items"], ctype)
        if choice.ok:
            entry, action, via, level1_ok = choice.entry, choice.action, "контекстное меню", True
        else:
            ctx.say(f"в контекстном меню нужного пункта нет. Пункты: {_labels(m['items'])}.", "warn")
            probes.append(_probe(ctx, 1, "контекстное меню", m, choice))
            if choice.problem == "owner":
                raise OpAborted("Telegram предлагает Delete Group/Delete Channel — это удаление сообщества, действие запрещено.", status="skipped")
            if choice.problem == "mismatch":
                seen = ", ".join(f"«{a}»" for a, _ in choice.seen)
                raise _menu_fail(ctx, pid, title, it.get("type") or "", ctype,
                                 f"Тип «{TYPE_LABEL.get(ctype, ctype)}» не совпадает с пунктами меню: {seen}.", probes)
    else:
        ctx.say("контекстное меню не открылось для нужной строки.", "warn")
        probes.append(_probe(ctx, 1, "контекстное меню", None))

    # Уровень 2 — меню в шапке открытого чата
    if not level1_ok:
        if not s.header_menu_fallback:
            raise _menu_fail(ctx, pid, title, it.get("type") or "", ctype,
                             f"В контекстном меню нет действия «{ACTION_LABEL[wanted]}», поиск в меню чата отключён.", probes)
        wk.dismiss_all()
        ctx.say("ищу действие в меню открытого чата.")
        loc = _locate_ready(ctx, pid)  # координаты снова берутся заново
        cs = wk.open_chat(pid, loc["pt"], s.popup_timeout_sec)
        if not cs:
            probes.append({"level": 2, "where": "меню чата", "opened": False, "error": "чат не открылся",
                           "page": wk.diagnose()})
            raise _menu_fail(ctx, pid, title, it.get("type") or "", ctype,
                             "Не удалось открыть выбранный чат, чтобы найти действие в его меню.", probes)
        ctype, _src = _resolve_type(ctx, pid, ctype)  # ID и тип проверяются ещё раз уже на открытом чате
        wanted = REQUIRED_ACTION.get(ctype) or wanted
        ctx.say(f"чат открыт: ID {pid_s}, тип {TYPE_LABEL.get(ctype, ctype).lower()} (источник ID: "
                f"{'шапка чата' if cs.get('source') == 'topbar' else 'активная строка списка'}).")
        btn = wk.header_button()
        if not btn:
            probes.append({"level": 2, "where": "меню чата", "opened": False, "error": "кнопка меню в шапке не найдена",
                           "page": wk.diagnose()})
            raise _menu_fail(ctx, pid, title, it.get("type") or "", ctype,
                             "В шапке открытого чата не найдена кнопка дополнительных действий.", probes)
        wk.click(btn["pt"])
        m = wk.wait_for(lambda: _chat_menu_for(wk, pid_s), s.menu_timeout_sec)
        if not m:
            probes.append({"level": 2, "where": "меню чата", "opened": False, "error": "меню шапки не открылось",
                           "header_button": btn, "page": wk.diagnose()})
            raise _menu_fail(ctx, pid, title, it.get("type") or "", ctype,
                             "Меню в шапке открытого чата не открылось или относится не к этому чату.", probes)
        ctx.say("меню открытого чата открыто.")
        stage(2)
        choice = choose_menu_action(m["items"], ctype)
        if not choice.ok:
            ctx.say(f"в меню чата нужного пункта нет. Пункты: {_labels(m['items'])}.", "warn")
            probes.append(_probe(ctx, 2, "меню чата", m, choice, header_button=btn))
            if choice.problem == "owner":
                raise OpAborted("Telegram предлагает Delete Group/Delete Channel — это удаление сообщества, действие запрещено.", status="skipped")
            first = next((p for p in probes if p["level"] == 1 and p.get("dump")), None)
            ctx_labels = _labels(first["dump"]["items"]) if first else "меню не открылось"
            raise _menu_fail(ctx, pid, title, it.get("type") or "", ctype,
                             f"Действие «{ACTION_LABEL[wanted]}» не найдено ни в контекстном меню, ни в меню чата. "
                             f"Контекстное меню: {ctx_labels}. Меню чата: {_labels(m['items'])}.", probes)
        entry, action, via = choice.entry, choice.action, "меню открытого чата"

    # 3. Тип действия по пункту меню и его согласованность с типом диалога
    st["action"] = action
    ctx.cur["op"] = ACTION_LABEL[action]
    if action in OWNER_ACTIONS:
        raise OpAborted("Telegram предлагает Delete Group/Delete Channel — это удаление сообщества, действие запрещено.", status="skipped")
    if not action_matches_type(action, ctype):
        raise OpAborted(f"Тип «{TYPE_LABEL.get(ctype, ctype)}» не совпадает с пунктом меню «{(item_labels(entry) or [''])[0]}»")
    bad = next((forbidden_reason(lab) for lab in item_labels(entry) if forbidden_reason(lab)), "")
    if bad:  # последняя страховка: блокировка, очистка истории, архив, папки и т.п. не нажимаются никогда
        raise OpAborted(f"Выбранный пункт меню относится к запрещённым действиям ({bad}) — операция отменена.")
    ctx.say(f"тип: {TYPE_LABEL.get(ctype, ctype).lower()}; действие: {ACTION_LABEL[action].lower()}; пункт найден: {via}; "
            f"«{(item_labels(entry) or [''])[0]}».")
    stage(3)
    wk.click(entry["pt"])

    # 4. Окно подтверждения: тип окна, название чата, флажки
    pop = wk.wait_for(lambda: _delete_popup(wk), s.popup_timeout_sec)
    if not pop:
        raise OpAborted("Окно подтверждения не появилось")
    _validate_popup(ctx, action, title, pop)
    pop = _ensure_checkboxes(ctx, rec, action, pop)
    _validate_popup(ctx, action, title, pop)
    stage(4)
    if ctx.dry_run:
        wk.cancel_popup()
        wk.live(peer=None)
        stage(8)
        ctx.say(f"проверка без удаления пройдена: {short(title, 60)}.")
        store.update_item(aid, key, status=IS.DRY_OK, detail="Проверено без удаления", error="", verify=False)
        return IS.DRY_OK

    # безопасная точка до необратимого шага: СТОП, ПАУЗА и ПРОПУСТИТЬ
    try:
        ctx.ctl.checkpoint(soft=True)
    except (StopRequested, Exception):
        _safe(wk.dismiss_all)
        raise
    if ctx.ctl.take_skip():
        raise OpAborted("Пропущено пользователем", status="skipped")
    wk.idle(s.action_delay_sec, soft=False)
    pop = wk.popup()
    if not (pop.get("open") and pop.get("isDelete")):
        raise OpAborted("Окно подтверждения пропало перед нажатием")
    _validate_popup(ctx, action, title, pop)
    current_decision = store.decision(aid, key)
    queue_now = store.queue_item(aid, key) or {}
    if current_decision != it.get("decision") or queue_now.get("status") != IS.PROCESSING:
        _safe(wk.dismiss_all)
        raise OpAborted("Решение или статус очереди изменился во время операции; финальное подтверждение отменено.", status="skipped")
    # Повторно выставляем и проверяем чекбоксы прямо перед необратимой кнопкой.
    pop = _ensure_checkboxes(ctx, rec, action, pop)
    _validate_popup(ctx, action, title, pop)
    btns = [b for b in pop.get("buttons", []) if not b.get("disabled")]
    confirm = [b for b in btns if b.get("danger") and not CANCEL_RX.match(norm_text(b.get("text", "")))]
    if len(confirm) != 1:
        raise OpAborted("Не удалось однозначно определить кнопку подтверждения")

    # 5. Подтверждение (после клика операция необратима — прерывать можно только жёсткой остановкой)
    st["confirmed"] = True
    wk.click(confirm[0]["pt"])
    stage(5)
    if not wk.wait_for(lambda: not wk.popup().get("open"), s.popup_timeout_sec):
        st["confirmed"] = False
        raise OpAborted("Окно подтверждения не закрылось после нажатия", status="retry")
    ctx.say("подтверждение Telegram получено.")
    stage(6)

    # 7. Исходный диалог исчез (проверяем именно этот peer id)
    gone = wk.wait_for(lambda: _row_gone(ctx, pid, lst), s.disappear_timeout_sec, interval=0.3)
    if not gone and s.disappear_recheck_sec > 0:
        ctx.say("строка ещё в исходном списке — проверяю повторно.", "warn")
        gone = wk.wait_for(lambda: _row_gone(ctx, pid, lst), s.disappear_recheck_sec, interval=1.0)
    if not gone:
        raise OpAborted("Строка не исчезла после подтверждения — результат не подтверждён", status="retry")
    wk.live(peer=None)  # рамка гаснет сразу
    stage(7)
    stage(8)
    verb = {"delete_chat": "Чат успешно удалён", "leave_group": "Группа покинута", "delete_group": "Группа покинута",
            "leave_channel": "Канал покинут", "delete_channel": "Канал покинут"}[action]
    ctx.say(f"{verb}: {short(title, 60)}.")
    store.update_item(aid, key, status=IS.DONE, detail=ACTION_LABEL[action], error="", verify=False, done_at=now_iso())
    return "done"


class Slot:
    """Фиксированная область: координата y первой строки списка и высота одной строки."""

    def __init__(self, y: float, h: float):
        self.y, self.h = y, h


def _draw_slot(ctx: Ctx, sc: Optional[dict], slot: Slot) -> None:
    if sc:
        r = sc["rect"]
        ctx.wk.live(slot={"x": r["x"], "y": slot.y - slot.h / 2, "w": r["w"], "h": slot.h})


def _advance(ctx: Ctx, slot: Slot) -> None:
    """Прокрутить список на одну строку; если дальше некуда (низ списка) — сдвинуть слот вниз на строку."""
    r = ctx.wk.scroll(by=slot.h)
    if not (r.get("ok") and (r.get("after", 0) - r.get("before", 0)) > 1):
        slot.y += slot.h
    ctx.wk.idle(ctx.s.skip_interval_sec)


def _on_abort(ctx: Ctx, it: dict, e: OpAborted) -> None:
    store, aid = ctx.store, ctx.aid
    cur = store.queue_item(aid, it["key"]) or it
    if e.status == "skipped":
        status = IS.SKIPPED
    elif e.status == "retry":
        status = IS.PENDING if int(cur.get("attempts", 0)) < MAX_ATTEMPTS else IS.ERROR
    else:
        status = IS.ERROR
    store.update_item(aid, it["key"], status=status, error=e.reason, stage="", verify=(e.status == "retry"))
    ctx.bus.emit("item_update", aid, key=it["key"], status=status, error=e.reason)
    ctx.say(f"{short(ctx.cur.get('title', ''), 40)} — {e.reason}", "warn" if status != IS.ERROR else "error")


def clean_list(ctx: Ctx, lst: str) -> None:
    wk, s, store, aid = ctx.wk, ctx.s, ctx.store, ctx.aid
    label = LIST_LABEL[lst]

    def pend_count() -> int:
        return sum(1 for it in store.queue_items(aid) if it["list"] == lst and it["status"] == IS.PENDING)

    for pass_no in range(1, s.max_passes + 1):
        n = pend_count()
        if not n:
            return
        ctx.say(f"{label} — проход {pass_no}, целей в очереди: {n}.")
        wk.scroll(to="top")
        wk.idle(0.6)
        snap = wk.snapshot(visible=True)
        _expect_mode(snap, lst, label)
        rows = snap.get("rows", [])
        if not rows:
            raise ProfileError(
                f"{label} не вернул ни одной строки, хотя в очереди есть {n} целей. "
                "Нельзя считать ошибку DOM пустым списком; профиль остановлен без дальнейших действий.",
                restartable=True
            )
        slot = Slot(rows[0]["pt"]["y"], rows[0]["rect"]["h"])
        seen: set[int] = set()
        bottom_waits = 0
        while True:
            ctx.ctl.checkpoint()
            snap = wk.snapshot(visible=True)
            if snap.get("mode") != lst:
                if lst == LK.ARCHIVE and snap.get("mode") == "main":
                    ctx.say("архив закрылся (в нём больше нет диалогов).")
                    return
                _expect_mode(snap, lst, label)
            sc = snap.get("sc")
            _draw_slot(ctx, sc, slot)
            if sc and sc.get("atBottom") and slot.y >= sc["rect"]["y"] + sc["rect"]["h"] - 4:
                break  # слот ушёл за нижнюю границу списка — проход закончен
            row = row_at(snap.get("rows", []), slot.y)
            if row is None:
                if sc and not sc.get("atBottom"):
                    _advance(ctx, slot)
                    continue
                if bottom_waits < 1:  # Web K мог ещё не догрузить следующие диалоги
                    bottom_waits += 1
                    wk.idle(1.5)
                    continue
                break
            bottom_waits = 0
            try:
                pid = int(row["pid"])
            except (TypeError, ValueError):
                _advance(ctx, slot)
                continue
            it = store.queue_item(aid, f"p{pid}")
            if pid in seen or not it or it["status"] != IS.PENDING or it["list"] != lst:
                seen.add(pid)  # сохранённый чат или диалог вне очереди — не трогаем, листаем на одну строку
                _advance(ctx, slot)
                continue
            ctx.say(f"{label} — проверяю строку: {short(row.get('title', ''), 50)}.")
            try:
                if ctx.ctl.take_skip():
                    raise OpAborted("Пропущено пользователем", status="skipped")
                res = delete_one(ctx, it, row)
            except OpAborted as e:
                wk.live(peer=None)
                _on_abort(ctx, it, e)
                seen.add(pid)
                if e.status in ("error", "retry"):
                    ctx.consec_errors += 1
                    if ctx.consec_errors >= s.max_consecutive_errors:
                        raise ProfileError(f"{ctx.consec_errors} ошибок подряд — работа с профилем остановлена. "
                                           f"Последняя: {e.reason}", restartable=True)
                _advance(ctx, slot)
                continue
            ctx.consec_errors = 0
            ctx.done_count += 1
            ctx.bus.emit("item_update", aid, key=it["key"], status=res, error="")
            wk.live(peer=None)
            if res == "done":
                ctx.say(f"{label} — проверяю следующую строку.")
                ctx.ctl.sleep(s.poll_interval_sec)  # список не прокручиваем: следующий чат занял место (ТЗ, п. 8–9)
            else:
                seen.add(pid)
                _advance(ctx, slot)


def _sync_items(ctx: Ctx) -> None:
    """Перед очисткой берём из свежего сканирования актуальные список и название каждого пункта очереди."""
    for it in list(ctx.store.queue_items(ctx.aid)):
        if it["status"] not in (IS.PENDING, IS.PROCESSING):
            continue
        rec = ctx.store.get_chat(ctx.aid, it["key"])
        if rec:
            changed = {}
            for field in ("peer_id", "list", "type", "title", "preview", "owner"):
                if it.get(field) != getattr(rec, field):
                    changed[field] = getattr(rec, field)
            if changed:
                ctx.store.update_item(ctx.aid, it["key"], **changed)


def _finalize(ctx: Ctx, lst: str) -> None:
    for it in list(ctx.store.queue_items(ctx.aid)):
        if it["list"] != lst or it["status"] != IS.PENDING:
            continue
        if it.get("verify"):  # операцию прервал сбой, а при полном проходе строки уже нет — удаление подтверждено
            ctx.store.update_item(ctx.aid, it["key"], status=IS.DONE, verify=False, done_at=now_iso(),
                                  detail="Строки нет в списке после восстановления — удаление подтверждено проверкой",
                                  error="")
            ctx.bus.emit("item_update", ctx.aid, key=it["key"], status=IS.DONE, error="")
        else:
            ctx.store.update_item(ctx.aid, it["key"], status=IS.NOT_FOUND, error="Диалог не найден в списке при очистке")
            ctx.bus.emit("item_update", ctx.aid, key=it["key"], status=IS.NOT_FOUND, error="не найден")


def clean_account(ctx: Ctx) -> None:
    wk, store, aid = ctx.wk, ctx.store, ctx.aid
    _sync_items(ctx)
    ctx.done_count = 0
    wk.dismiss_all()
    _safe(wk.close_archive)
    for lst in (LK.MAIN, LK.ARCHIVE):
        if not any(it["list"] == lst and it["status"] == IS.PENDING for it in store.queue_items(aid)):
            continue
        if lst == LK.ARCHIVE:
            ctx.say("перехожу к архиву.")
            if not wk.open_archive():
                raise ProfileError(
                    "Архив не удалось открыть и подтвердить. Архивные цели не помечаются отсутствующими; "
                    "очистка профиля остановлена.", restartable=True
                )
        else:
            wk.ensure_all_folder()
        try:
            clean_list(ctx, lst)
        finally:
            if lst == LK.ARCHIVE:
                _safe(wk.close_archive)
        _finalize(ctx, lst)
    wk.live(peer=None, panel=None, slot=None)


def verify_cleanup(ctx: Ctx) -> int:
    """Повторное сканирование: выполненные цели не должны быть в списках. Возвращает число «вернувшихся» диалогов."""
    store, aid = ctx.store, ctx.aid
    done = [it["key"] for it in store.queue_items(aid) if it["status"] == IS.DONE]
    res = scan_account(ctx, protect=done)
    if not res.get("complete"):
        raise ProfileError("Проверочное сканирование после очистки неполное; результат профиля требует проверки.",
                           restartable=True)
    back = 0
    for it in list(store.queue_items(aid)):
        if it["status"] != IS.DONE:
            continue
        rec = store.get_chat(aid, it["key"])
        if rec and rec.scan_no == res["scan_no"]:
            back += 1
            store.update_item(aid, it["key"], status=IS.ERROR, error="После очистки диалог снова виден в списке "
                              "(возможно, пришло новое сообщение)")
            ctx.bus.emit("item_update", aid, key=it["key"], status=IS.ERROR, error="снова виден")
            ctx.say(f"после очистки снова виден: {short(rec.title, 50)}.", "warn")
    return back
