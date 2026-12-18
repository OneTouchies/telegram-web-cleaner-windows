"""Мелкие общие функции: время, атомарная запись JSON, нормализация текста."""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any


def clean_unicode(value: Any) -> Any:
    """Заменяет некорректные одиночные UTF-16-суррогаты, сохраняя обычный текст и emoji.

    Playwright иногда возвращает строки DOM с lone surrogate. Такие значения допустимы
    в Python str, но не могут быть записаны в UTF-8. Корректные surrogate pairs
    преобразуются в обычные Unicode code points.
    """
    if isinstance(value, str):
        return value.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le", errors="replace")
    if isinstance(value, dict):
        return {clean_unicode(k): clean_unicode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [clean_unicode(v) for v in value]
    if isinstance(value, tuple):
        return tuple(clean_unicode(v) for v in value)
    return value


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def clock() -> str:
    return datetime.now().strftime("%H:%M:%S")


def atomic_write_text(path: str | Path, text: str) -> None:
    """Пишем во временный файл и подменяем целевой: при сбое файл не оказывается наполовину записанным."""
    text = clean_unicode(text)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(8):  # Windows: антивирус или индексатор может кратко удерживать файл
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: str | Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(clean_unicode(obj), ensure_ascii=False, indent=1))


def read_json(path: str | Path, default: Any = None) -> Any:
    """Читает JSON. Повреждённый файл не теряем: переименовываем в *.corrupt-<время> и возвращаем default."""
    p = Path(path)
    try:
        with p.open("r", encoding="utf-8") as f:
            return clean_unicode(json.load(f))
    except FileNotFoundError:
        return default
    except (ValueError, OSError):
        try:
            p.replace(p.with_name(p.name + ".corrupt-" + datetime.now().strftime("%Y%m%d-%H%M%S")))
        except OSError:
            pass
        return default


_WS = re.compile(r"\s+")
_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)
# Telegram Web K рисует иконки шрифтом tgico: глиф лежит в области Private Use (U+E000-U+F8FF и дополнительные плоскости)
# прямо в тексте элемента. Без очистки пункт меню читается как «<глиф>Leave Group» и не совпадает ни с одним шаблоном.
# Дополнительно убираем невидимые управляющие символы (нулевой ширины, направление текста, селекторы вариантов).
_ICON_CHARS = re.compile("[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd"
                         "\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufe00-\ufe0f\ufeff\ufffc\ufffd]")


def strip_icons(s: str | None) -> str:
    """Текст без глифов иконочного шрифта и невидимых символов; пробелы схлопнуты."""
    return _WS.sub(" ", _ICON_CHARS.sub(" ", s or "")).strip()


def icon_codes(s: str | None) -> list[str]:
    """Кодовые точки глифов иконок в строке (для диагностики): ['E9A1', ...]."""
    return [f"{ord(c):04X}" for c in (s or "") if c and _ICON_CHARS.match(c) and ord(c) >= 0xE000]


def norm_text(s: str | None) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    return strip_icons(s).casefold()


def norm_title(s: str | None) -> str:
    """Название без регистра, пробелов и знаков — для мягкого сравнения (эмодзи и оформление не мешают)."""
    s = unicodedata.normalize("NFKC", s or "").casefold()
    return _NON_WORD.sub("", s)


def short(s: str | None, n: int = 80) -> str:
    s = _WS.sub(" ", s or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"
