"""Журнал запросов бесплатных лицензий — данные для замера лимита Steam (B-29).

data/license_journal.jsonl, одна строка JSON на событие. Не ротируется, и
--reset его не стирает: лимит виден только на отрезке в несколько дней.

События (пишет app.free_games.licenses):
  start     начало выдачи: pending, licenses
  request   запрос и то, что вернул вызов: asked, result, granted, sec,
            licenses. result="Timeout" — за 10с ответа не было
  response  каждый ответ сервера, в том числе поздний, который библиотека
            выбрасывает: result, granted, licenses
  logoff    Steam сам завершил сессию: result — причина
  end       конец: stop, added, refused, deferred, error, licenses

licenses — число лицензий аккаунта по CM в момент записи. Оно растёт и от тех
выдач, о которых Steam на запрос не ответил.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

from app.cache import DATA_DIR

log = logging.getLogger("sam_automation")

JOURNAL_FILE = DATA_DIR / "license_journal.jsonl"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class Journal:
    """Пишет события одного прогона. source — какой скрипт: demos / free."""

    def __init__(self, source: str) -> None:
        self.source = source
        self.run = _now()
        self._warned = False

    def __call__(self, event: str, **fields: object) -> None:
        row = {
            "ts": _now(),
            "run": self.run,
            "source": self.source,
            "event": event,
            **fields,
        }
        try:
            JOURNAL_FILE.parent.mkdir(parents=True, exist_ok=True)
            with JOURNAL_FILE.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e:
            # Журнал вспомогательный: выдачу из-за него не прерываем.
            if not self._warned:
                log.warning("Журнал выдачи не пишется: %s", e)
                self._warned = True
