"""HTML парсеры для Steam Community страниц карточек.

Используются в app.cards.card_checker для разбора страниц:
  /profiles/{steamid}/badges/     → _BadgesPageParser
  /profiles/{steamid}/gamecards/  → _GameCardsParser
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit


class _BadgesPageParser(HTMLParser):
    """Парсит страницу /badges/ и собирает (appid, cards_remaining).

    Реальная структура HTML (из браузера):
      <div class="badge_title_stats_drops">
        <span class="progress_info_bold">1 card drop remaining</span>
        <div class="card_drop_info_dialog" id="card_drop_info_gamebadge_3593520_1_0" style="display: none;">
        </div>
      </div>

    progress_info_bold идёт ДО card_drop_info_dialog (они соседи, не вложены).
    Appid берётся из id атрибута: gamebadge_{appid}_{level}_{border}.
    Значения накапливаются и записываются при выходе из badge_title_stats_drops.
    """

    def __init__(self) -> None:
        super().__init__()
        self.games: list[tuple[int, int]] = []
        self.badge_row_count = 0
        self.header = False
        self.pages: set[int] = set()
        self.current: set[int] = set()
        self.pager = False
        self.invalid = False
        self.read_counts = 0
        self._page_text: str | None = None
        self._row_depth: int | None = None
        self._has_counter = False
        self._has_content = False
        self._needs_drops = False
        self._div_depth = 0
        self._drops_depth: int | None = None  # глубина badge_title_stats_drops
        self._pending_drops: int | None = None
        self._pending_appid: int | None = None
        self._capture = False
        self._text = ""

    @property
    def _in_drops(self) -> bool:
        return self._drops_depth is not None

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        attrs_dict = dict(attrs)
        cls = attrs_dict.get("class", "") or ""

        classes = cls.split()
        if "profile_badges_header" in classes:
            self.header = True
        if "page_current" in classes:
            self._page_text = ""
            self.pager = True
        if "pagelink" in classes or "pagebtn" in classes:
            self.pager = True
            if tag == "a":
                query = parse_qs(urlsplit(attrs_dict.get("href") or "").query)
                value = query.get("p", [""])[0]
                if value.isdecimal() and int(value) > 0:
                    self.pages.add(int(value))
                else:
                    self.invalid = True
        if tag == "div":
            self._div_depth += 1
            if "badge_row" in classes:
                self.invalid |= self._row_depth is not None
                self.badge_row_count += 1
                self._row_depth = self._div_depth
                self._needs_drops = not (attrs_dict.get("id") or "").startswith(
                    "badge_badge_"
                )
            # Контейнер с информацией о дропах
            if "badge_title_stats_drops" in classes:
                self._needs_drops = False
                self._has_counter = False
                self._has_content = False
                self._drops_depth = self._div_depth
                self._pending_drops = None
                self._pending_appid = None
            # Appid из id соседнего div: card_drop_info_gamebadge_{appid}_{level}_{border}
            if "card_drop_info_dialog" in cls and self._in_drops:
                div_id = attrs_dict.get("id", "") or ""
                m = re.search(r"gamebadge_(\d+)_", div_id)
                if m:
                    self._pending_appid = int(m.group(1))

        if tag == "span" and "progress_info_bold" in cls and self._in_drops:
            self._capture = True
            self._text = ""

    def handle_data(self, data: str) -> None:
        if self._in_drops and data.strip():
            self._has_content = True
        if self._page_text is not None:
            self._page_text += data
        if self._capture:
            self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._page_text is not None:
            value = self._page_text.strip()
            if value.isdecimal():
                self.current.add(int(value))
            else:
                self.invalid = True
            self._page_text = None
        if tag == "span" and self._capture:
            self._capture = False
            self._has_counter = True
            text = self._text.strip()
            m = re.search(r"(\d+)\s+card\s+drop", text, re.IGNORECASE)
            if m:
                self._pending_drops = int(m.group(1))
                self.read_counts += 1
            elif re.search(r"no card drops", text, re.IGNORECASE):
                self.read_counts += 1
            else:
                self.invalid = True

        if tag == "div":
            if self._row_depth == self._div_depth:
                self.invalid |= self._needs_drops
                self._row_depth = None
            if (
                self._drops_depth is not None
                and self._div_depth == self._drops_depth
            ):
                self.invalid |= self._has_content and not self._has_counter
                # Выходим из badge_title_stats_drops — сохраняем если нашли оба значения
                if (
                    self._pending_drops is not None
                    and self._pending_appid is not None
                    and self._pending_appid > 0
                ):
                    self.games.append(
                        (self._pending_appid, self._pending_drops)
                    )
                elif self._pending_drops:
                    self.invalid = True
                self._drops_depth = None
                self._pending_drops = None
                self._pending_appid = None
            self._div_depth -= 1

    def complete(self, page: int) -> bool:
        return (
            self.header
            and self.badge_row_count > 0
            and not self.invalid
            and self._page_text is None
            and not self._capture
            and self._row_depth is None
            and self._drops_depth is None
            and (self.current == {page} if self.pager else page == 1)
        )


class _GameCardsParser(HTMLParser):
    """Парсит страницу /gamecards/{appid}/ и извлекает cards_remaining."""

    def __init__(self) -> None:
        super().__init__()
        self.cards_remaining: int = -1
        self._capture = False
        self._text = ""

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        cls = dict(attrs).get("class", "") or ""
        if tag == "span" and "progress_info_bold" in cls:
            self._capture = True
            self._text = ""

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._text += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "span" and self._capture:
            self._capture = False
            text = self._text.strip()
            m = re.search(r"(\d+)\s+card\s+drop", text, re.IGNORECASE)
            if m:
                self.cards_remaining = int(m.group(1))
            elif re.search(r"no card drops", text, re.IGNORECASE):
                self.cards_remaining = 0
