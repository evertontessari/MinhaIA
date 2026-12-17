import json
import os
import queue
import sqlite3
import threading
import tkinter as tk
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Dict, List, Optional, Sequence, Tuple

import documentacao
import gerar_resumo
import monitor


BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
DATABASE_PATH = BASE_DIR / "atividades.db"
REPORT_PATH = BASE_DIR / "resumo_diario.md"
REFRESH_INTERVAL_MS = 2500
RANKING_LIMIT = 5
RECENT_LIMIT = 8

BACKGROUND = "#f4f7fb"
CARD = "#ffffff"
INK = "#172b4d"
MUTED = "#60708a"
ACCENT = "#087e8b"
ACCENT_DARK = "#06636d"


def read_today_rows(database_path: Path, today: date) -> List[sqlite3.Row]:
    if not database_path.is_file():
        return []

    with closing(sqlite3.connect(database_path, timeout=1)) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            """
            SELECT id, inicio, fim, duracao_segundos, processo, titulo_janela
            FROM atividades
            WHERE substr(inicio, 1, 10) = ?
            ORDER BY inicio, id
            """,
            (today.isoformat(),),
        ).fetchall()


class ActivityApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("MinhaIA | Monitor local")
        self.root.geometry("1120x900")
        self.root.minsize(900, 740)
        self.root.configure(bg=BACKGROUND)

        self.stop_event: Optional[threading.Event] = None
        self.worker: Optional[threading.Thread] = None
        self.messages = queue.Queue()
        self.closing = False
        self.documentation_session_id: Optional[int] = None
        self.finish_session_when_stopped = False

        self.inactivity_var = tk.StringVar(value="60")
        self.ocr_var = tk.BooleanVar(value=False)
        self.session_name_var = tk.StringVar()
        self.include_ocr_in_manual_var = tk.BooleanVar(value=False)
        self.session_status_var = tk.StringVar(value="Nenhum processo em documentação.")
        self.documentation_context_var = tk.StringVar(
            value="Inicie o monitoramento para associar etapas às janelas."
        )
        self.status_var = tk.StringVar(value="Parado")
        self.current_window_var = tk.StringVar(value="Monitoramento parado")
        self.current_duration_var = tk.StringVar(value="0s")
        self.total_time_var = tk.StringVar(value="0s")
        self.segment_count_var = tk.StringVar(value="0")
        self.app_count_var = tk.StringVar(value="0")
        self.ocr_badge_var = tk.StringVar(value="OCR: desligado")
        self.privacy_var = tk.StringVar(value="OCR desativado")
        self.dashboard_note_var = tk.StringVar(
            value="Inicie o monitoramento para começar a registrar períodos de foco."
        )
        self.saved_config: Optional[monitor.Config] = None
        self.monitor_config: Optional[monitor.Config] = None
        self.current_window: Optional[monitor.ActiveWindow] = None
        self.current_seconds = 0.0
        self.current_idle = False
        self.received_monitor_status = False

        self.processes_text: tk.Text
        self.titles_text: tk.Text
        self.apps_tree: ttk.Treeview
        self.titles_tree: ttk.Treeview
        self.recent_tree: ttk.Treeview
        self.alternations_tree: ttk.Treeview
        self.steps_tree: ttk.Treeview
        self.step_notes: tk.Text
        self.documentation_name_entry: ttk.Entry
        self.include_ocr_check: ttk.Checkbutton
        self.start_documentation_button: ttk.Button
        self.finish_documentation_button: ttk.Button
        self.add_step_button: ttk.Button

        self._setup_styles()
        try:
            with closing(sqlite3.connect(DATABASE_PATH, timeout=5)) as connection:
                monitor.create_database(connection)
                documentacao.initialize_schema(connection)
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror(
                "Banco local indisponível",
                f"Não foi possível preparar o banco de atividades:\n{exc}",
                parent=self.root,
            )
        self._build_layout()
        self._load_settings()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._restore_open_documentation_session()
        self._refresh_status()
        self._process_messages()

    def _setup_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background=BACKGROUND)
        style.configure("Card.TFrame", background=CARD)
        style.configure(
            "Title.TLabel",
            background=BACKGROUND,
            foreground=INK,
            font=("Segoe UI", 22, "bold"),
        )
        style.configure(
            "Subtitle.TLabel",
            background=BACKGROUND,
            foreground=MUTED,
            font=("Segoe UI", 10),
        )
        style.configure(
            "Section.TLabel",
            background=CARD,
            foreground=INK,
            font=("Segoe UI", 12, "bold"),
        )
        style.configure(
            "Body.TLabel",
            background=CARD,
            foreground=MUTED,
            font=("Segoe UI", 10),
        )
        style.configure(
            "Status.TLabel",
            background=CARD,
            foreground=ACCENT_DARK,
            font=("Segoe UI", 13, "bold"),
        )
        style.configure(
            "Primary.TButton",
            background=ACCENT,
            foreground="white",
            font=("Segoe UI", 10, "bold"),
            padding=(16, 9),
            borderwidth=0,
        )
        style.map(
            "Primary.TButton",
            background=[("disabled", "#a9c5c8"), ("active", ACCENT_DARK)],
        )
        style.configure(
            "Secondary.TButton",
            background="#e8eef5",
            foreground=INK,
            font=("Segoe UI", 10, "bold"),
            padding=(14, 8),
            borderwidth=0,
        )
        style.map("Secondary.TButton", background=[("active", "#d9e3ed")])
        style.configure("TCheckbutton", background=CARD, foreground=INK)
        style.configure("TEntry", padding=6)
        style.configure(
            "TNotebook",
            background=BACKGROUND,
            borderwidth=0,
            tabmargins=(0, 0, 8, 0),
        )
        style.configure(
            "TNotebook.Tab",
            background="#e8eef5",
            foreground=MUTED,
            padding=(18, 9),
            font=("Segoe UI", 10, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", CARD)],
            foreground=[("selected", ACCENT_DARK)],
        )
        style.configure(
            "Dashboard.Treeview",
            background=CARD,
            fieldbackground=CARD,
            foreground=INK,
            rowheight=26,
            font=("Segoe UI", 9),
            borderwidth=0,
        )
        style.configure(
            "Dashboard.Treeview.Heading",
            background="#f2f6fa",
            foreground=MUTED,
            font=("Segoe UI", 9, "bold"),
            padding=(7, 6),
        )
        style.map(
            "Dashboard.Treeview",
            background=[("selected", "#d9eff0")],
            foreground=[("selected", INK)],
        )

    def _build_layout(self) -> None:
        outer = ttk.Frame(self.root, padding=(24, 18))
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 14))
        ttk.Label(header, text="MinhaIA", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Entenda seu dia de trabalho e encontre oportunidades de automação — com dados locais.",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(3, 0))

        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill="both", expand=True)
        dashboard = ttk.Frame(self.tabs, style="TFrame", padding=(0, 12, 0, 0))
        settings = ttk.Frame(self.tabs, style="TFrame", padding=(0, 12, 0, 0))
        documentation_tab = ttk.Frame(
            self.tabs, style="TFrame", padding=(0, 12, 0, 0)
        )
        self.tabs.add(dashboard, text="Painel do dia")
        self.tabs.add(settings, text="Privacidade e configurações")
        self.tabs.add(documentation_tab, text="Documentar processo")

        self._build_dashboard(dashboard)
        self._build_settings(settings)
        self._build_documentation(documentation_tab)

        ttk.Label(
            outer,
            text="Coleta local · Sem interceptação de teclado/mouse · Sem envio de dados",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(10, 0))

    def _build_dashboard(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.columnconfigure(1, weight=1)

        current_card = self._card(parent)
        current_card.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        current = ttk.Frame(current_card, style="Card.TFrame", padding=17)
        current.pack(fill="x")
        current.columnconfigure(0, weight=1)
        header = ttk.Frame(current, style="Card.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(header, text="Atividade atual", style="Section.TLabel").pack(
            side="left"
        )
        ttk.Label(header, textvariable=self.status_var, style="Status.TLabel").pack(
            side="right"
        )
        ttk.Label(
            header,
            textvariable=self.ocr_badge_var,
            style="Body.TLabel",
        ).pack(side="right", padx=(0, 14))
        ttk.Label(
            current,
            textvariable=self.current_window_var,
            style="Body.TLabel",
            wraplength=700,
        ).grid(row=1, column=0, sticky="w", pady=(8, 2))
        ttk.Label(
            current,
            textvariable=self.current_duration_var,
            style="Status.TLabel",
        ).grid(row=1, column=1, sticky="e", padx=(12, 0), pady=(8, 2))
        controls = ttk.Frame(current, style="Card.TFrame")
        controls.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.start_button = ttk.Button(
            controls,
            text="Iniciar monitoramento",
            style="Primary.TButton",
            command=self._start_monitor,
        )
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(
            controls,
            text="Pausar monitoramento",
            style="Secondary.TButton",
            command=self._stop_monitor,
            state="disabled",
        )
        self.stop_button.pack(side="left", padx=(9, 0))
        ttk.Button(
            controls,
            text="Gerar resumo de hoje",
            style="Secondary.TButton",
            command=self._generate_report,
        ).pack(side="right")

        metrics = ttk.Frame(parent)
        metrics.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        for column in range(3):
            metrics.columnconfigure(column, weight=1)
        self._metric_card(metrics, 0, "TEMPO ATIVO HOJE", self.total_time_var)
        self._metric_card(metrics, 1, "PERÍODOS DE FOCO", self.segment_count_var)
        self._metric_card(metrics, 2, "APLICATIVOS", self.app_count_var)

        self.apps_tree = self._tree_panel(
            parent,
            row=2,
            column=0,
            title="Aplicativos mais usados",
            columns=(
                ("app", "Aplicativo", 255, True),
                ("time", "Tempo", 90, False),
            ),
        )
        self.titles_tree = self._tree_panel(
            parent,
            row=2,
            column=1,
            title="Títulos de janela mais usados",
            columns=(
                ("title", "Título da janela", 270, True),
                ("time", "Tempo", 90, False),
            ),
        )
        self.alternations_tree = self._tree_panel(
            parent,
            row=3,
            column=0,
            title="Transições mais frequentes",
            columns=(
                ("pair", "Par de aplicativos", 290, True),
                ("count", "Transições", 90, False),
            ),
            description=(
                "Ida e volta somadas; Explorer.exe e Pythonw.exe são ignorados."
            ),
        )
        self.recent_tree = self._tree_panel(
            parent,
            row=3,
            column=1,
            title="Períodos recentes",
            columns=(
                ("time", "Início", 70, False),
                ("app", "Aplicativo", 120, True),
                ("title", "Janela", 175, True),
                ("duration", "Tempo", 75, False),
            ),
            height=6,
        )

        parent.rowconfigure(2, weight=1)
        parent.rowconfigure(3, weight=1)
        self.dashboard_note = ttk.Label(
            parent,
            textvariable=self.dashboard_note_var,
            style="Subtitle.TLabel",
            wraplength=1000,
        )
        self.dashboard_note.grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=(9, 0)
        )

    def _build_settings(self, parent: ttk.Frame) -> None:
        settings_card = self._card(parent)
        settings_card.pack(fill="both", expand=True)
        settings = ttk.Frame(settings_card, style="Card.TFrame", padding=20)
        settings.pack(fill="both", expand=True)
        ttk.Label(settings, text="Configurações", style="Section.TLabel").pack(
            anchor="w"
        )
        ttk.Label(
            settings,
            text="Ajuste o que pode ser registrado. As alterações valem no próximo início.",
            style="Body.TLabel",
        ).pack(anchor="w", pady=(4, 12))

        inactivity_row = ttk.Frame(settings, style="Card.TFrame")
        inactivity_row.pack(fill="x", pady=(0, 12))
        ttk.Label(
            inactivity_row,
            text="Pausar após inatividade (segundos)",
            style="Body.TLabel",
        ).pack(side="left")
        ttk.Entry(inactivity_row, textvariable=self.inactivity_var, width=9).pack(
            side="right"
        )

        ttk.Label(
            settings,
            text="Processos bloqueados (um nome por linha)",
            style="Body.TLabel",
        ).pack(anchor="w")
        self.processes_text = self._text_area(settings, height=3)
        self.processes_text.pack(fill="x", pady=(5, 11))

        ttk.Label(
            settings,
            text="Palavras bloqueadas nos títulos (uma por linha)",
            style="Body.TLabel",
        ).pack(anchor="w")
        self.titles_text = self._text_area(settings, height=3)
        self.titles_text.pack(fill="x", pady=(5, 10))

        ttk.Checkbutton(
            settings,
            text="Ativar OCR (texto reconhecido fica no banco local; imagens não são salvas)",
            variable=self.ocr_var,
        ).pack(anchor="w", pady=(0, 12))

        privacy_card = ttk.Frame(settings, style="Card.TFrame", padding=12)
        privacy_card.pack(fill="x", pady=(0, 13))
        ttk.Label(
            privacy_card,
            text="Privacidade",
            style="Section.TLabel",
        ).pack(anchor="w")
        ttk.Label(
            privacy_card,
            textvariable=self.privacy_var,
            style="Body.TLabel",
            wraplength=920,
        ).pack(anchor="w", pady=(5, 0))
        ttk.Label(
            privacy_card,
            text="Os títulos podem conter dados sensíveis. Use palavras de bloqueio; "
            "janelas bloqueadas não são gravadas.",
            style="Body.TLabel",
            wraplength=920,
        ).pack(anchor="w", pady=(5, 0))

        footer = ttk.Frame(settings, style="Card.TFrame")
        footer.pack(fill="x")
        self.save_button = ttk.Button(
            footer,
            text="Salvar configurações",
            style="Secondary.TButton",
            command=self._save_settings,
        )
        self.save_button.pack(side="left")
        ttk.Label(
            footer,
            text="Banco, configuração e relatório permanecem nesta pasta.",
            style="Body.TLabel",
        ).pack(side="right")

        ttk.Button(
            settings,
            text="Abrir pasta de dados",
            style="Secondary.TButton",
            command=self._open_data_folder,
        ).pack(anchor="w", pady=(14, 0))

    def _build_documentation(self, parent: ttk.Frame) -> None:
        card = self._card(parent)
        card.pack(fill="both", expand=True)
        content = ttk.Frame(card, style="Card.TFrame", padding=20)
        content.pack(fill="both", expand=True)
        content.columnconfigure(0, weight=1)

        ttk.Label(
            content,
            text="Documentação assistida de processo",
            style="Section.TLabel",
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            content,
            text=(
                "Nomeie o processo e anote cada ação importante. O monitor associa "
                "suas notas às janelas em uso; ele não grava cliques nem teclas."
            ),
            style="Body.TLabel",
            wraplength=950,
        ).grid(row=1, column=0, sticky="ew", pady=(5, 14))

        name_row = ttk.Frame(content, style="Card.TFrame")
        name_row.grid(row=2, column=0, sticky="ew")
        name_row.columnconfigure(1, weight=1)
        ttk.Label(
            name_row,
            text="Nome do processo",
            style="Body.TLabel",
        ).grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.documentation_name_entry = ttk.Entry(
            name_row, textvariable=self.session_name_var
        )
        self.documentation_name_entry.grid(
            row=0, column=1, sticky="ew"
        )

        options = ttk.Frame(content, style="Card.TFrame")
        options.grid(row=3, column=0, sticky="ew", pady=(9, 8))
        self.include_ocr_check = ttk.Checkbutton(
            options,
            text=(
                "Incluir OCR no manual (pode conter dados sensíveis; "
                "desativado por padrão)"
            ),
            variable=self.include_ocr_in_manual_var,
        )
        self.include_ocr_check.pack(side="left")

        controls = ttk.Frame(content, style="Card.TFrame")
        controls.grid(row=4, column=0, sticky="ew", pady=(2, 8))
        self.start_documentation_button = ttk.Button(
            controls,
            text="Iniciar documentação",
            style="Primary.TButton",
            command=self._start_documentation_session,
        )
        self.start_documentation_button.pack(side="left")
        self.finish_documentation_button = ttk.Button(
            controls,
            text="Finalizar e criar manual",
            style="Secondary.TButton",
            command=self._finish_documentation_session,
            state="disabled",
        )
        self.finish_documentation_button.pack(side="left", padx=(9, 0))
        ttk.Label(
            controls,
            textvariable=self.session_status_var,
            style="Body.TLabel",
        ).pack(side="right")

        ttk.Label(
            content,
            textvariable=self.documentation_context_var,
            style="Body.TLabel",
            wraplength=950,
        ).grid(row=5, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(
            content,
            text="Descreva a etapa: o que você fez, por que fez e qual resultado espera.",
            style="Body.TLabel",
        ).grid(row=6, column=0, sticky="w")
        self.step_notes = self._text_area(content, height=5)
        self.step_notes.grid(row=7, column=0, sticky="nsew", pady=(5, 8))
        content.rowconfigure(7, weight=1)
        self.add_step_button = ttk.Button(
            content,
            text="Registrar etapa",
            style="Secondary.TButton",
            command=self._add_documentation_step,
            state="disabled",
        )
        self.add_step_button.grid(row=8, column=0, sticky="w", pady=(0, 12))

        ttk.Label(content, text="Etapas anotadas", style="Section.TLabel").grid(
            row=9, column=0, sticky="w", pady=(0, 6)
        )
        self.steps_tree = ttk.Treeview(
            content,
            columns=("time", "app", "description"),
            show="headings",
            height=7,
            style="Dashboard.Treeview",
        )
        self.steps_tree.heading("time", text="Horário")
        self.steps_tree.heading("app", text="Aplicativo/janela")
        self.steps_tree.heading("description", text="Nota da etapa")
        self.steps_tree.column("time", width=90, minwidth=75, stretch=False)
        self.steps_tree.column("app", width=230, minwidth=150, stretch=True)
        self.steps_tree.column("description", width=580, minwidth=250, stretch=True)
        self.steps_tree.grid(row=10, column=0, sticky="nsew")
        steps_scrollbar = ttk.Scrollbar(
            content, orient="vertical", command=self.steps_tree.yview
        )
        self.steps_tree.configure(yscrollcommand=steps_scrollbar.set)
        steps_scrollbar.grid(row=10, column=1, sticky="ns")
        content.rowconfigure(10, weight=1)

        ttk.Label(
            content,
            text="Ao finalizar, um rascunho Markdown é salvo em .\\manuais. "
            "Nada é enviado automaticamente para uma IA.",
            style="Subtitle.TLabel",
            wraplength=950,
        ).grid(row=11, column=0, sticky="ew", pady=(9, 0))

    def _metric_card(
        self,
        parent: ttk.Frame,
        column: int,
        label: str,
        value: tk.StringVar,
    ) -> None:
        card = self._card(parent)
        card.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else 8, 0))
        content = ttk.Frame(card, style="Card.TFrame", padding=(15, 11))
        content.pack(fill="both", expand=True)
        ttk.Label(
            content,
            text=label,
            style="Body.TLabel",
        ).pack(anchor="w")
        ttk.Label(
            content,
            textvariable=value,
            style="Status.TLabel",
            font=("Segoe UI", 19, "bold"),
        ).pack(anchor="w", pady=(3, 0))

    def _tree_panel(
        self,
        parent: ttk.Frame,
        row: int,
        column: int,
        title: str,
        columns: Sequence[Tuple[str, str, int, bool]],
        height: int = 5,
        description: Optional[str] = None,
    ) -> ttk.Treeview:
        card = self._card(parent)
        card.grid(
            row=row,
            column=column,
            sticky="nsew",
            padx=(0, 6) if column == 0 else (6, 0),
            pady=(0, 12),
        )
        content = ttk.Frame(card, style="Card.TFrame", padding=13)
        content.pack(fill="both", expand=True)
        ttk.Label(content, text=title, style="Section.TLabel").pack(
            anchor="w", pady=(0, 4 if description else 8)
        )
        if description:
            ttk.Label(
                content,
                text=description,
                style="Body.TLabel",
                wraplength=480,
            ).pack(anchor="w", pady=(0, 6))
        column_ids = [item[0] for item in columns]
        tree = ttk.Treeview(
            content,
            columns=column_ids,
            show="headings",
            height=height,
            style="Dashboard.Treeview",
        )
        for column_id, heading, width, stretch in columns:
            tree.heading(column_id, text=heading)
            tree.column(
                column_id,
                width=width,
                minwidth=55,
                stretch=stretch,
                anchor="w" if stretch else "center",
            )
        tree.pack(fill="both", expand=True)
        return tree

    @staticmethod
    def _card(parent: ttk.Widget) -> ttk.Frame:
        return ttk.Frame(parent, style="Card.TFrame", padding=1)

    @staticmethod
    def _text_area(parent: ttk.Widget, height: int) -> tk.Text:
        return tk.Text(
            parent,
            height=height,
            wrap="word",
            undo=True,
            relief="solid",
            borderwidth=1,
            highlightthickness=1,
            highlightbackground="#dce4ee",
            highlightcolor=ACCENT,
            font=("Segoe UI", 10),
            padx=8,
            pady=6,
        )

    def _load_settings(self) -> None:
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            self.saved_config = monitor.load_config(CONFIG_PATH)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            messagebox.showerror(
                "Configuração inválida",
                f"Não foi possível carregar config.json:\n{exc}",
                parent=self.root,
            )
            return

        self.inactivity_var.set(str(raw.get("tempo_inatividade_segundos", 60)))
        self.ocr_var.set(raw.get("ativar_ocr", False))
        self._set_text(self.processes_text, raw.get("blacklist_processos", []))
        self._set_text(self.titles_text, raw.get("blacklist_palavras_titulo", []))
        self._update_privacy_status()

    def _restore_open_documentation_session(self) -> None:
        try:
            session = documentacao.get_open_session(DATABASE_PATH)
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror(
                "Falha ao recuperar documentação",
                f"Não foi possível consultar a sessão anterior:\n{exc}",
                parent=self.root,
            )
            return

        if session is None:
            return

        session_id = int(session["id"])
        session_name = str(session["nome"])
        resume = messagebox.askyesno(
            "Sessão interrompida",
            f"A documentação de “{session_name}” não foi finalizada.\n\n"
            "Deseja continuar essa sessão?",
            parent=self.root,
        )
        if resume:
            self.documentation_session_id = session_id
            self.session_name_var.set(session_name)
            self.include_ocr_in_manual_var.set(bool(session["incluir_ocr"]))
            self.session_status_var.set("Sessão recuperada; continue suas anotações.")
            self._set_documentation_controls(active=True)
            self._refresh_documentation_steps()
            if (
                bool(session["incluir_ocr"])
                and not (self.saved_config and self.saved_config.ativar_ocr)
            ):
                messagebox.showwarning(
                    "OCR não está ativo",
                    "A sessão foi configurada para incluir OCR, mas o monitor "
                    "atualmente está sem OCR. O manual não terá texto OCR novo "
                    "até você ativar o OCR e reiniciar o monitor.",
                    parent=self.root,
                )
            return

        try:
            output_path = documentacao.finish_session(DATABASE_PATH, session_id)
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror(
                "Falha ao finalizar documentação",
                f"A sessão anterior não foi exportada:\n{exc}",
                parent=self.root,
            )
            return
        messagebox.showinfo(
            "Manual criado",
            f"A sessão anterior foi finalizada. O rascunho foi salvo em:\n{output_path}",
            parent=self.root,
        )

    def _set_documentation_controls(self, active: bool) -> None:
        self.documentation_name_entry.configure(
            state="disabled" if active else "normal"
        )
        self.include_ocr_check.configure(state="disabled" if active else "normal")
        self.start_documentation_button.configure(
            state="disabled" if active else "normal"
        )
        self.finish_documentation_button.configure(
            state="normal" if active else "disabled"
        )
        self.add_step_button.configure(state="normal" if active else "disabled")

    def _start_documentation_session(self) -> None:
        if self.documentation_session_id is not None:
            return
        if self.worker is None or not self.worker.is_alive():
            messagebox.showinfo(
                "Inicie o monitoramento",
                "Inicie o monitoramento no painel antes de documentar um processo.",
                parent=self.root,
            )
            return
        if self.include_ocr_in_manual_var.get() and not (
            self.monitor_config and self.monitor_config.ativar_ocr
        ):
            messagebox.showwarning(
                "OCR desativado",
                "Para incluir OCR no manual, ative o OCR nas configurações e "
                "reinicie o monitor. Você também pode desmarcar essa opção.",
                parent=self.root,
            )
            return

        try:
            session_id = documentacao.start_session(
                DATABASE_PATH,
                self.session_name_var.get(),
                self.include_ocr_in_manual_var.get(),
            )
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror(
                "Não foi possível iniciar",
                str(exc),
                parent=self.root,
            )
            return

        self.documentation_session_id = session_id
        self.session_status_var.set("Documentando; registre cada etapa relevante.")
        self._set_documentation_controls(active=True)
        self._refresh_documentation_steps()

    def _add_documentation_step(self) -> None:
        if self.documentation_session_id is None:
            return
        description = self.step_notes.get("1.0", "end").strip()
        if not description:
            messagebox.showinfo(
                "Etapa sem descrição",
                "Escreva uma breve descrição antes de registrar a etapa.",
                parent=self.root,
            )
            return

        active_window = (
            self.current_window
            if self.received_monitor_status and not self.current_idle
            else None
        )
        try:
            documentacao.add_step(
                DATABASE_PATH,
                self.documentation_session_id,
                description,
                active_window.process_name if active_window else None,
                active_window.title if active_window else None,
            )
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror(
                "Não foi possível registrar a etapa",
                str(exc),
                parent=self.root,
            )
            return

        self.step_notes.delete("1.0", "end")
        self._refresh_documentation_steps()

    def _refresh_documentation_steps(self) -> None:
        for item in self.steps_tree.get_children():
            self.steps_tree.delete(item)
        if self.documentation_session_id is None:
            return

        try:
            steps = documentacao.list_steps(
                DATABASE_PATH, self.documentation_session_id
            )
        except (OSError, sqlite3.Error) as exc:
            messagebox.showerror(
                "Falha ao carregar etapas",
                f"Não foi possível carregar as anotações:\n{exc}",
                parent=self.root,
            )
            return

        for step in steps:
            registered = datetime.fromisoformat(str(step["registrado_em"]))
            process_name = step["processo"] or "—"
            title = step["titulo_janela"] or ""
            app_context = f"{process_name} — {title}" if title else process_name
            description = " ".join(str(step["descricao"]).split())
            if len(description) > 160:
                description = description[:157] + "..."
            self.steps_tree.insert(
                "",
                "end",
                values=(registered.strftime("%H:%M:%S"), app_context, description),
            )

    def _finish_documentation_session(self) -> None:
        if self.documentation_session_id is None:
            return

        if self.worker is not None and self.worker.is_alive():
            self.finish_session_when_stopped = True
            self.session_status_var.set("Pausando o monitor para consolidar os dados...")
            self._stop_monitor()
            return

        self._export_documentation_session()

    def _export_documentation_session(self) -> None:
        session_id = self.documentation_session_id
        if session_id is None:
            return

        try:
            output_path = documentacao.finish_session(DATABASE_PATH, session_id)
        except (OSError, sqlite3.Error, ValueError) as exc:
            self.session_status_var.set("Falha ao criar o manual; tente finalizar novamente.")
            messagebox.showerror(
                "Não foi possível criar o manual",
                str(exc),
                parent=self.root,
            )
            return

        self.documentation_session_id = None
        self.finish_session_when_stopped = False
        self.session_status_var.set(f"Manual salvo: {output_path.name}")
        self._set_documentation_controls(active=False)
        self._refresh_documentation_steps()
        if self.closing:
            return
        try:
            os.startfile(str(output_path))
        except OSError as exc:
            messagebox.showwarning(
                "Manual criado",
                f"O arquivo foi salvo, mas não foi possível abri-lo:\n"
                f"{output_path}\n\n{exc}",
                parent=self.root,
            )
            return
        messagebox.showinfo(
            "Manual criado",
            f"O rascunho foi salvo localmente em:\n{output_path}",
            parent=self.root,
        )

    @staticmethod
    def _set_text(widget: tk.Text, values: List[str]) -> None:
        widget.delete("1.0", "end")
        widget.insert("1.0", "\n".join(values))

    @staticmethod
    def _read_list(widget: tk.Text) -> List[str]:
        return [
            line.strip()
            for line in widget.get("1.0", "end").splitlines()
            if line.strip()
        ]

    def _settings_payload(self) -> dict:
        return {
            "tempo_inatividade_segundos": int(self.inactivity_var.get().strip()),
            "blacklist_processos": self._read_list(self.processes_text),
            "blacklist_palavras_titulo": self._read_list(self.titles_text),
            "ativar_ocr": self.ocr_var.get(),
        }

    def _save_settings(self, show_confirmation: bool = True) -> bool:
        try:
            payload = self._settings_payload()
            temp_path = CONFIG_PATH.with_suffix(".json.tmp")
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            monitor.load_config(temp_path)
            os.replace(temp_path, CONFIG_PATH)
            self.saved_config = monitor.load_config(CONFIG_PATH)
        except (OSError, TypeError, ValueError) as exc:
            try:
                if "temp_path" in locals() and temp_path.exists():
                    temp_path.unlink()
            except OSError:
                pass
            messagebox.showerror(
                "Não foi possível salvar",
                f"Verifique os valores e tente novamente:\n{exc}",
                parent=self.root,
            )
            return False

        self._update_privacy_status()
        if show_confirmation:
            messagebox.showinfo(
                "Configurações salvas",
                "As configurações foram salvas neste computador.",
                parent=self.root,
            )
        return True

    def _start_monitor(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            return
        if not self._save_settings(show_confirmation=False):
            return

        self.monitor_config = self.saved_config
        self.current_window = None
        self.current_seconds = 0.0
        self.current_idle = False
        self.received_monitor_status = False
        self.current_window_var.set("Aguardando a primeira leitura da janela ativa...")
        self.current_duration_var.set("0s")
        self.stop_event = threading.Event()
        self.worker = threading.Thread(
            target=self._monitor_worker,
            args=(self.stop_event,),
            name="activity-monitor",
            daemon=True,
        )
        self.worker.start()
        self.status_var.set("Iniciando...")
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self._refresh_dashboard_data()

    def _publish_activity(
        self,
        window: Optional[monitor.ActiveWindow],
        active_seconds: float,
        is_idle: bool,
    ) -> None:
        self.messages.put(("activity", (window, active_seconds, is_idle)))

    def _monitor_worker(self, stop_event: threading.Event) -> None:
        try:
            monitor.run_monitor(stop_event, self._publish_activity)
            self.messages.put(("stopped", None))
        except Exception as exc:
            self.messages.put(("error", str(exc)))

    def _stop_monitor(self) -> None:
        if self.stop_event is not None:
            self.stop_event.set()
            self.status_var.set("Parando...")
            self.stop_button.configure(state="disabled")

    def _process_messages(self) -> None:
        should_refresh = False
        try:
            while True:
                kind, detail = self.messages.get_nowait()
                if kind == "activity":
                    self.current_window, self.current_seconds, self.current_idle = detail
                    self.received_monitor_status = True
                    self._refresh_current_activity()
                elif kind == "error":
                    self.status_var.set("Erro")
                    self.current_window = None
                    self.current_seconds = 0.0
                    self.current_idle = False
                    self.received_monitor_status = False
                    self.documentation_context_var.set(
                        "Monitor indisponível; as etapas ainda podem ser anotadas."
                    )
                    messagebox.showerror(
                        "Falha no monitoramento",
                        detail,
                        parent=self.root,
                    )
                    should_refresh = True
                elif kind == "stopped":
                    self.status_var.set("Parado")
                    self.current_window = None
                    self.current_seconds = 0.0
                    self.current_idle = False
                    self.received_monitor_status = False
                    self.documentation_context_var.set(
                        "Monitor pausado; as etapas ainda podem ser anotadas."
                    )
                    should_refresh = True
                if kind in ("error", "stopped"):
                    self.start_button.configure(state="normal")
                    self.stop_button.configure(state="disabled")
        except queue.Empty:
            pass

        if should_refresh:
            self._refresh_dashboard_data()
        if (
            self.finish_session_when_stopped
            and (self.worker is None or not self.worker.is_alive())
        ):
            self.finish_session_when_stopped = False
            self._export_documentation_session()
        if self.closing and (self.worker is None or not self.worker.is_alive()):
            if self.documentation_session_id is not None:
                self.closing = False
                return
            self.root.destroy()
            return
        self.root.after(200, self._process_messages)

    def _refresh_status(self) -> None:
        running = self.worker is not None and self.worker.is_alive()
        if running:
            if self.stop_event is not None and self.stop_event.is_set():
                self.status_var.set("Pausando...")
            elif self.received_monitor_status and self.current_idle:
                self.status_var.set("Pausa por inatividade")
            elif self.received_monitor_status:
                self.status_var.set("Monitorando")
            else:
                self.status_var.set("Iniciando...")
        elif self.status_var.get() != "Erro":
            self.status_var.set("Parado")

        self._refresh_dashboard_data()
        self.root.after(REFRESH_INTERVAL_MS, self._refresh_status)

    def _refresh_current_activity(self) -> None:
        if self.current_idle:
            self.status_var.set("Pausa por inatividade")
            threshold = (
                self.saved_config.tempo_inatividade_segundos
                if self.saved_config is not None
                else 60
            )
            self.current_window_var.set(
                f"Inatividade acima de {threshold} s; a contagem de tempo está pausada."
            )
            self.documentation_context_var.set(
                "Em pausa por inatividade; etapas anotadas não terão contexto de janela."
            )
        elif self.current_window is not None:
            self.status_var.set("Monitorando")
            self.current_window_var.set(
                f"{self.current_window.process_name}  ·  {self.current_window.title}"
            )
            self.documentation_context_var.set(
                "Contexto da próxima etapa: "
                f"{self.current_window.process_name} — {self.current_window.title}"
            )
        else:
            self.status_var.set("Monitorando")
            self.current_window_var.set(
                "Sem janela elegível para registro (pode estar filtrada pela lista de bloqueio)."
            )
            self.documentation_context_var.set(
                "Nenhuma janela elegível; etapas podem ser anotadas sem contexto."
            )
        self.current_duration_var.set(
            gerar_resumo.format_duration(self.current_seconds)
        )

    def _refresh_dashboard_data(self) -> None:
        try:
            rows = read_today_rows(DATABASE_PATH, date.today())
        except sqlite3.Error as exc:
            self.dashboard_note_var.set(f"Banco de atividades indisponível: {exc}")
            return

        app_totals: Dict[str, float] = defaultdict(float)
        title_totals: Dict[str, float] = defaultdict(float)
        total_seconds = 0.0
        for row in rows:
            duration = float(row["duracao_segundos"])
            app_totals[row["processo"]] += duration
            title_totals[row["titulo_janela"]] += duration
            total_seconds += duration

        running = self.worker is not None and self.worker.is_alive()
        live_window = self.current_window if running else None
        live_seconds = self.current_seconds if live_window is not None else 0.0
        if live_window is not None and live_seconds > 0:
            app_totals[live_window.process_name] += live_seconds
            title_totals[live_window.title] += live_seconds
            total_seconds += live_seconds

        self.total_time_var.set(gerar_resumo.format_duration(total_seconds))
        self.segment_count_var.set(
            str(len(rows) + int(live_window is not None and live_seconds > 0))
        )
        self.app_count_var.set(str(len(app_totals)))
        self._set_tree_rows(
            self.apps_tree,
            [
                (name, gerar_resumo.format_duration(seconds))
                for name, seconds in sorted(
                    app_totals.items(),
                    key=lambda item: (-item[1], item[0].casefold()),
                )[:RANKING_LIMIT]
            ],
        )
        self._set_tree_rows(
            self.titles_tree,
            [
                (title, gerar_resumo.format_duration(seconds))
                for title, seconds in sorted(
                    title_totals.items(),
                    key=lambda item: (-item[1], item[0].casefold()),
                )[:RANKING_LIMIT]
            ],
        )
        self._refresh_alternations(rows)
        self._refresh_recent(rows, live_window, live_seconds)

        if not rows and live_window is None:
            self.dashboard_note_var.set(
                "Ainda sem atividade registrada hoje. Inicie o monitoramento para começar."
            )
        elif live_window is not None:
            self.dashboard_note_var.set(
                "O tempo ao vivo inclui a janela atual; o período será consolidado no banco "
                "quando você trocar de janela ou pausar o monitor."
            )
        else:
            self.dashboard_note_var.set(
                "Os rankings mostram períodos finalizados. Títulos de janela podem conter "
                "dados sensíveis; use as palavras de bloqueio nas configurações."
            )

    def _refresh_alternations(self, rows: Sequence[sqlite3.Row]) -> None:
        transitions = gerar_resumo.count_transitions(rows)
        self._set_tree_rows(
            self.alternations_tree,
            [
                (
                    f"{first} ↔ {second}",
                    f"{count} trocas",
                )
                for first, second, count in transitions[:RANKING_LIMIT]
            ],
        )

    def _refresh_recent(
        self,
        rows: Sequence[sqlite3.Row],
        live_window: Optional[monitor.ActiveWindow],
        live_seconds: float,
    ) -> None:
        recent = []
        if live_window is not None:
            recent.append(
                (
                    "Agora",
                    live_window.process_name,
                    live_window.title,
                    gerar_resumo.format_duration(live_seconds),
                )
            )
        for row in reversed(rows[-RECENT_LIMIT:]):
            try:
                start_time = datetime.fromisoformat(row["inicio"]).strftime("%H:%M")
            except ValueError:
                start_time = row["inicio"]
            recent.append(
                (
                    start_time,
                    row["processo"],
                    row["titulo_janela"],
                    gerar_resumo.format_duration(float(row["duracao_segundos"])),
                )
            )
        self._set_tree_rows(self.recent_tree, recent[:RECENT_LIMIT])

    @staticmethod
    def _set_tree_rows(
        tree: ttk.Treeview,
        rows: Sequence[Tuple[str, ...]],
    ) -> None:
        children = tree.get_children()
        if children:
            tree.delete(*children)
        for row in rows:
            tree.insert("", "end", values=row)

    def _update_privacy_status(self) -> None:
        enabled = self.ocr_var.get()
        self.ocr_badge_var.set("OCR: ligado" if enabled else "OCR: desligado")
        self.privacy_var.set(
            "OCR ativado: texto reconhecido é salvo localmente; capturas de tela não são "
            "gravadas."
            if enabled
            else "OCR desativado: somente processo, título da janela e duração são registrados."
        )

    def _generate_report(self) -> None:
        try:
            report = gerar_resumo.build_report(DATABASE_PATH, date.today())
            REPORT_PATH.write_text(report, encoding="utf-8")
            os.startfile(str(REPORT_PATH))
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror(
                "Não foi possível gerar o resumo",
                str(exc),
                parent=self.root,
            )
            return
        if self.worker is not None and self.worker.is_alive() and self.current_window:
            self.dashboard_note_var.set(
                "Resumo aberto. Ele inclui períodos finalizados; pause o monitor e gere "
                "novamente para consolidar a janela atual."
            )
        else:
            self.dashboard_note_var.set("Resumo diário gerado e aberto.")

    def _open_data_folder(self) -> None:
        try:
            os.startfile(str(BASE_DIR))
        except OSError as exc:
            messagebox.showerror(
                "Não foi possível abrir a pasta",
                str(exc),
                parent=self.root,
            )

    def _on_close(self) -> None:
        if self.documentation_session_id is not None:
            should_finish = messagebox.askyesno(
                "Finalizar documentação",
                "Há uma documentação em andamento. Deseja finalizá-la e salvar "
                "o rascunho antes de fechar?",
                parent=self.root,
            )
            if not should_finish:
                return
            self.closing = True
            if self.worker is not None and self.worker.is_alive():
                self.finish_session_when_stopped = True
                self._stop_monitor()
                self.status_var.set("Salvando documentação antes de fechar...")
                return
            self._export_documentation_session()
            if self.documentation_session_id is None:
                self.root.destroy()
            else:
                self.closing = False
            return

        if self.worker is not None and self.worker.is_alive():
            self.closing = True
            self._stop_monitor()
            self.status_var.set("Encerrando monitor antes de fechar...")
            return
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    ActivityApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
