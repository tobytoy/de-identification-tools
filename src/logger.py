#!/usr/bin/env python3
"""
雙輸出日誌系統：
- Terminal：使用 Rich 彩色輸出（RichHandler + 彩色 Table / Panel / Progress）
- Log File：同步寫入純文字 UTF-8 檔案（自動去除 Rich 標記與 ANSI 色碼，方便留存與稽核）
"""
from __future__ import annotations

import io
import logging
import re
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.logging import RichHandler
from rich.markup import render as render_markup
from rich.panel import Panel
from rich.theme import Theme

DEID_THEME = Theme(
    {
        "info": "cyan",
        "success": "bold green",
        "warning": "bold yellow",
        "error": "bold red",
        "accent": "bold magenta",
        "path": "underline bright_blue",
    }
)

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[mK]")


class _StripRichMarkupFilter(logging.Filter):
    """移除 log 訊息中的 Rich markup（例如 [bold cyan]...[/bold cyan]），讓檔案 log 保持純淨可讀。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and "[" in record.msg:
            try:
                plain = render_markup(record.msg).plain
                record.msg = ANSI_ESCAPE_RE.sub("", plain)
            except Exception:
                pass
        return True


class DualConsole:
    """同時將 Rich 元件（Table / Panel / 文字）輸出至彩色 Terminal 與純文字 Log 檔。"""

    def __init__(self, log_file: Path):
        self.log_file = Path(log_file)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self.term = Console(theme=DEID_THEME)

    def print(self, *objects: Any, **kwargs: Any) -> None:
        """同時輸出至彩色終端機與純文字 Log 檔。"""
        self.term.print(*objects, **kwargs)
        buf = io.StringIO()
        file_console = Console(
            file=buf,
            force_terminal=False,
            no_color=True,
            width=120,
            theme=DEID_THEME,
        )
        file_console.print(*objects, **kwargs)
        text = ANSI_ESCAPE_RE.sub("", buf.getvalue())
        with self.log_file.open("a", encoding="utf-8") as f:
            f.write(text)

    def banner(self, title: str, subtitle: str = "") -> None:
        body = f"[bold cyan]{title}[/bold cyan]"
        if subtitle:
            body += f"\n[dim]{subtitle}[/dim]"
        self.print(Panel(body, border_style="cyan", expand=False))


def setup_dual_logger(
    log_file: Path,
    level: str = "INFO",
    rich_tracebacks: bool = True,
    logger_name: str = "deid",
) -> tuple[logging.Logger, DualConsole]:
    """初始化雙輸出 Logger（Rich 終端機 + 純文字檔）與 DualConsole。"""
    log_path = Path(log_file)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    dual_console = DualConsole(log_path)
    log_level = getattr(logging, level.upper(), logging.INFO)

    logger = logging.getLogger(logger_name)
    logger.setLevel(log_level)
    logger.handlers.clear()
    logger.propagate = False

    # 1. Terminal Handler（Rich 彩色輸出）
    rich_handler = RichHandler(
        console=dual_console.term,
        level=log_level,
        show_time=True,
        show_level=True,
        show_path=False,
        markup=True,
        rich_tracebacks=rich_tracebacks,
        log_time_format="[%H:%M:%S]",
    )
    rich_handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(rich_handler)

    # 2. File Handler（純文字 UTF-8 留存）
    file_handler = logging.FileHandler(log_path, mode="a", encoding="utf-8")
    file_handler.setLevel(log_level)
    file_handler.addFilter(_StripRichMarkupFilter())
    file_handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(file_handler)

    return logger, dual_console
