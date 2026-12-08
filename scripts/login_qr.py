"""Интерактивный вход в Steam CM без ввода пароля."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.cli import casefold_options
from app.config import load_config
from app.steam import resolve_steam_id
from app.steam.qr_login import LoginError, login_qr


def main() -> int:
    argparse.ArgumentParser(
        description="Открыть QR для Steam Guard и сохранить проверенную сессию Steam CM. Закрытие окна отменяет вход."
    ).parse_args(casefold_options(sys.argv[1:]))
    try:
        cfg = load_config()
        if not cfg.steam_id:
            raise LoginError("Укажите steam_id в config.yaml.")
        login_qr(resolve_steam_id(cfg.steam_api_key, cfg.steam_id))
    except KeyboardInterrupt:
        print("Вход отменён.", file=sys.stderr)
        return 130
    except LoginError as exc:
        print(exc, file=sys.stderr)
        return 1
    except Exception as exc:
        print(
            f"Ошибка входа ({type(exc).__name__}). Проверьте config.yaml и установку зависимостей, включая Tk.",
            file=sys.stderr,
        )
        return 1
    print(
        "Вход в Steam CM подтверждён. Сессия сохранена для следующих запусков."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
