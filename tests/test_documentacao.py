import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import documentacao


class DocumentationSessionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_directory.cleanup)
        self.database_path = Path(self.temp_directory.name) / "atividades.db"
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute(
                """
                CREATE TABLE atividades (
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
            documentacao.initialize_schema(connection)

    def _insert_activity(self, ocr_text: str) -> None:
        start = datetime.now().astimezone()
        end = start + timedelta(seconds=30)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute(
                """
                INSERT INTO atividades
                    (inicio, fim, duracao_segundos, processo, titulo_janela, texto_ocr)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    start.isoformat(timespec="seconds"),
                    end.isoformat(timespec="seconds"),
                    30,
                    "app.exe",
                    "Formulário principal",
                    ocr_text,
                ),
            )
            connection.commit()

    def test_manual_exports_notes_without_ocr_by_default(self) -> None:
        session_id = documentacao.start_session(
            self.database_path, "Processo de teste", False
        )
        documentacao.add_step(
            self.database_path,
            session_id,
            "Abrir o formulário e validar os campos.",
            "app.exe",
            "Formulário principal",
        )
        self._insert_activity("TEXTO PRIVADO DO OCR")

        manual_path = documentacao.finish_session(self.database_path, session_id)
        manual = manual_path.read_text(encoding="utf-8")

        self.assertIn("Abrir o formulário", manual)
        self.assertIn("Formulário principal", manual)
        self.assertNotIn("TEXTO PRIVADO DO OCR", manual)
        self.assertIsNone(documentacao.get_open_session(self.database_path))

    def test_manual_includes_ocr_only_when_session_opted_in(self) -> None:
        session_id = documentacao.start_session(
            self.database_path, "Processo com OCR", True
        )
        session_start = datetime.now().astimezone() - timedelta(seconds=20)
        row_start = session_start + timedelta(seconds=5)
        row_end = session_start + timedelta(seconds=15)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute(
                "UPDATE sessoes_documentacao SET inicio = ? WHERE id = ?",
                (session_start.isoformat(timespec="seconds"), session_id),
            )
            connection.execute(
                """
                INSERT INTO atividades
                    (inicio, fim, duracao_segundos, processo, titulo_janela, texto_ocr)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    row_start.isoformat(timespec="seconds"),
                    row_end.isoformat(timespec="seconds"),
                    10,
                    "app.exe",
                    "Formulário principal",
                    "TEXTO OCR AUTORIZADO",
                ),
            )
            connection.commit()

        manual_path = documentacao.finish_session(self.database_path, session_id)
        manual = manual_path.read_text(encoding="utf-8")

        self.assertIn("TEXTO OCR AUTORIZADO", manual)

    def test_manual_includes_overlapping_window_with_estimated_duration(self) -> None:
        session_id = documentacao.start_session(
            self.database_path, "Processo em andamento", False
        )
        session_start = datetime.now().astimezone() - timedelta(seconds=20)
        row_start = session_start - timedelta(seconds=60)
        row_end = session_start + timedelta(seconds=60)
        with closing(sqlite3.connect(self.database_path)) as connection:
            connection.execute(
                "UPDATE sessoes_documentacao SET inicio = ? WHERE id = ?",
                (session_start.isoformat(timespec="seconds"), session_id),
            )
            connection.execute(
                """
                INSERT INTO atividades
                    (inicio, fim, duracao_segundos, processo, titulo_janela, texto_ocr)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    row_start.isoformat(timespec="seconds"),
                    row_end.isoformat(timespec="seconds"),
                    60,
                    "app.exe",
                    "Janela em andamento",
                    None,
                ),
            )
            connection.commit()

        manual_path = documentacao.finish_session(self.database_path, session_id)
        manual = manual_path.read_text(encoding="utf-8")

        self.assertIn("Janela em andamento", manual)
        self.assertIn("(estimado)", manual)
        self.assertIn("limitados ao período documentado", manual)


if __name__ == "__main__":
    unittest.main()
