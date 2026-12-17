import ctypes
import json
import logging
import logging.handlers
import os
import sqlite3
import sys
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Tuple

import psutil
import pywintypes
import win32gui
import win32process


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
DATABASE_PATH = BASE_DIR / "atividades.db"
LOG_PATH = BASE_DIR / "monitor.log"
POLL_INTERVAL_SECONDS = 0.5


@dataclass(frozen=True)
class Config:
    tempo_inatividade_segundos: int
    blacklist_processos: Tuple[str, ...]
    blacklist_palavras_titulo: Tuple[str, ...]
    ativar_ocr: bool


@dataclass(frozen=True)
class ActiveWindow:
    hwnd: int
    process_name: str
    title: str


StatusCallback = Callable[[Optional[ActiveWindow], float, bool], None]


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwTime", ctypes.c_uint),
    ]


def load_config(path: Path = CONFIG_PATH) -> Config:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Não foi possível ler {path.name}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError("A configuração precisa ser um objeto JSON.")

    inactivity = raw.get("tempo_inatividade_segundos", 60)
    if isinstance(inactivity, bool) or not isinstance(inactivity, int) or inactivity < 1:
        raise ValueError("'tempo_inatividade_segundos' precisa ser um inteiro positivo.")

    process_blacklist = raw.get("blacklist_processos", [])
    title_blacklist = raw.get("blacklist_palavras_titulo", [])
    for key, value in (
        ("blacklist_processos", process_blacklist),
        ("blacklist_palavras_titulo", title_blacklist),
    ):
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise ValueError(f"'{key}' precisa ser uma lista de textos não vazios.")

    ocr_enabled = raw.get("ativar_ocr", False)
    if not isinstance(ocr_enabled, bool):
        raise ValueError("'ativar_ocr' precisa ser true ou false.")

    return Config(
        tempo_inatividade_segundos=inactivity,
        blacklist_processos=tuple(item.casefold() for item in process_blacklist),
        blacklist_palavras_titulo=tuple(
            item.casefold() for item in title_blacklist
        ),
        ativar_ocr=ocr_enabled,
    )


def setup_logging() -> logging.Logger:
    logger = logging.getLogger("monitor")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger
    handler = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    logger.addHandler(handler)
    return logger


def create_database(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS atividades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            inicio TEXT NOT NULL,
            fim TEXT NOT NULL,
            duracao_segundos REAL NOT NULL,
            processo TEXT NOT NULL,
            titulo_janela TEXT NOT NULL,
            texto_ocr TEXT
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_atividades_inicio ON atividades(inicio)"
    )
    connection.commit()


_last_window_warning = 0.0


def get_active_window(logger: logging.Logger) -> Optional[ActiveWindow]:
    global _last_window_warning
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return None

        title = win32gui.GetWindowText(hwnd).strip()
        _, process_id = win32process.GetWindowThreadProcessId(hwnd)
        process_name = psutil.Process(process_id).name()
        if not title or not process_name:
            return None

        return ActiveWindow(hwnd, process_name, title)
    except (OSError, psutil.Error, pywintypes.error) as exc:
        now = time.monotonic()
        if now - _last_window_warning >= 60:
            logger.warning("Não foi possível ler a janela em foco: %s", exc)
            _last_window_warning = now
        return None


def is_blacklisted(window: ActiveWindow, config: Config) -> bool:
    process_name = os.path.basename(window.process_name).casefold()
    if process_name in config.blacklist_processos:
        return True
    title = window.title.casefold()
    return any(word in title for word in config.blacklist_palavras_titulo)


def get_idle_seconds() -> float:
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        raise ctypes.WinError()

    get_tick_count = ctypes.windll.kernel32.GetTickCount
    get_tick_count.restype = ctypes.c_uint
    elapsed_ms = (get_tick_count() - info.dwTime) & 0xFFFFFFFF
    return elapsed_ms / 1000.0


class ScreenTextReader:
    def __init__(self) -> None:
        try:
            import numpy as np
            import mss
            from rapidocr_onnxruntime import RapidOCR
        except ImportError as exc:
            current_python = (
                f"{sys.version_info.major}.{sys.version_info.minor}"
            )
            if sys.version_info >= (3, 13):
                guidance = (
                    f"O ambiente atual usa Python {current_python}, incompatível "
                    "com rapidocr-onnxruntime. Use Python 3.12 ou anterior e "
                    "instale requirements-ocr.txt nesse ambiente, ou desative "
                    "o OCR nas configurações."
                )
            else:
                guidance = (
                    f"Instale as dependências OCR neste ambiente com "
                    f"'{sys.executable} -m pip install -r requirements-ocr.txt', "
                    "ou desative o OCR nas configurações."
                )
            raise RuntimeError(f"OCR ativado, mas dependências indisponíveis. {guidance}") from exc
        self._np = np
        self._mss = mss
        self._engine = RapidOCR()

    def read_primary_screen(self, logger: logging.Logger) -> Optional[str]:
        screenshot = None
        image = None
        try:
            with self._mss.mss() as capture:
                screenshot = capture.grab(capture.monitors[1])
                image = self._np.asarray(screenshot)[:, :, :3]
                result = self._engine(image)

            if isinstance(result, tuple):
                result = result[0]
            if not result:
                return None

            lines = [
                item[1].strip()
                for item in result
                if isinstance(item, (list, tuple))
                and len(item) > 1
                and isinstance(item[1], str)
                and item[1].strip()
            ]
            text = "\n".join(lines)
            return text[:10000] or None
        except Exception:
            logger.exception("Falha ao extrair texto OCR da tela.")
            return None
        finally:
            image = None
            screenshot = None


class ActivityMonitor:
    def __init__(
        self,
        connection: sqlite3.Connection,
        config: Config,
        logger: logging.Logger,
        status_callback: Optional[StatusCallback] = None,
    ) -> None:
        self.connection = connection
        self.config = config
        self.logger = logger
        self.status_callback = status_callback
        self.reader = ScreenTextReader() if config.ativar_ocr else None
        self.window: Optional[ActiveWindow] = None
        self.started_at: Optional[datetime] = None
        self.active_seconds = 0.0
        self._ocr_text: Optional[str] = None
        self.previous_tick = time.monotonic()

    def poll(self) -> None:
        now_tick = time.monotonic()
        now = datetime.now().astimezone()
        idle_seconds = get_idle_seconds()
        active_cutoff = now_tick - max(
            0.0, idle_seconds - self.config.tempo_inatividade_segundos
        )
        active_until = min(now_tick, active_cutoff)
        self.active_seconds += max(0.0, active_until - self.previous_tick)

        detected = get_active_window(self.logger)
        if detected is not None and is_blacklisted(detected, self.config):
            detected = None

        if detected != self.window:
            self._finish_segment(now)
            self.window = detected
            if detected is not None:
                self.started_at = now
                self.active_seconds = 0.0
                if self.reader is not None:
                    self._ocr_text = self.reader.read_primary_screen(self.logger)
                else:
                    self._ocr_text = None

        self.previous_tick = now_tick
        if self.status_callback is not None:
            self.status_callback(
                self.window,
                self.active_seconds,
                idle_seconds >= self.config.tempo_inatividade_segundos,
            )

    def _finish_segment(self, ended_at: datetime) -> None:
        if (
            self.window is None
            or self.started_at is None
            or self.active_seconds <= 0
        ):
            self.started_at = None
            self.active_seconds = 0.0
            self._ocr_text = None
            return

        self.connection.execute(
            """
            INSERT INTO atividades
                (inicio, fim, duracao_segundos, processo, titulo_janela, texto_ocr)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                self.started_at.isoformat(timespec="seconds"),
                ended_at.isoformat(timespec="seconds"),
                round(self.active_seconds, 2),
                self.window.process_name,
                self.window.title,
                self._ocr_text,
            ),
        )
        self.connection.commit()
        self.logger.info(
            "Segmento registrado: processo=%s duração=%.2fs",
            self.window.process_name,
            self.active_seconds,
        )
        self.started_at = None
        self.active_seconds = 0.0
        self._ocr_text = None

    def run(self, stop_event: Optional[threading.Event] = None) -> None:
        self.window = get_active_window(self.logger)
        if self.window is not None and is_blacklisted(self.window, self.config):
            self.window = None
        if self.window is not None:
            self.started_at = datetime.now().astimezone()
            self._ocr_text = (
                self.reader.read_primary_screen(self.logger)
                if self.reader is not None
                else None
            )

        self.logger.info("Monitoramento iniciado.")
        try:
            while stop_event is None or not stop_event.is_set():
                self.poll()
                time.sleep(POLL_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            self.logger.info("Encerramento solicitado.")
        finally:
            self._finish_segment(datetime.now().astimezone())


def run_monitor(
    stop_event: Optional[threading.Event] = None,
    status_callback: Optional[StatusCallback] = None,
) -> None:
    logger = setup_logging()
    config = load_config()
    with closing(sqlite3.connect(DATABASE_PATH)) as connection:
        create_database(connection)
        ActivityMonitor(
            connection,
            config,
            logger,
            status_callback=status_callback,
        ).run(stop_event)


def main() -> int:
    logger = setup_logging()
    try:
        run_monitor()
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        logger.exception("Monitoramento encerrado por erro: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
