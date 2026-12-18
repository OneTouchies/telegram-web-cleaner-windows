"""Оркестратор: рабочий поток, последовательная обработка аккаунтов, управление ходом, ошибки профиля, восстановление."""
from __future__ import annotations

import threading
import traceback
from typing import Callable, Optional

from . import plan
from .engine import Ctx, clean_account, scan_account, verify_cleanup
from .events import EventBus, ProfileError, RestartProfile, RunControl, StopRequested
from .models import IS
from .session import BrowserSession, restore_profile
from .store import Store
from .util import now_iso


class JobAbort(Exception):
    """Работа остановлена из-за ошибки профиля (по решению пользователя или настройке)."""


class Orchestrator:
    def __init__(self, store: Store, bus: EventBus):
        self.store, self.bus = store, bus
        self.ctl = RunControl()
        self.thread: Optional[threading.Thread] = None
        self.kind = ""
        self._lock = threading.Lock()
        self._answer: Optional[str] = None
        self._answer_evt = threading.Event()

    @property
    def settings(self):
        return self.store.settings

    @property
    def busy(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    # ------------------------------------------------------------------ запуск работ
    def _start(self, kind: str, fn: Callable, *args) -> None:
        with self._lock:
            if self.busy:
                raise RuntimeError("Уже выполняется другая операция — дождитесь её завершения или нажмите СТОП.")
            self.ctl.reset()
            self.kind = kind
            self._answer = None
            self._answer_evt.clear()
            self.thread = threading.Thread(target=self._wrap, args=(kind, fn, args), daemon=True, name="tgc-" + kind)
            self.thread.start()

    def _wrap(self, kind: str, fn: Callable, args: tuple) -> None:
        self.bus.emit("job_started", None, job=kind)
        ok, err = True, ""
        try:
            fn(*args)
        except StopRequested:
            ok, err = False, "Остановлено пользователем"
            self.bus.log("Работа остановлена пользователем. Состояние сохранено — очередь можно продолжить.", None, "warn")
        except JobAbort as e:
            ok, err = False, str(e)
            self.bus.log(f"Работа остановлена: {e}", None, "error")
        except Exception as e:  # непредвиденная ошибка не должна пропасть молча
            ok, err = False, f"{type(e).__name__}: {e}"
            self.bus.log(f"Внутренняя ошибка: {err}", None, "error")
            self.bus.log(traceback.format_exc()[-1500:], None, "error")
        finally:
            self.store.flush_chats(force=True)
            self.bus.emit("job_finished", None, job=kind, ok=ok, error=err)

    def start_scan(self, aids: list[str]) -> None:
        self._start("scan", self._job_scan, list(aids))

    def start_cleanup(self, aids: list[str], *, include_undecided: bool = False, only_errors: bool = False,
                      dry_run: bool = False, skip_preflight: bool = False) -> None:
        if self.busy:
            raise RuntimeError("Уже выполняется другая операция.")
        q = plan.build_run(self.store, list(aids), include_undecided=include_undecided, only_errors=only_errors,
                           dry_run=dry_run, pause_between_accounts=self.settings.pause_between_accounts,
                           skip_preflight=skip_preflight)
        self.store.backup("before_run")
        self.store.set_queue(q)
        self._start("cleanup", self._job_queue)

    def resume_queue(self) -> None:
        """Продолжить прерванную очередь: выполненные удаления не повторяются, прерванные сначала проверяются."""
        if self.busy:
            raise RuntimeError("Уже выполняется другая операция.")
        plan.prepare_resume(self.store)
        self._start("cleanup", self._job_queue)

    def open_profile(self, aid: str) -> None:
        self._start("login", self._job_login, aid)

    def restore_profile(self, aid: str) -> str:
        if self.busy:
            raise RuntimeError("Идёт работа — восстановление профиля сейчас небезопасно.")
        acc = self.store.get_account(aid)
        if acc is None:
            return "Аккаунт не найден."
        return restore_profile(self.store.profile_path(acc))

    # ------------------------------------------------------------------ команды управления
    def pause(self) -> None:
        self.ctl.pause("Пауза")
        self.bus.emit("paused", None, reason="Пауза")

    def resume(self) -> None:
        self.ctl.resume()
        self.bus.emit("resumed", None)

    def stop(self, force: bool = False) -> None:
        self.ctl.request_stop(force)

    def skip(self) -> None:
        self.ctl.request_skip()

    def restart_profile(self) -> None:
        self.ctl.request_restart()

    def answer_profile_error(self, decision: str) -> None:
        self._answer = decision
        self._answer_evt.set()

    # ------------------------------------------------------------------ работы
    def _job_scan(self, aids: list[str]) -> None:
        for aid in aids:
            self.ctl.checkpoint()
            self.bus.emit("account_state", aid, state="running")
            res, err = self._run_account(aid, "scan")
            self.bus.emit("account_state", aid, state=res, error=err)
        self.bus.log("Сканирование завершено.", None)

    @staticmethod
    def _queue_signature(q: dict) -> dict:
        """Сигнатура необратимых целей; volatile preview не участвует в сравнении."""
        result = {}
        for aid, blob in q.get("accounts", {}).items():
            result[aid] = {
                it["key"]: (it.get("peer_id"), it.get("list"), it.get("type"),
                            it.get("title"), bool(it.get("owner")))
                for it in blob.get("items", [])
                if it.get("status") in (IS.PENDING, IS.PROCESSING)
            }
        return result

    def _preflight_cleanup_queue(self, q: dict, order: list[str]) -> dict:
        """Re-scan all selected profiles before the first destructive action."""
        store, bus = self.store, self.bus
        old_signature = self._queue_signature(q)
        opts = q.get("options", {})
        was_resuming = q.get("state") == "resuming"
        q["state"] = "preflight"
        store.save_queue()
        bus.log("Предпроверка: сканирую все выбранные профили до первого удаления.", None, "warn")

        for aid in order:
            self.ctl.checkpoint()
            bus.emit("account_state", aid, state="preflight")
            res, err = self._run_account(aid, "scan", require_identity=True)
            if res != "done" or not plan.scan_is_complete(store, aid):
                q["state"] = "preflight_failed"
                store.save_queue()
                raise JobAbort(
                    f"Предварительное сканирование аккаунта {store.account_number(aid)} не завершено: "
                    f"{err or 'основной список или архив не подтверждён'}. Ни один диалог ещё не очищался."
                )

        fresh = plan.build_run(
            store, order,
            include_undecided=bool(opts.get("include_undecided")),
            only_errors=False,
            dry_run=(q.get("mode") == "dry_run"),
            pause_between_accounts=bool(opts.get("pause_between_accounts")),
            restrict_keys=({aid: set(keys) for aid, keys in old_signature.items()}
                           if opts.get("only_errors") or was_resuming else None)
        )
        new_signature = self._queue_signature(fresh)
        differences = []
        for aid in order:
            old = old_signature.get(aid, {})
            new = new_signature.get(aid, {})
            if set(old) != set(new):
                added, removed = set(new) - set(old), set(old) - set(new)
                if added:
                    differences.append(f"аккаунт {store.account_number(aid)}: добавилось целей {len(added)}")
                if removed:
                    differences.append(f"аккаунт {store.account_number(aid)}: исчезло/заблокировано целей {len(removed)}")
            else:
                changed = [key for key in old if old[key] != new[key]]
                if changed:
                    differences.append(f"аккаунт {store.account_number(aid)}: изменились ID/тип/название/список у {len(changed)} целей")

        fresh["run_id"] = q.get("run_id", fresh["run_id"])
        fresh["created"] = q.get("created", fresh["created"])
        fresh["options"]["only_errors"] = bool(opts.get("only_errors"))
        if differences:
            fresh["state"] = "review_required"
            fresh["review_reason"] = differences
            if opts.get("only_errors"):
                for blob in fresh.get("accounts", {}).values():
                    for item in blob.get("items", []):
                        item["status"] = IS.ERROR
                        item["error"] = "Предпроверка изменила очередь; повторно проверьте этот пункт перед запуском."
            store.set_queue(fresh)
            store.backup("preflight_review_required")
            raise JobAbort(
                "После свежего сканирования очередь изменилась. Очистка НЕ запускалась. "
                "Проверьте обновлённый предпросмотр и подтвердите его заново. " + "; ".join(differences[:8])
            )

        fresh["state"] = "created"
        store.set_queue(fresh)
        store.backup("preflight_passed")
        bus.log("Предпроверка завершена: все профили просканированы, состав очереди совпадает с предпросмотром.", None)
        return fresh

    def _job_queue(self) -> None:
        store, bus = self.store, self.bus
        q = store.queue
        if not q:
            raise JobAbort("Очередь пуста")
        dry = q.get("mode") == "dry_run"
        order = [a for a in q["order"] if a in q["accounts"]]
        bus.log(f"{'Тестовый прогон' if dry else 'Очистка'}: аккаунтов в очереди — {len(order)}.", None)
        skip_preflight = bool(q.get("options", {}).get("skip_preflight", False))
        cleanup_ready = False
        try:
            if skip_preflight:
                # Explicit fast mode: use the already reviewed, frozen queue.
                # Row identity, current keep-state, action type and popup checks
                # remain active inside the cleanup engine.
                cleanup_ready = True
                bus.log("Быстрый режим: повторная предпроверка пропущена; используется последний завершённый скан и текущая очередь.", None, "warn")
            else:
                # Default mode: refresh all selected profiles before any deletion.
                q = self._preflight_cleanup_queue(q, order)
                cleanup_ready = True
            q["state"] = "running"
            store.save_queue()
            for idx, aid in enumerate(order):
                blob = q["accounts"][aid]
                if blob["status"] in ("done", "skipped"):
                    continue
                if not any(it["status"] in (IS.PENDING, IS.PROCESSING) for it in blob["items"]):
                    blob["status"] = "done"
                    store.save_queue()
                    continue
                self.ctl.checkpoint()
                blob.update(status="running", started=blob.get("started") or now_iso(), error="")
                store.save_queue()
                bus.emit("account_state", aid, state="running")
                res, err = self._run_account(aid, "cleanup", dry=dry, run_id=q["run_id"],
                                              preflighted=not skip_preflight, skip_preflight=skip_preflight)
                blob.update(status=res, finished=now_iso(), error=err)
                store.save_queue()
                bus.emit("account_state", aid, state=res, error=err)
                bus.emit("stats", aid)
                more = any(q["accounts"][a]["status"] not in ("done", "skipped") for a in order[idx + 1:])
                if more and q["options"].get("pause_between_accounts"):
                    bus.log("Пауза между аккаунтами. Нажмите ПРОДОЛЖИТЬ, чтобы перейти к следующему.", None, "warn")
                    self.ctl.pause("Пауза между аккаунтами")
                    bus.emit("paused", None, reason="Пауза между аккаунтами")
                    self.ctl.checkpoint()
        except StopRequested:
            active = store.queue or q
            if not cleanup_ready:
                # A stop during global preflight means no deletion started. Do
                # not offer this queue for blind resume; user must rescan/review.
                active["state"] = "preflight_failed"
            else:
                active["state"] = "stopped"
            store.save_queue()
            raise
        except BaseException:
            active = store.queue or q
            # Preserve explicit preflight/review gates; these states are not
            # resumable and must not be overwritten as a generic runtime error.
            if active.get("state") not in ("review_required", "preflight_failed"):
                active["state"] = "error"
            store.save_queue()
            raise
        q["state"] = "finished"
        store.save_queue()
        store.backup("run_finished")
        stats = plan.overall_stats(store, order)
        bus.log("Очередь обработана.", None)
        bus.emit("run_finished", None, stats=stats, mode=q.get("mode"))

    def _job_login(self, aid: str) -> None:
        sess = BrowserSession(self.store, aid, self.settings, self.bus, self.ctl)
        try:
            wk = sess.open()
            st = sess.wait_ready()
            try:
                sess.check_identity(st)
            except ProfileError as e:
                self.bus.log(f"Аккаунт {self.store.account_number(aid)} — {e.reason}", aid, "error")
            acc = self.store.get_account(aid)
            self.bus.log(f"Аккаунт {self.store.account_number(aid)} — вход выполнен: {acc.tg_name or '—'} "
                         f"(id {acc.tg_user_id or '—'}). Профиль сохранён; окно можно закрыть.", aid)
            self.bus.emit("account_updated", aid)
            while True:  # держим окно открытым, пока пользователь его не закроет
                self.ctl.checkpoint()
                wk.state()
                wk.idle(1.0)
        except ProfileError as e:
            if "закрыто" not in e.reason:
                self.bus.log(f"Аккаунт {self.store.account_number(aid)} — {e.reason}", aid, "error")
        except StopRequested:
            pass
        finally:
            sess.close()
            self.bus.log(f"Аккаунт {self.store.account_number(aid)} — профиль закрыт.", aid)

    # ------------------------------------------------------------------ один аккаунт: открыть → проверить → сканировать/очистить
    def _run_account(self, aid: str, mode: str, *, dry: bool = False, run_id: str = "",
                     preflighted: bool = False, require_identity: bool = False,
                     skip_preflight: bool = False) -> tuple[str, str]:
        store, bus, s = self.store, self.bus, self.settings
        num = store.account_number(aid)
        restarts = 0
        while True:
            sess = BrowserSession(store, aid, s, bus, self.ctl)
            try:
                wk = sess.open()
                st = sess.wait_ready()
                me = sess.check_identity(st, required=(require_identity or mode == "cleanup"))
                ctx = Ctx(store=store, bus=bus, ctl=self.ctl, s=s, aid=aid, wk=wk, me=me, run_id=run_id, dry_run=dry)
                wk.ensure_lib()
                ctx.say("загружен.")
                if mode == "scan":
                    scan_result = scan_account(ctx)
                    plan.apply_legacy_hints(store, aid)
                    if not scan_result.get("complete"):
                        raise ProfileError("Сканирование неполное. Записи сохранены, но профиль нельзя использовать для очистки.", restartable=True)
                else:
                    if not skip_preflight and ((s.rescan_before_cleanup and not preflighted) or not store.chats(aid)):
                        scan_result = scan_account(ctx)
                        plan.apply_legacy_hints(store, aid)
                        if not scan_result.get("complete"):
                            raise ProfileError("Перед очисткой не завершилось сканирование обоих списков. Удаление не запускалось.", restartable=True)
                    clean_account(ctx)
                    if s.verify_after_cleanup and not dry:
                        verify_cleanup(ctx)
                    stt = plan.account_stats(store, aid)
                    ctx.say(f"готово. Удалено: {stt['deleted_personal'] + stt['deleted_bots']}, покинуто групп: "
                            f"{stt['left_groups']}, каналов: {stt['left_channels']}, пропущено: {stt['skipped']}, "
                            f"ошибок: {stt['errors']}, осталось: {stt['remaining']}.")
                return "done", ""
            except RestartProfile:
                restarts += 1
                bus.log(f"Аккаунт {num} — перезапуск профиля по команде пользователя.", aid, "warn")
                if restarts > 10:
                    raise JobAbort(f"аккаунт {num}: слишком много перезапусков")
            except StopRequested:
                raise
            except ProfileError as e:
                bus.log(f"Аккаунт {num} — ОСТАНОВКА: {e.reason}", aid, "error")
                decision = self._decide(aid, e)
                if decision == "restart" and e.restartable and restarts < 3:
                    restarts += 1
                    bus.log(f"Аккаунт {num} — перезапускаю профиль (попытка {restarts}).", aid, "warn")
                elif decision == "skip":
                    bus.log(f"Аккаунт {num} — пропущен по решению пользователя. Причина: {e.reason}", aid, "error")
                    return "skipped", e.reason
                else:
                    raise JobAbort(f"аккаунт {num}: {e.reason}")
            finally:
                sess.close()

    def _decide(self, aid: str, e: ProfileError) -> str:
        mode = self.settings.on_profile_error
        if mode in ("stop", "skip"):
            return mode
        self._answer = None
        self._answer_evt.clear()
        self.bus.emit("profile_error", aid, reason=e.reason, restartable=e.restartable)
        while not self._answer_evt.wait(0.2):
            self.ctl.checkpoint(soft=True)
        return self._answer or "stop"
