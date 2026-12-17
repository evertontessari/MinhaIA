import re
import sqlite3
import unicodedata
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional


MINIMUM_DOCUMENTED_SECONDS = 5


def initialize_schema(connection: sqlite3.Connection) -> None:
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS sessoes_documentacao (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nome TEXT NOT NULL,
            inicio TEXT NOT NULL,
            fim TEXT,
            incluir_ocr INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS etapas_documentacao (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sessao_id INTEGER NOT NULL,
            registrado_em TEXT NOT NULL,
            processo TEXT,
            titulo_janela TEXT,
            descricao TEXT NOT NULL,
            FOREIGN KEY (sessao_id)
                REFERENCES sessoes_documentacao(id)
                ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_etapas_documentacao_sessao
            ON etapas_documentacao(sessao_id, registrado_em);
        """
    )
    connection.commit()


def get_open_session(database_path: Path) -> Optional[Dict[str, object]]:
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            """
            SELECT id, nome, inicio, incluir_ocr
            FROM sessoes_documentacao
            WHERE fim IS NULL
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    return dict(row) if row is not None else None


def start_session(database_path: Path, name: str, include_ocr: bool) -> int:
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Informe o nome do processo que será documentado.")

    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        open_session = connection.execute(
            "SELECT id FROM sessoes_documentacao WHERE fim IS NULL LIMIT 1"
        ).fetchone()
        if open_session is not None:
            raise ValueError("Já existe uma sessão de documentação em andamento.")

        cursor = connection.execute(
            """
            INSERT INTO sessoes_documentacao (nome, inicio, incluir_ocr)
            VALUES (?, ?, ?)
            """,
            (
                clean_name,
                datetime.now().astimezone().isoformat(timespec="seconds"),
                int(include_ocr),
            ),
        )
        connection.commit()
        return int(cursor.lastrowid)


def add_step(
    database_path: Path,
    session_id: int,
    description: str,
    process_name: Optional[str],
    window_title: Optional[str],
) -> int:
    clean_description = description.strip()
    if not clean_description:
        raise ValueError("Descreva a etapa antes de registrá-la.")

    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        cursor = connection.execute(
            """
            INSERT INTO etapas_documentacao
                (sessao_id, registrado_em, processo, titulo_janela, descricao)
            SELECT ?, ?, ?, ?, ?
            WHERE EXISTS (
                SELECT 1 FROM sessoes_documentacao
                WHERE id = ? AND fim IS NULL
            )
            """,
            (
                session_id,
                datetime.now().astimezone().isoformat(timespec="seconds"),
                process_name,
                window_title,
                clean_description,
                session_id,
            ),
        )
        if cursor.rowcount != 1:
            raise ValueError("A sessão foi encerrada; inicie outra para adicionar etapas.")
        connection.commit()
        return int(cursor.lastrowid)


def list_steps(database_path: Path, session_id: int) -> List[Dict[str, object]]:
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT registrado_em, processo, titulo_janela, descricao
            FROM etapas_documentacao
            WHERE sessao_id = ?
            ORDER BY registrado_em, id
            """,
            (session_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def _escape_cell(value: Optional[str]) -> str:
    if not value:
        return "—"
    return value.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _slug(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value)
    ascii_name = normalized.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", ascii_name).strip("_").lower()
    return slug or "processo"


def _render_manual(
    database_path: Path,
    session_id: int,
    ended_at: str,
) -> str:
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        session = connection.execute(
            """
            SELECT nome, inicio, incluir_ocr
            FROM sessoes_documentacao
            WHERE id = ?
            """,
            (session_id,),
        ).fetchone()
        if session is None:
            raise ValueError("Sessão de documentação não encontrada.")

        steps = connection.execute(
            """
            SELECT registrado_em, processo, titulo_janela, descricao
            FROM etapas_documentacao
            WHERE sessao_id = ?
            ORDER BY registrado_em, id
            """,
            (session_id,),
        ).fetchall()
        activity_rows = connection.execute(
            """
            SELECT inicio, fim, duracao_segundos, processo, titulo_janela, texto_ocr
            FROM atividades
            WHERE substr(fim, 1, 10) >= ?
              AND substr(inicio, 1, 10) <= ?
            ORDER BY inicio, id
            """,
            (
                session["inicio"][:10],
                ended_at[:10],
            ),
        ).fetchall()

    session_start = datetime.fromisoformat(session["inicio"])
    session_end = datetime.fromisoformat(ended_at)
    activities = []
    for row in activity_rows:
        row_start = datetime.fromisoformat(row["inicio"])
        row_end = datetime.fromisoformat(row["fim"])
        duration = float(row["duracao_segundos"])
        if row_end <= session_start or row_start >= session_end:
            continue

        overlap_start = max(row_start, session_start)
        overlap_end = min(row_end, session_end)
        segment_seconds = (row_end - row_start).total_seconds()
        overlap_seconds = (overlap_end - overlap_start).total_seconds()
        if segment_seconds <= 0 or overlap_seconds <= 0:
            continue

        clipped = overlap_start != row_start or overlap_end != row_end
        active_duration = (
            duration * overlap_seconds / segment_seconds if clipped else duration
        )
        if active_duration < MINIMUM_DOCUMENTED_SECONDS:
            continue
        activities.append(
            (
                row,
                active_duration,
                overlap_start,
                overlap_end,
                clipped,
                row_start,
            )
        )

    lines = [
        f"# Rascunho de procedimento — {session['nome']}",
        "",
        f"- **Início:** {session_start.strftime('%d/%m/%Y %H:%M:%S')}",
        f"- **Fim:** {session_end.strftime('%d/%m/%Y %H:%M:%S')}",
        f"- **Etapas anotadas:** {len(steps)}",
        "",
        "## Objetivo",
        "",
        "_Descreva o objetivo e o resultado esperado deste processo._",
        "",
        "## Etapas descritas pelo usuário",
        "",
    ]

    if steps:
        for index, step in enumerate(steps, start=1):
            step_time = datetime.fromisoformat(step["registrado_em"])
            lines.extend(
                [
                    f"### {index}. Etapa — {step_time.strftime('%H:%M:%S')}",
                    "",
                    f"- **Aplicativo:** {_escape_cell(step['processo'])}",
                    f"- **Janela:** {_escape_cell(step['titulo_janela'])}",
                    "",
                    str(step["descricao"]).strip(),
                    "",
                ]
            )
    else:
        lines.extend(
            [
                "_Nenhuma etapa foi anotada. Use as janelas observadas abaixo "
                "como contexto e complete as ações manualmente._",
                "",
            ]
        )

    lines.extend(["## Janelas observadas", ""])
    if activities:
        if any(clipped for _, _, _, _, clipped, _ in activities):
            lines.extend(
                [
                    "_Segmentos que atravessam o início ou o fim da sessão são "
                    "limitados ao período documentado; sua duração ativa é estimada "
                    "proporcionalmente._",
                    "",
                ]
            )
        lines.extend(
            [
                "| Início | Fim | Duração ativa | Aplicativo | Título da janela |",
                "|---|---|---:|---|---|",
            ]
        )
        for row, duration, row_start, row_end, clipped, _ in activities:
            duration_label = (
                f"~{round(duration)} s (estimado)"
                if clipped
                else f"{round(duration)} s"
            )
            lines.append(
                f"| {row_start.strftime('%H:%M:%S')} "
                f"| {row_end.strftime('%H:%M:%S')} "
                f"| {duration_label} "
                f"| {_escape_cell(row['processo'])} "
                f"| {_escape_cell(row['titulo_janela'])} |"
            )
    else:
        lines.append("Nenhuma janela elegível foi registrada durante a sessão.")

    ocr_rows = [
        row
        for row, _, _, _, clipped, _ in activities
        if session["incluir_ocr"] and row["texto_ocr"] and not clipped
    ]
    if ocr_rows:
        lines.extend(["", "## Texto OCR capturado (revise antes de compartilhar)", ""])
        lines.append(
            "Este conteúdo pode incluir informações pessoais ou confidenciais."
        )
        for row in ocr_rows:
            captured_at = datetime.fromisoformat(row["inicio"])
            lines.extend(
                [
                    "",
                    f"### {captured_at.strftime('%H:%M:%S')} — "
                    f"{_escape_cell(row['processo'])}",
                    "",
                    "````text",
                    str(row["texto_ocr"]).strip(),
                    "````",
                ]
            )

    lines.extend(
        [
            "",
            "## Pontos a confirmar",
            "",
            "- Entradas necessárias e de onde vêm.",
            "- Regras de decisão, exceções e caminhos alternativos.",
            "- Saída esperada e como validar que o processo terminou corretamente.",
            "",
            "## Prompt sugerido para IA",
            "",
            "Com base exclusivamente nas etapas anotadas e nas janelas observadas, "
            "redija um manual operacional. Não invente cliques, decisões ou regras "
            "que não estejam documentados; marque lacunas como **[confirmar com o "
            "responsável]**. Organize em objetivo, pré-requisitos, entradas, passos "
            "numerados, exceções, validação final e pontos pendentes. Diferencie "
            "observações automáticas das instruções escritas pelo usuário.",
            "",
            "> O monitor registra apenas mudanças de janela e duração. Ele não "
            "captura cliques nem teclas; revise e complete o procedimento antes de "
            "usá-lo como manual oficial.",
            "",
        ]
    )
    return "\n".join(lines)


def finish_session(database_path: Path, session_id: int) -> Path:
    finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
    with closing(sqlite3.connect(database_path, timeout=5)) as connection:
        row = connection.execute(
            "SELECT nome, inicio, fim FROM sessoes_documentacao WHERE id = ?",
            (session_id,),
        ).fetchone()
        if row is None:
            raise ValueError("Sessão de documentação não encontrada.")
        if row[2] is None:
            connection.execute(
                "UPDATE sessoes_documentacao SET fim = ? WHERE id = ?",
                (finished_at, session_id),
            )
            connection.commit()
        else:
            finished_at = row[2]
        session_name, started_at = row[0], row[1]

    content = _render_manual(database_path, session_id, finished_at)
    output_dir = database_path.parent / "manuais"
    output_dir.mkdir(parents=True, exist_ok=True)
    start = datetime.fromisoformat(started_at)
    base_name = f"manual_{_slug(session_name)}_{start.strftime('%Y%m%d_%H%M')}_{session_id}"
    output_path = output_dir / f"{base_name}.md"
    suffix = 2
    while output_path.exists():
        output_path = output_dir / f"{base_name}_{suffix}.md"
        suffix += 1
    output_path.write_text(content, encoding="utf-8")
    return output_path
