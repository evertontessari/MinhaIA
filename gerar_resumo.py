import argparse
import ntpath
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, time as day_time, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple


BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "atividades.db"
REPORT_PATH = BASE_DIR / "resumo_diario.md"
MINIMUM_SEGMENT_SECONDS = 5
TOP_TITLE_LIMIT = 15
TOP_TRANSITION_LIMIT = 10
BLOCK_MINUTES = 30
IGNORED_TRANSITION_PROCESSES = {"explorer.exe", "pythonw.exe"}
EXPLORER_TITLE = "Explorador de Arquivos (agrupado)"


def format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, seconds_left = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}min"
    if minutes:
        return f"{minutes}min {seconds_left:02d}s"
    return f"{seconds_left}s"


def escape_markdown(value: str) -> str:
    return value.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def process_key(process_name: str) -> str:
    return ntpath.basename(process_name.replace("/", "\\")).casefold()


def count_transitions(
    rows: Sequence[sqlite3.Row],
    period_start: Optional[date] = None,
    period_end: Optional[date] = None,
) -> List[Tuple[str, str, int]]:
    counts: Dict[Tuple[str, str], int] = defaultdict(int)
    display_names: Dict[str, str] = {}
    previous: Optional[Tuple[str, str]] = None

    for row in rows:
        process_name = str(row["processo"]).strip()
        key = process_key(process_name)
        if key in IGNORED_TRANSITION_PROCESSES:
            previous = None
            continue
        if float(row["duracao_segundos"]) < MINIMUM_SEGMENT_SECONDS:
            continue

        display_names.setdefault(key, process_name)
        current_start = datetime.fromisoformat(row["inicio"])
        current_date = current_start.date()
        if previous is not None and (
            period_start is None or current_date >= period_start
        ) and (period_end is None or current_date <= period_end):
            previous_key, _ = previous
            if previous_key != key:
                counts[tuple(sorted((previous_key, key)))] += 1
        previous = (key, process_name)

    ranked = sorted(
        counts.items(),
        key=lambda item: (-item[1], item[0][0], item[0][1]),
    )[:TOP_TRANSITION_LIMIT]
    return [
        (display_names[first], display_names[second], count)
        for (first, second), count in ranked
    ]


def _allocate_segment_to_blocks(
    start: datetime,
    end: datetime,
    duration_seconds: float,
    period_start: date,
    period_end: date,
) -> List[Tuple[datetime, float]]:
    zone = start.tzinfo
    range_start = datetime.combine(period_start, day_time.min, tzinfo=zone)
    range_end = datetime.combine(
        period_end + timedelta(days=1),
        day_time.min,
        tzinfo=zone,
    )
    elapsed = (end - start).total_seconds()

    if elapsed <= 0:
        if not range_start <= start < range_end:
            return []
        block_start = start.replace(
            minute=(start.minute // BLOCK_MINUTES) * BLOCK_MINUTES,
            second=0,
            microsecond=0,
        )
        return [(block_start, duration_seconds)]

    overlap_start = max(start, range_start)
    overlap_end = min(end, range_end)
    if overlap_end <= overlap_start:
        return []

    allocation = []
    cursor = overlap_start
    while cursor < overlap_end:
        block_start = cursor.replace(
            minute=(cursor.minute // BLOCK_MINUTES) * BLOCK_MINUTES,
            second=0,
            microsecond=0,
        )
        block_end = block_start + timedelta(minutes=BLOCK_MINUTES)
        piece_end = min(overlap_end, block_end)
        piece_seconds = (piece_end - cursor).total_seconds()
        share = duration_seconds * piece_seconds / elapsed
        allocation.append((block_start, share))
        cursor = piece_end
    return allocation


def _load_period_rows(
    database_path: Path,
    period_start: date,
    period_end: date,
) -> Tuple[List[sqlite3.Row], bool]:
    if not database_path.is_file():
        return [], False

    with closing(sqlite3.connect(database_path)) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT id, inicio, fim, duracao_segundos, processo, titulo_janela
            FROM atividades
            WHERE substr(inicio, 1, 10) <= ?
              AND substr(fim, 1, 10) >= ?
            ORDER BY inicio, id
            """,
            (period_end.isoformat(), period_start.isoformat()),
        ).fetchall()
    return rows, True


def build_period_report(
    database_path: Path,
    period_start: date,
    period_end: date,
) -> str:
    if period_end < period_start:
        raise ValueError("A data final do período não pode anteceder a data inicial.")

    raw_rows, database_available = _load_period_rows(
        database_path, period_start, period_end
    )
    noisy_count = 0
    app_totals: Dict[str, float] = defaultdict(float)
    app_display: Dict[str, str] = {}
    title_totals: Dict[str, float] = defaultdict(float)
    block_totals: Dict[datetime, Dict[str, float]] = defaultdict(
        lambda: defaultdict(float)
    )
    daily_app_totals: Dict[Tuple[date, str], float] = defaultdict(float)
    total_seconds = 0.0
    included_count = 0

    for row in raw_rows:
        duration = float(row["duracao_segundos"])
        if duration < MINIMUM_SEGMENT_SECONDS:
            noisy_count += 1
            continue

        process_name = str(row["processo"]).strip()
        app_key = process_key(process_name)
        app_display.setdefault(app_key, process_name)
        title = str(row["titulo_janela"]).strip()
        title_key = EXPLORER_TITLE if app_key == "explorer.exe" else title
        start = datetime.fromisoformat(row["inicio"])
        end = datetime.fromisoformat(row["fim"])
        block_label = (
            "Explorador de Arquivos"
            if app_key == "explorer.exe"
            else f"{process_name} — {title}"
        )

        allocations = _allocate_segment_to_blocks(
            start,
            end,
            duration,
            period_start,
            period_end,
        )
        if not allocations:
            continue

        included_count += 1
        for block_start, seconds in allocations:
            app_totals[app_key] += seconds
            title_totals[title_key] += seconds
            block_totals[block_start][block_label] += seconds
            daily_app_totals[(block_start.date(), app_key)] += seconds
            total_seconds += seconds

    title_rows = sorted(
        title_totals.items(),
        key=lambda item: (-item[1], item[0].casefold()),
    )
    visible_titles = title_rows[:TOP_TITLE_LIMIT]
    other_seconds = sum(seconds for _, seconds in title_rows[TOP_TITLE_LIMIT:])
    if other_seconds:
        existing_other = next(
            (index for index, (title, _) in enumerate(visible_titles) if title == "Outros"),
            None,
        )
        if existing_other is None:
            visible_titles.append(("Outros", other_seconds))
        else:
            title, seconds = visible_titles[existing_other]
            visible_titles[existing_other] = (title, seconds + other_seconds)

    transitions = count_transitions(
        raw_rows,
        period_start=period_start,
        period_end=period_end,
    )
    is_week = period_start != period_end
    if is_week:
        period_label = (
            f"{period_start.strftime('%d/%m/%Y')} a {period_end.strftime('%d/%m/%Y')}"
        )
        heading = "Resumo de atividades — últimos 7 dias"
    else:
        period_label = period_start.strftime("%d/%m/%Y")
        heading = f"Resumo de atividades — {period_label}"

    lines = [
        f"# {heading}",
        "",
        f"- **Período:** {period_label}",
        f"- **Tempo ativo estimado:** {format_duration(total_seconds)}",
        f"- **Períodos válidos:** {included_count}",
        f"- **Registros ignorados por ruído (<{MINIMUM_SEGMENT_SECONDS}s):** "
        f"{noisy_count}",
    ]
    if not database_available:
        lines.extend(
            [
                "- **Aviso:** `atividades.db` ainda não existe. Inicie o monitoramento "
                "e gere o resumo novamente para incluir dados.",
            ]
        )

    lines.extend(["", "## Tempo por aplicativo", ""])
    if app_totals:
        lines.extend(["| Aplicativo/processo | Tempo ativo |", "|---|---:|"])
        ranked_apps = sorted(
            app_totals.items(),
            key=lambda item: (-item[1], app_display[item[0]].casefold()),
        )
        for key, seconds in ranked_apps:
            lines.append(
                f"| {escape_markdown(app_display[key])} | {format_duration(seconds)} |"
            )
    else:
        lines.append("Nenhuma atividade válida neste período.")

    lines.extend(["", "## Tempo por título de janela", ""])
    if visible_titles:
        lines.extend(["| Título | Tempo ativo |", "|---|---:|"])
        for title, seconds in visible_titles:
            lines.append(f"| {escape_markdown(title)} | {format_duration(seconds)} |")
    else:
        lines.append("Nenhum título de janela válido neste período.")

    if is_week:
        lines.extend(["", "## Resumo por dia", ""])
        for current_day in (
            period_start + timedelta(days=offset)
            for offset in range((period_end - period_start).days + 1)
        ):
            day_apps = [
                (key, seconds)
                for (day, key), seconds in daily_app_totals.items()
                if day == current_day
            ]
            if not day_apps:
                continue
            day_total = sum(seconds for _, seconds in day_apps)
            top_apps = sorted(
                day_apps,
                key=lambda item: (-item[1], app_display[item[0]].casefold()),
            )[:3]
            top_text = ", ".join(
                f"{app_display[key]} ({format_duration(seconds)})"
                for key, seconds in top_apps
            )
            lines.append(
                f"- **{current_day.strftime('%d/%m')}** — "
                f"{format_duration(day_total)}; principais: {escape_markdown(top_text)}."
            )

    lines.extend(["", "## Transições mais frequentes", ""])
    lines.append(
        "Contagem de mudanças consecutivas entre processos diferentes; ida e volta "
        "são somadas. `explorer.exe` e `pythonw.exe` interrompem a sequência e não "
        "entram na contagem."
    )
    lines.append("")
    if transitions:
        lines.extend(["| Par de aplicativos | Transições |", "|---|---:|"])
        for app_a, app_b, count in transitions:
            lines.append(
                f"| {escape_markdown(app_a)} ↔ {escape_markdown(app_b)} "
                f"| {count} trocas |"
            )
    else:
        lines.append("Nenhuma transição válida entre aplicativos neste período.")

    lines.extend(["", "## Blocos de atividade (a cada 30 minutos)", ""])
    lines.append(
        "A duração de cada período é distribuída proporcionalmente entre o início e "
        "o fim registrados. Como o banco guarda a duração agregada, pausas dentro "
        "de um período não podem ser posicionadas com precisão dentro do bloco."
    )
    lines.append("")
    if block_totals:
        lines.extend(
            [
                "| Faixa | Tempo ativo | Principais aplicativos/janelas |",
                "|---|---:|---|",
            ]
        )
        for block_start in sorted(block_totals):
            block_end = block_start + timedelta(minutes=BLOCK_MINUTES)
            if is_week:
                block_label = (
                    f"{block_start.strftime('%d/%m')} "
                    f"{block_start.strftime('%H:%M')} - {block_end.strftime('%H:%M')}"
                )
            else:
                block_label = (
                    f"{block_start.strftime('%H:%M')} - {block_end.strftime('%H:%M')}"
                )
            applications = sorted(
                block_totals[block_start].items(),
                key=lambda item: (-item[1], item[0].casefold()),
            )[:3]
            top_text = "; ".join(
                f"{escape_markdown(name)} ({format_duration(seconds)})"
                for name, seconds in applications
            )
            block_seconds = sum(block_totals[block_start].values())
            lines.append(
                f"| {block_label} | {format_duration(block_seconds)} | {top_text} |"
            )
    else:
        lines.append("Nenhum bloco com atividade válida neste período.")

    lines.extend(
        [
            "",
            "> Relatório local. O texto OCR não é incluído; se ativado, permanece "
            "somente no banco local. Os títulos de janela podem conter dados sensíveis.",
            "",
        ]
    )
    return "\n".join(lines)


def build_report(database_path: Path, report_date: date) -> str:
    return build_period_report(database_path, report_date, report_date)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera um resumo local de atividades a partir do banco SQLite."
    )
    parser.add_argument(
        "period",
        nargs="?",
        help="Data no formato AAAA-MM-DD ou 'semana' para os últimos 7 dias.",
    )
    parser.add_argument(
        "--data",
        type=date.fromisoformat,
        dest="legacy_date",
        help="Alias compatível para informar uma data específica.",
    )
    args = parser.parse_args(argv)
    if args.period is not None and args.legacy_date is not None:
        parser.error("Use a data posicional ou --data, não ambos.")

    if args.period and args.period.casefold() == "semana":
        args.period_end = date.today()
        args.period_start = args.period_end - timedelta(days=6)
        args.is_week = True
    else:
        date_value = args.legacy_date
        if args.period is not None:
            try:
                date_value = date.fromisoformat(args.period)
            except ValueError:
                parser.error(
                    "Período inválido. Use uma data AAAA-MM-DD ou a palavra 'semana'."
                )
        if date_value is None:
            date_value = date.today()
        args.period_start = date_value
        args.period_end = date_value
        args.is_week = False
    return args


def main() -> int:
    args = parse_args()
    try:
        report = build_period_report(
            DATABASE_PATH,
            args.period_start,
            args.period_end,
        )
        REPORT_PATH.write_text(report, encoding="utf-8")
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"Erro ao gerar o relatório: {exc}", file=sys.stderr)
        return 1

    print(f"Relatório salvo em: {REPORT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
