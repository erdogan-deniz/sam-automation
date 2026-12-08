"""Временное окно Steam Guard. QR рисуется в памяти и не попадает в stdout."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable

import gevent
import qrcode

from .qr_login import LoginError


def _draw(canvas: tk.Canvas, url: str) -> None:
    qr = qrcode.QRCode(border=4)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = len(matrix)
    scale = 420 // size
    offset = (420 - size * scale) // 2
    canvas.delete("all")
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                left, top = offset + x * scale, offset + y * scale
                canvas.create_rectangle(
                    left,
                    top,
                    left + scale,
                    top + scale,
                    fill="black",
                    outline="",
                )


def run_window(
    authenticate: Callable[[Callable[[str | None], None]], tuple[str, str]],
) -> tuple[str, str]:
    root = tk.Tk()
    cancelled = False

    def cancel() -> None:
        nonlocal cancelled
        cancelled = True

    root.title("SAM Automation — вход через Steam Guard")
    root.protocol("WM_DELETE_WINDOW", cancel)
    root.bind("<Escape>", lambda _: cancel())
    label = tk.Label(root, text="Подключение к Steam…", wraplength=410)
    label.pack(padx=16, pady=12)
    canvas = tk.Canvas(
        root, width=420, height=420, bg="white", highlightthickness=0
    )
    canvas.pack(padx=12)
    tk.Button(root, text="Отмена", command=cancel).pack(pady=12)

    def display(url: str | None) -> None:
        if url is None:
            canvas.delete("all")
            label.configure(text="Проверяем аккаунт и получение лицензий…")
            return
        label.configure(
            text="Отсканируйте код в Steam Guard. Проверьте запрос входа в клиент Steam от SAM Automation на этом ПК. Если данные не совпадают, отклоните запрос. Никому не передавайте QR."
        )
        _draw(canvas, url)

    def work() -> tuple[str, str] | LoginError:
        # gevent печатает необработанные исключения вместе с аргументами.
        try:
            return authenticate(display)
        except LoginError as exc:
            return exc
        except Exception as exc:
            return LoginError(f"Вход прерван ({type(exc).__name__}).")

    worker = gevent.spawn(work)
    try:
        while True:
            root.update()
            if cancelled:
                raise LoginError("Вход отменён.")
            if worker.ready():
                result = worker.get()
                if isinstance(result, LoginError):
                    raise result
                return result
            gevent.sleep(0.04)
    finally:
        worker.kill()
        root.destroy()
