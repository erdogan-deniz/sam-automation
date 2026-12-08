"""Тесты run-lock — защита от одновременного запуска farm и boost.

Формат лока: PID:create_time:name. Сверка create_time отсекает PID-reuse.
"""

from __future__ import annotations

import os

import psutil
import pytest

import app.run_lock as rl


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    # Ретрай-бэкофф захвата (RA-7) не должен реально усыплять тесты.
    monkeypatch.setattr(rl.time, "sleep", lambda s: None)


def test_acquire_creates_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(rl, "LOCK_FILE", tmp_path / "run.lock")
    rl.acquire_run_lock("farm")
    content = (tmp_path / "run.lock").read_text(encoding="utf-8")
    assert str(os.getpid()) in content and "farm" in content


def test_acquire_raises_if_live_owner(tmp_path, monkeypatch):
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("99999:111.000:boost", encoding="utf-8")
    # Владелец 99999 жив И его create_time совпадает с записанным.
    monkeypatch.setattr(
        rl, "_proc_create_time", lambda pid: "111.000" if pid == 99999 else "me"
    )
    with pytest.raises(RuntimeError, match="boost"):
        rl.acquire_run_lock("farm")


def test_acquire_overwrites_on_pid_reuse(tmp_path, monkeypatch):
    # PID 99999 существует, но create_time ДРУГОЙ → другой процесс (reuse),
    # лок устарел — перезаписываем без ошибки.
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("99999:111.000:boost", encoding="utf-8")
    monkeypatch.setattr(
        rl, "_proc_create_time", lambda pid: "999.999" if pid == 99999 else "me"
    )
    rl.acquire_run_lock("farm")
    assert "farm" in lock.read_text(encoding="utf-8")


def test_acquire_overwrites_dead_owner(tmp_path, monkeypatch):
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("99999:111.000:boost", encoding="utf-8")
    monkeypatch.setattr(
        rl, "_proc_create_time", lambda pid: None if pid == 99999 else "me"
    )
    rl.acquire_run_lock("farm")
    assert "farm" in lock.read_text(encoding="utf-8")


def test_acquire_overwrites_corrupt_lock(tmp_path, monkeypatch):
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("мусор", encoding="utf-8")  # битый формат
    rl.acquire_run_lock("farm")
    assert "farm" in lock.read_text(encoding="utf-8")


def test_remove_stale_lock_deletes_matching(tmp_path, monkeypatch):
    # Содержимое на диске == прочитанный мёртвый токен → безопасно снести.
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("999:bbb:boost", encoding="utf-8")
    rl._remove_stale_lock("999:bbb:boost")
    assert not lock.exists()


def test_remove_stale_lock_keeps_lock_when_content_changed(
    tmp_path, monkeypatch
):
    # TOCTOU: между read мёртвого токена и unlink другой инстанс успел взять
    # СВОЙ живой лок. Безусловный unlink снёс бы чужой живой лок → оба решили бы,
    # что владеют → параллельный farm+boost. Изменившееся содержимое НЕ трогаем.
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text(
        "111:aaa:farm", encoding="utf-8"
    )  # уже живой лок инстанса A
    rl._remove_stale_lock("999:bbb:boost")  # B сносит СТАРЫЙ мёртвый токен
    assert lock.exists()
    assert lock.read_text(encoding="utf-8") == "111:aaa:farm"


def test_acquire_does_not_clobber_live_lock_taken_during_removal(
    tmp_path, monkeypatch
):
    # Сквозной сценарий гонки: на диске мёртвый лок; в момент снятия появляется
    # живой чужой лок. acquire не должен его снести и захватить второй раз —
    # обязан упасть RuntimeError (владелец жив).
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("99999:dead:boost", encoding="utf-8")  # мёртвый владелец

    live_ctime = {"99999": None}  # изначально владелец мёртв

    def fake_ctime(pid):
        if pid == 99999:
            return live_ctime["99999"]
        return "me"

    monkeypatch.setattr(rl, "_proc_create_time", fake_ctime)

    real_remove = rl._remove_stale_lock

    def racing_remove(expected):
        # Инстанс A перехватил лок живым токеном ровно перед нашим unlink.
        lock.write_text("99999:aaa:farm", encoding="utf-8")
        live_ctime["99999"] = "aaa"  # теперь владелец жив
        real_remove(expected)

    monkeypatch.setattr(rl, "_remove_stale_lock", racing_remove)

    with pytest.raises(RuntimeError, match="farm"):
        rl.acquire_run_lock("boost")
    assert lock.read_text(encoding="utf-8") == "99999:aaa:farm"  # чужой лок цел


def test_acquire_retries_past_transient_removal_failure(tmp_path, monkeypatch):
    # RA-7: мёртвый лок, снятие транзиентно не срабатывает (проглоченный Windows
    # sharing-violation при contended unlink). Старый range(2) сдавался и давал
    # ложный RuntimeError на СВОБОДНОМ локе. Теперь ретраим до дедлайна и
    # захватываем, как только снятие проходит.
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("99999:dead:boost", encoding="utf-8")
    monkeypatch.setattr(
        rl, "_proc_create_time", lambda pid: None if pid == 99999 else "me"
    )

    calls = {"n": 0}
    real_remove = rl._remove_stale_lock

    def flaky_remove(expected):
        calls["n"] += 1
        if calls["n"] <= 3:
            return  # транзиентно не сносит (как проглоченный sharing-violation)
        real_remove(expected)  # затем реально сносит

    monkeypatch.setattr(rl, "_remove_stale_lock", flaky_remove)

    rl.acquire_run_lock("farm")  # должен ретраить и захватить, не упасть

    assert "farm" in lock.read_text(encoding="utf-8")
    assert calls["n"] >= 4  # ретраил дольше старого жёсткого range(2)


def test_acquire_raises_on_persistent_stale_removal_race(tmp_path, monkeypatch):
    # Зеркало test_acquire_retries_past_transient_removal_failure: снятие
    # мёртвого лока НИКОГДА не срабатывает (устойчивая, не транзиентная,
    # гонка). Ретрай обязан сдаться по дедлайну честным RuntimeError, а не
    # крутиться вечно (тест-пробел, отмеченный в аудите RA-7).
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    monkeypatch.setattr(rl, "_ACQUIRE_TIMEOUT", 0.05)
    lock.write_text("99999:dead:boost", encoding="utf-8")
    monkeypatch.setattr(
        rl, "_proc_create_time", lambda pid: None if pid == 99999 else "me"
    )
    # Владелец мёртв, но снятие ни разу не срабатывает — устойчивая гонка.
    monkeypatch.setattr(rl, "_remove_stale_lock", lambda expected: None)

    with pytest.raises(RuntimeError, match="устойчивая гонка"):
        rl.acquire_run_lock("farm")


def test_release_removes_own_lock(tmp_path, monkeypatch):
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    monkeypatch.setattr(rl, "_proc_create_time", lambda pid: "mine")
    lock.write_text(f"{os.getpid()}:mine:farm", encoding="utf-8")
    rl.release_run_lock()
    assert not lock.exists()


def test_release_keeps_foreign_lock(tmp_path, monkeypatch):
    # Чужой лок (другой PID) release не трогает.
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    monkeypatch.setattr(rl, "_proc_create_time", lambda pid: "mine")
    lock.write_text("99999:other:boost", encoding="utf-8")
    rl.release_run_lock()
    assert lock.exists()


def test_release_no_lock_file_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(rl, "LOCK_FILE", tmp_path / "absent.lock")
    rl.release_run_lock()  # не должно бросить


def test_own_token_raises_if_own_create_time_unavailable(monkeypatch):
    # _proc_create_time(СВОЙ pid) не должен вернуть None в норме (процесс
    # точно жив — это мы), но если психика/AV/сэндбокс не дали его
    # определить, писать в лок литеральную строку "None" вместо реального
    # create_time — хуже отказа: другой инстанс сравнит НАШ реальный (живой)
    # ctime с чужим "None" → mismatch → сочтёт нас мёртвыми и снесёт лок.
    monkeypatch.setattr(rl, "_proc_create_time", lambda pid: None)
    with pytest.raises(RuntimeError):
        rl._own_token("farm")


def test_proc_create_time_returns_inaccessible_sentinel_on_access_denied(
    monkeypatch,
):
    # Живой владелец, недоступный для опроса (elevation-mismatch: один
    # SAM-скрипт запущен админом, другой нет) — psutil.AccessDenied, а НЕ
    # NoSuchProcess/ZombieProcess. Не должен трактоваться как "мёртв" (None).
    class _Inaccessible:
        def create_time(self):
            raise psutil.AccessDenied()

    monkeypatch.setattr(rl.psutil, "Process", lambda pid: _Inaccessible())
    assert rl._proc_create_time(12345) == rl._INACCESSIBLE


def test_is_live_owner_treats_access_denied_as_alive(monkeypatch):
    # _is_live_owner не должен сносить лок живого-но-недоступного владельца
    # только из-за того, что его create_time не совпал (мы его и не смогли
    # прочитать) — иначе второй SAM-спавнящий скрипт крадёт лок и запускается
    # параллельно, прямое нарушение run-lock инварианта.
    monkeypatch.setattr(rl, "_proc_create_time", lambda pid: rl._INACCESSIBLE)
    assert rl._is_live_owner("99999", "111.000") is True


def test_acquire_refuses_to_steal_lock_from_inaccessible_owner(
    tmp_path, monkeypatch
):
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    lock.write_text("99999:111.000:boost", encoding="utf-8")
    monkeypatch.setattr(
        rl,
        "_proc_create_time",
        lambda pid: rl._INACCESSIBLE if pid == 99999 else "me",
    )
    with pytest.raises(RuntimeError, match="boost"):
        rl.acquire_run_lock("farm")
    assert lock.read_text(encoding="utf-8") == "99999:111.000:boost"


def test_acquire_is_idempotent_for_same_process(tmp_path, monkeypatch):
    # Повторный acquire_run_lock из ТОГО ЖЕ процесса не должен считаться
    # «уже запущен кем-то другим» — это буквально мы. Ничего сегодня так не
    # вызывает, но нет и защиты от будущего рефактора, который бы это сделал.
    lock = tmp_path / "run.lock"
    monkeypatch.setattr(rl, "LOCK_FILE", lock)
    monkeypatch.setattr(rl, "_proc_create_time", lambda pid: "me")
    rl.acquire_run_lock("farm")
    rl.acquire_run_lock("farm")  # не должно бросить
    assert str(os.getpid()) in lock.read_text(encoding="utf-8")


def test_other_checkout_cannot_take_live_locks(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    copy = tmp_path / "other"
    (copy / "app").mkdir(parents=True)
    for name in ("__init__.py", "run_lock.py", "id_file.py"):
        shutil.copyfile(Path(rl.__file__).parent / name, copy / "app" / name)
    env = dict(os.environ, USERPROFILE=str(tmp_path), HOME=str(tmp_path))
    root = tmp_path / "AppData" / "Local" / "sam-automation" / "locks"
    monkeypatch.setattr(rl, "LOCK_ROOT", root)
    monkeypatch.setattr(rl, "LOCK_FILE", root / "sam" / "owner")
    code = """
from app import run_lock as rl
import sys
busy=sys.argv[1]=="busy"
try:
    rl.acquire_run_lock("other")
except RuntimeError:
    assert busy
else:
    assert not busy
    rl.release_run_lock()
try:
    with rl.library_lock("wishlist"):
        assert not busy
except SystemExit:
    assert busy
with rl.library_lock("inventory"):
    pass
"""

    def check(mode):
        subprocess.run(
            [sys.executable, "-c", code, mode],
            cwd=copy,
            env=env,
            check=True,
            timeout=15,
        )

    rl.acquire_run_lock("first")
    try:
        with rl.library_lock("wishlist"):
            check("busy")
    finally:
        rl.release_run_lock()
    check("free")
