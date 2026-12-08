"""Скачивание SAM (SteamAchievementManager) с GitHub."""

from __future__ import annotations

import http.client
import json
import logging
import re
import urllib.request
from pathlib import Path

from . import install

log = logging.getLogger("sam_automation")

SAM_REPO = "gibbed/SteamAchievementManager"
SAM_API_URL = f"https://api.github.com/repos/{SAM_REPO}/releases/latest"


def _fetch_latest_release() -> dict:
    """Запрашивает последний релиз SAM с GitHub API."""
    req = urllib.request.Request(SAM_API_URL)
    req.add_header("User-Agent", "SAM-Automation")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, http.client.HTTPException) as e:
        raise RuntimeError(
            f"Не удалось получить релиз SAM с GitHub: {e}. Проверь сеть "
            f"или скачай вручную: https://github.com/{SAM_REPO}/releases"
        ) from e


def check_for_update(exe_path: str) -> str | None:
    """Проверяет наличие обновления SAM на GitHub и предлагает обновить.

    Returns:
        Новый путь к SAM.Game.exe если обновление установлено, иначе None.
    """
    exe_dir = Path(exe_path).parent
    install.recover(exe_dir)
    release = _fetch_latest_release()
    latest = release["tag_name"]

    # Сравнение — тег-с-тегом: latest это GitHub tag ('rNN'), поэтому и
    # установленную версию берём как сохранённый тег (.sam_version). PE-метаданные
    # бинарника имеют формат 'x.y.z' и с тегом никогда не совпадут — сравнение с
    # ними давало «обновление доступно» КАЖДЫЙ запуск (вечный промпт 'Обновить?').
    installed_tag = _read_installed_tag(exe_dir)
    if installed_tag == latest and install.intact(exe_dir):
        log.debug("SAM %s — последняя версия", latest)
        return None

    # PE-версия — только для человекочитаемого лога (не для сравнения).
    installed_display = _read_installed_version(exe_dir)
    if installed_display is None:
        log.info("Версия SAM неизвестна. Последняя: %s", latest)
    else:
        log.info("Текущая версия приложения SAM: %s", installed_display)
        log.info("Доступна новая версия приложения SAM: %s", latest)

    try:
        print()

        answer = (
            input("Обновить приложение SAM до последней версии? [YES/NO]: ")
            .strip()
            .lower()
        )
    except EOFError:
        log.info("Не интерактивный режим — пропускаю обновление SAM")
        return None

    if answer != "yes":
        return None

    return download_sam(str(exe_dir), release=release)


def _read_installed_tag(sam_dir: Path) -> str | None:
    """Возвращает сохранённый тег установленного SAM (<sam_dir>/.sam_version).

    Это ЕДИНСТВЕННЫЙ источник, сопоставимый с GitHub tag_name ('rNN') для
    определения «нужно ли обновление». PE-метаданные бинарника ('x.y.z') с
    тегом несравнимы — их формат другой. None, если тег не сохранён (SAM
    поставлен вручную или до появления .sam_version).
    """
    try:
        return (sam_dir / ".sam_version").read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_installed_version(sam_dir: Path) -> str | None:
    """Возвращает версию установленного SAM.Game.exe.

    Сначала читает PE-метаданные бинарника (всегда точно),
    затем падает на .sam_version, затем возвращает None.
    """
    exe = sam_dir / "SAM.Game.exe"
    if exe.exists():
        try:
            import win32api

            info = win32api.GetFileVersionInfo(str(exe), "\\")
            ms, ls = info["FileVersionMS"], info["FileVersionLS"]
            major, minor, patch = ms >> 16, ms & 0xFFFF, ls >> 16
            return f"{major}.{minor}.{patch}"
        except Exception:
            pass

    version_file = sam_dir / ".sam_version"
    try:
        return version_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def download_sam(target_dir: str, release: dict | None = None) -> str:
    """Скачивает SAM с GitHub и распаковывает.

    Args:
        target_dir: Директория для распаковки.
        release:    Уже полученный dict релиза (опционально).
                    Если None — запрашивается с GitHub.
    Returns:
        Путь к SAM.Game.exe
    """
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)

    log.info("Скачиваю SAM с GitHub (%s) ...", SAM_REPO)
    if release is None:
        release = _fetch_latest_release()

    tag = release.get("tag_name", "")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tag):
        raise RuntimeError("Некорректный тег SAM")
    name = f"SteamAchievementManager-{tag}.zip"
    assets = [a for a in release.get("assets", []) if a.get("name") == name]
    if len(assets) != 1:
        raise RuntimeError(f"Ожидался один архив {name}")
    asset = assets[0]
    digest = asset.get("digest") or ""
    url = f"https://github.com/{SAM_REPO}/releases/download/{tag}/{name}"
    if asset.get("browser_download_url") != url or not re.fullmatch(
        r"sha256:[0-9a-f]{64}", digest
    ):
        raise RuntimeError("Нет проверяемой ссылки или SHA-256 релиза SAM")
    req = urllib.request.Request(url, headers={"User-Agent": "SAM-Automation"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = resp.read(install.MAX_BYTES + 1)
        files = install.unpack(data, digest)
        install.install(target, files, tag)
    except Exception as exc:
        raise RuntimeError(f"Не удалось установить SAM {tag}: {exc}") from exc
    log.info("Установлен SAM %s", tag)
    return str(target / "SAM.Game.exe")


def ensure_sam(exe_path: str) -> str:
    """Проверяет наличие SAM.Game.exe. Если нет — скачивает.
    Если есть — проверяет наличие обновлений на GitHub.

    Returns:
        Актуальный путь к SAM.Game.exe
    """
    target = Path(exe_path).parent
    install.recover(target)
    # is_file, не exists: папка (и пустой путь — это ".") не SAM.Game.exe.
    if not Path(exe_path).is_file():
        sam_dir = Path(exe_path).parent
        log.info(
            "SAM.Game.exe не найден — скачиваю автоматически в %s", sam_dir
        )
        return download_sam(str(sam_dir))

    try:
        updated_path = check_for_update(exe_path)
        if updated_path:
            return updated_path
    except Exception as exc:
        log.warning("Обновление SAM не выполнено: %s", exc)

    # Даже при недоступности GitHub запрещаем запуск неполного комплекта.
    try:
        valid = install.intact(target)
    except Exception as exc:
        raise RuntimeError(
            f"Не удалось проверить установленный SAM: {exc}"
        ) from exc
    if not valid:
        raise RuntimeError(
            "Комплект SAM повреждён или неполон. Повторите обновление."
        )
    return exe_path


def check_steam_running() -> bool:
    """Проверяет, запущен ли Steam."""
    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            if proc.info["name"] and proc.info["name"].lower() in (
                "steam.exe",
                "steam",
            ):
                return True
    except Exception:
        pass
    return False
