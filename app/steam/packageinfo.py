"""Разворачивание Steam пакетов → App ID через локальный packageinfo.vdf."""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger("sam_automation")


def expand_packages_to_apps(
    steam_path: str, owned_packages: set[int]
) -> list[int]:
    """Читает appcache/packageinfo.vdf и возвращает App ID для указанных пакетов."""
    return expand_packages_with_status(steam_path, owned_packages)[0]


def expand_packages_with_status(
    steam_path: str, owned_packages: set[int]
) -> tuple[list[int], bool]:
    """Возвращает найденные приложения и признак полного разбора пакетов."""
    pkginfo_path = Path(steam_path) / "appcache" / "packageinfo.vdf"
    if not pkginfo_path.exists():
        log.warning("packageinfo.vdf не найден: %s", pkginfo_path)
        return [], False

    from steam.utils.appcache import parse_packageinfo

    app_ids: list[int] = []
    seen: set[int] = set()
    found_pkgs: set[int] = set()
    complete = True

    with open(pkginfo_path, "rb") as f:
        # Внешний try — повреждение на уровне ПОТОКА/парсера (не отдельного
        # пакета): возвращаем уже распарсенное, а не теряем ВСЕ CM-игры
        # (иначе исключение генератора всплыло бы мимо per-package try).
        try:
            _header, pkgs_iter = parse_packageinfo(f)
            for pkg in pkgs_iter:
                # Один структурно битый пакет не должен ронять ВЕСЬ разбор
                # (иначе 0 CM-игр) — пропускаем только его.
                try:
                    pkg_id = pkg.get("packageid")
                    if pkg_id not in owned_packages:
                        continue
                    inner = pkg["data"][str(pkg_id)]
                    if "appids" not in inner:
                        complete = False
                    for app_id in inner.get("appids", {}).values():
                        if type(app_id) is not int or app_id <= 0:
                            complete = False
                            log.debug(
                                "packageinfo: не-int appid %r в пакете %s — пропуск",
                                app_id,
                                pkg_id,
                            )
                            continue
                        if app_id not in seen:
                            seen.add(app_id)
                            app_ids.append(app_id)
                    # Счётчик найденных — ПОСЛЕ успешного разбора: битый
                    # владеемый пакет (пойман ниже) не должен ложно числиться
                    # найденным, иначе «пропущено пакетов» занижается.
                    found_pkgs.add(pkg_id)
                except Exception as e:
                    complete = False
                    pkg_id = (
                        pkg.get("packageid") if isinstance(pkg, dict) else "?"
                    )
                    log.warning(
                        "packageinfo: пропущен битый пакет %s: %s", pkg_id, e
                    )
                    continue
        except Exception as e:
            complete = False
            log.warning(
                "packageinfo: разбор прерван (повреждение потока): %s", e
            )

    missing = len(owned_packages - found_pkgs)
    log.info(
        "Найдено %d ID приложений библиотеки Steam через Steam Client Master%s",
        len(app_ids),
        f" (пропущено пакетов: {missing})" if missing else "",
    )
    return app_ids, complete and not missing
