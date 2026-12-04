#!/usr/bin/env python3
"""GUI for the MHGU WeaponMod converter."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from pathlib import PurePosixPath, PureWindowsPath
import subprocess
import sys
import tempfile
import tkinter as tk
import zipfile
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Callable, TypedDict

import numpy as np
import mhgu_voice as voice
import weaponmod_converter as converter
from source_package import MODEL_SUFFIXES, extract_model_package


ROOT = Path(__file__).resolve().parent
CONVERTER = ROOT / "weaponmod_converter.py"
VOICE_TOOL = ROOT / "mhgu_voice.py"
SOURCE_EXPORTER = ROOT / "export_weapon_source.py"
BLENDER_PREVIEW = ROOT / "weaponmod_blender_preview.py"
BLENDER_INSPECTOR = ROOT / "weaponmod_blender_inspect.py"
ARC_TYPES = [("Arsip ARC", "*.arc"), ("Semua file", "*.*")]
TEX_TYPES = [("Tekstur TEX", "*.tex"), ("Semua file", "*.*")]
MRL_TYPES = [("Material MRL", "*.mrl"), ("Semua file", "*.*")]
MOD_TYPES = [("Model MOD", "*.mod"), ("Semua file", "*.*")]
PNG_TYPES = [("Gambar PNG", "*.png"), ("Semua file", "*.*")]
JSON_TYPES = [("Data posisi JSON", "*.json"), ("Semua file", "*.*")]
IMAGE_TYPES = [("Gambar tekstur", "*.png *.tga *.jpg *.jpeg *.bmp"), ("Semua file", "*.*")]
AUDIO_TYPES = [("Audio WAV/MP3/OGG", "*.wav *.mp3 *.ogg"), ("Semua file", "*.*")]
SOURCE_MODEL_TYPES = [
    (
        "Model Blender/3D atau paket ZIP",
        "*.blend *.fbx *.pmx *.glb *.gltf *.obj *.dae *.stl *.ply *.zip",
    ),
    ("Semua file", "*.*"),
]
BLENDER_TYPES = [("Blender", "blender.exe"), ("Program", "*.exe"), ("Semua file", "*.*")]
WEAPON_VARIANTS = tuple(f"w{index:02d}" for index in range(15))
SETUP_PATH = ROOT / "setup.json"


class WeaponCategory(TypedDict):
    weapon_type: str
    names_by_id: dict[str, list[str]]


class WorkflowSoundSlot(TypedDict):
    entry_name: str
    slot: str
    payload: bytes
    duration: float


class WorkflowSoundOverride(TypedDict):
    entry_name: str
    slot: str
    audio_file: str
    source_file: str


@dataclass(frozen=True)
class AppSetup:
    arc_directory: Path
    blender_executable: Path


def read_replacement_audio(source: Path) -> np.ndarray:
    if source.suffix.lower() not in {".wav", ".mp3", ".ogg"}:
        raise ValueError("Format audio pengganti harus WAV, MP3, atau OGG.")
    if not source.is_file():
        raise FileNotFoundError(f"File audio pengganti tidak ditemukan: {source}")
    try:
        audio = voice.read_audio(str(source))
    except FileNotFoundError as error:
        if source.is_file():
            raise ValueError(
                "Format audio ini memerlukan ffmpeg yang dapat dijalankan dari PATH."
            ) from error
        raise
    except subprocess.CalledProcessError as error:
        raise ValueError(f"ffmpeg gagal membaca file audio: {source}") from error
    if not len(audio):
        raise ValueError(f"File audio tidak memiliki sample: {source}")
    return audio


def convert_audio_to_wav(samples: np.ndarray, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    normalized = voice.loudness(samples.copy())
    pcm = np.clip(np.rint(normalized), -32768, 32767).astype(np.int16)
    voice.save_wav(str(destination), pcm)
    return destination.resolve()


def load_weapon_catalog(root: Path) -> dict[str, WeaponCategory]:
    catalog_dir = root / "data" / "table" / "weapon"
    if not catalog_dir.is_dir():
        raise FileNotFoundError(f"Data tipe senjata tidak ditemukan: {catalog_dir}")

    catalog: dict[str, WeaponCategory] = {}
    for data_path in sorted(catalog_dir.glob("w*.json")):
        variant = data_path.stem
        if variant not in WEAPON_VARIANTS:
            continue
        records = json.loads(data_path.read_text(encoding="utf-8"))
        if not isinstance(records, list):
            raise ValueError(f"Data senjata harus berupa daftar: {data_path}")
        if not records:
            continue
        if any(not isinstance(record, dict) for record in records):
            raise ValueError(f"Record senjata tidak valid: {data_path}")

        weapon_type = records[0].get("weapon_type")
        if not isinstance(weapon_type, str) or not weapon_type.strip():
            raise ValueError(f"Tipe senjata tidak valid: {data_path}")
        names_by_id: dict[str, list[str]] = {}
        for record in records:
            arc_id = record.get("id")
            english_name = record.get("english_name")
            if not isinstance(arc_id, str) or not arc_id.isdigit():
                raise ValueError(f"ID ARC tidak valid: {data_path}")
            if english_name is not None and not isinstance(english_name, str):
                raise ValueError(f"Nama senjata tidak valid: {data_path}")
            names = names_by_id.setdefault(arc_id, [])
            if english_name and english_name not in names:
                names.append(english_name)
        catalog[variant] = {
            "weapon_type": weapon_type.strip(),
            "names_by_id": names_by_id,
        }
    if not catalog:
        raise ValueError(f"Tidak ada data kategori senjata di {catalog_dir}")
    return catalog


def list_weapon_arc_options(
    arc_directory: Path,
    variant: str,
    catalog: dict[str, WeaponCategory],
) -> list[tuple[str, Path]]:
    category = catalog.get(variant)
    if category is None:
        return []
    names_by_id = category["names_by_id"]
    arc_dir = arc_directory / variant
    if not arc_dir.is_dir():
        return []

    options = []
    archives = sorted(
        (path for path in arc_dir.glob("*.arc") if path.stem.isdigit()),
        key=lambda path: int(path.stem),
    )
    for archive in archives:
        names = names_by_id.get(archive.stem, [])
        display_name = " / ".join(names) if names else "Nama belum terpetakan"
        options.append((f"{archive.stem} - {display_name}", archive))
    return options


def list_work_projects(work_directory: Path) -> list[Path]:
    if not work_directory.is_dir():
        return []
    return sorted(
        (
            path for path in work_directory.iterdir()
            if path.is_dir() and (path / "_weaponmod_manifest.json").is_file()
        ),
        key=lambda path: path.name.casefold(),
    )


def validate_arc_directory(
    arc_directory: Path,
    catalog: dict[str, WeaponCategory],
) -> Path:
    arc_directory = Path(arc_directory).expanduser().resolve()
    if not arc_directory.is_dir():
        raise FileNotFoundError(f"Folder ARC tidak ditemukan: {arc_directory}")
    missing = [
        variant for variant in catalog
        if not (arc_directory / variant).is_dir()
    ]
    if missing:
        raise ValueError(
            "Folder ARC harus langsung berisi subfolder kategori: "
            + ", ".join(missing)
        )
    empty = [
        variant for variant in catalog
        if not any(
            path.is_file() and path.stem.isdigit()
            for path in (arc_directory / variant).glob("*.arc")
        )
    ]
    if empty:
        raise ValueError(
            "Tidak ada ARC senjata bernomor di subfolder: " + ", ".join(empty)
        )
    return arc_directory


def validate_blender_executable(blender_executable: Path) -> Path:
    blender_executable = Path(blender_executable).expanduser().resolve()
    if not blender_executable.is_file():
        raise FileNotFoundError(
            f"Executable Blender tidak ditemukan: {blender_executable}"
        )
    return blender_executable


def load_app_setup(
    setup_path: Path,
    catalog: dict[str, WeaponCategory],
) -> AppSetup | None:
    if not setup_path.exists():
        return None
    try:
        payload = json.loads(setup_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"File setup tidak berisi JSON valid: {setup_path}") from error
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("arc_directory"), str)
        or not isinstance(payload.get("blender_executable"), str)
    ):
        raise ValueError(f"Format setup tidak didukung: {setup_path}")
    return AppSetup(
        arc_directory=validate_arc_directory(
            Path(payload["arc_directory"]),
            catalog,
        ),
        blender_executable=validate_blender_executable(
            Path(payload["blender_executable"])
        ),
    )


def save_app_setup(
    setup_path: Path,
    arc_directory: Path,
    blender_executable: Path,
    catalog: dict[str, WeaponCategory],
) -> AppSetup:
    setup = AppSetup(
        arc_directory=validate_arc_directory(arc_directory, catalog),
        blender_executable=validate_blender_executable(blender_executable),
    )
    setup_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=setup_path.parent,
            prefix=".setup-",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            json.dump(
                {
                    "schema_version": 1,
                    "arc_directory": str(setup.arc_directory),
                    "blender_executable": str(setup.blender_executable),
                },
                temporary,
                ensure_ascii=False,
                indent=2,
            )
            temporary.write("\n")
        os.replace(temporary_path, setup_path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
    return setup


def validate_project_name(name: str) -> str:
    name = name.strip()
    invalid_characters = '<>:"/\\|?*'
    reserved_names = {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }
    if (
        not name
        or name in (".", "..")
        or len(name) > 100
        or any(character in invalid_characters or ord(character) < 32 for character in name)
        or name.endswith((" ", "."))
        or name.split(".", 1)[0].upper() in reserved_names
        or PureWindowsPath(name).name != name
    ):
        raise ValueError(
            "Nama proyek harus berupa satu nama folder yang valid (maksimal 100 karakter)."
        )
    return name


def create_project_zip(
    arc_path: Path,
    finish_dir: Path,
    project_name: str,
    variant: str,
    sound_arc: Path | None = None,
) -> Path:
    project_name = validate_project_name(project_name)
    if variant not in WEAPON_VARIANTS:
        raise ValueError(f"Kode kategori senjata tidak valid: {variant}")
    if not arc_path.is_file():
        raise FileNotFoundError(f"ARC hasil ekspor tidak ditemukan: {arc_path}")
    if sound_arc is not None:
        if not sound_arc.is_file():
            raise FileNotFoundError(f"Sound ARC hasil ekspor tidak ditemukan: {sound_arc}")
        if sound_arc.stem != arc_path.stem:
            raise ValueError("ID sound ARC harus sama dengan ID weapon ARC.")

    finish_dir.mkdir(parents=True, exist_ok=True)
    destination = finish_dir / f"{project_name}.zip"
    archive_path = PurePosixPath(
        project_name,
        "romfs",
        "nativeNX",
        "arc",
        "weapon",
        variant,
        arc_path.name,
    )
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=finish_dir,
            prefix=f".{project_name}-",
            suffix=".zip.tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
        with zipfile.ZipFile(
            temporary_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as package:
            package.write(arc_path, archive_path.as_posix())
            if sound_arc is not None:
                sound_archive_path = PurePosixPath(
                    project_name,
                    "romfs",
                    "nativeNX",
                    "arc",
                    "weapon",
                    variant,
                    "snd",
                    sound_arc.name,
                )
                package.write(sound_arc, sound_archive_path.as_posix())
        os.replace(temporary_path, destination)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
    return destination


class SetupDialog(tk.Toplevel):
    def __init__(
        self,
        root: tk.Tk,
        catalog: dict[str, WeaponCategory],
        initial_arc_directory: str = "",
        initial_blender_executable: str = "",
        error_message: str | None = None,
    ) -> None:
        super().__init__(root)
        self.title("WeaponMod - Setup awal")
        self.geometry("760x300")
        self.resizable(False, False)
        self.transient(root)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.catalog = catalog
        self.result: AppSetup | None = None
        self.arc_directory_var = tk.StringVar(value=initial_arc_directory)
        self.blender_executable_var = tk.StringVar(value=initial_blender_executable)

        content = ttk.Frame(self, padding=18)
        content.pack(fill="both", expand=True)
        ttk.Label(
            content,
            text="Setup awal WeaponMod",
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            content,
            text="Pilih folder ARC yang langsung berisi subfolder w00, w01, dan seterusnya, "
                 "serta executable Blender. Path disimpan di setup.json untuk penggunaan berikutnya.",
            wraplength=700,
        ).pack(anchor="w", pady=(5, 14))
        if error_message:
            ttk.Label(
                content,
                text=f"Setup tersimpan perlu diperbarui: {error_message}",
                wraplength=700,
                foreground="#A32121",
            ).pack(anchor="w", pady=(0, 8))

        arc_row = ttk.Frame(content)
        arc_row.pack(fill="x", pady=4)
        ttk.Label(arc_row, text="Folder ARC", width=22).pack(side="left")
        ttk.Entry(arc_row, textvariable=self.arc_directory_var).pack(
            side="left", fill="x", expand=True, padx=5
        )
        ttk.Button(arc_row, text="Pilih...", command=self._choose_arc_directory).pack(
            side="right"
        )

        blender_row = ttk.Frame(content)
        blender_row.pack(fill="x", pady=4)
        ttk.Label(blender_row, text="Executable Blender", width=22).pack(side="left")
        ttk.Entry(blender_row, textvariable=self.blender_executable_var).pack(
            side="left", fill="x", expand=True, padx=5
        )
        ttk.Button(
            blender_row,
            text="Pilih...",
            command=self._choose_blender_executable,
        ).pack(side="right")

        buttons = ttk.Frame(content)
        buttons.pack(fill="x", pady=(18, 0))
        ttk.Button(buttons, text="Batal", command=self._cancel).pack(side="right")
        ttk.Button(
            buttons,
            text="Simpan setup",
            command=self._save,
            style="Primary.TButton",
        ).pack(side="right", padx=(0, 8))
        self.bind("<Return>", lambda _event: self._save())
        self.deiconify()
        self.grab_set()
        self.focus_set()

    def _choose_arc_directory(self) -> None:
        current = Path(self.arc_directory_var.get()).expanduser()
        initial_dir = current if current.is_dir() else ROOT
        selected = filedialog.askdirectory(
            title="Pilih folder ARC (berisi w00, w01, ...)",
            initialdir=str(initial_dir),
            mustexist=True,
            parent=self,
        )
        if selected:
            self.arc_directory_var.set(selected)

    def _choose_blender_executable(self) -> None:
        current = Path(self.blender_executable_var.get()).expanduser()
        initial_dir = current.parent if current.parent.is_dir() else ROOT
        selected = filedialog.askopenfilename(
            title="Pilih executable Blender",
            initialdir=str(initial_dir),
            filetypes=BLENDER_TYPES,
            parent=self,
        )
        if selected:
            self.blender_executable_var.set(selected)

    def _save(self) -> None:
        try:
            self.result = save_app_setup(
                SETUP_PATH,
                Path(self.arc_directory_var.get()),
                Path(self.blender_executable_var.get()),
                self.catalog,
            )
        except (OSError, ValueError) as error:
            messagebox.showerror("Setup tidak valid", str(error), parent=self)
            return
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


class WeaponModGUI:
    def __init__(
        self,
        root: tk.Tk,
        setup: AppSetup,
        weapon_catalog: dict[str, WeaponCategory],
    ) -> None:
        self.root = root
        self.arc_directory = setup.arc_directory
        self.blender_executable = setup.blender_executable
        self.root.title("WeaponMod - MHGU")
        self.root.geometry("1120x700")
        self.root.minsize(900, 620)
        self._configure_styles()

        self.path_vars: dict[str, tk.StringVar] = {}
        self.text_vars: dict[str, tk.StringVar] = {}
        self.choice_vars: dict[str, tk.StringVar] = {}
        self.force_vars: dict[str, tk.BooleanVar] = {}
        self.action_buttons: list[ttk.Button] = []
        self.process: subprocess.Popen[str] | None = None
        self.process_log_path: Path | None = None
        self.process_success_callback: Callable[[], None] | None = None
        self.workflow_mod_entries: list[dict[str, str]] = []
        self.workflow_selected_entry: dict[str, str] | None = None
        self.workflow_source_arc: Path | None = None
        self.workflow_work_dir: Path | None = None
        self.workflow_variant: str | None = None
        self.workflow_weapon_catalog = weapon_catalog
        self.workflow_weapon_type_labels = {
            f"{variant} - {details['weapon_type']}": variant
            for variant, details in self.workflow_weapon_catalog.items()
        }
        self.workflow_weapon_type_var = tk.StringVar()
        self.workflow_arc_var = tk.StringVar()
        self.workflow_arc_paths: dict[str, Path] = {}
        self.workflow_arc_combobox: ttk.Combobox | None = None
        self.workflow_built_template: Path | None = None
        self.workflow_built_output: Path | None = None
        self.workflow_built_mods: dict[str, dict[str, str]] = {}
        self.workflow_texture_entries: list[dict[str, str]] = []
        self.workflow_texture_overrides: list[dict[str, str]] = []
        self.workflow_sound_archive_path: Path | None = None
        self.workflow_sound_output_path: Path | None = None
        self.workflow_sound_slots: list[WorkflowSoundSlot] = []
        self.workflow_sound_overrides: dict[str, WorkflowSoundOverride] = {}
        self.workflow_selected_sound: str | None = None
        self.workflow_sound_preview_path: Path | None = None
        self.workflow_mrl_entries: list[dict[str, str]] = []
        self.workflow_mrl_overrides: list[dict[str, str]] = []
        self.workflow_texture_list: tk.Listbox | None = None
        self.workflow_texture_override_list: tk.Listbox | None = None
        self.workflow_sound_list: tk.Listbox | None = None
        self.workflow_sound_override_list: tk.Listbox | None = None
        self.workflow_sound_status: tk.StringVar | None = None
        self.workflow_selected_sound_label: tk.StringVar | None = None
        self.workflow_mrl_override_list: tk.Listbox | None = None
        self.workflow_aura_mesh_container: ttk.Frame | None = None
        self.workflow_aura_mesh_vars: dict[str, tk.BooleanVar] = {}
        self.workflow_aura_offset_vars: dict[str, tk.DoubleVar] = {}
        self.workflow_saved_aura_meshes: list[str] = []
        self.workflow_saved_aura_offsets: dict[str, float] = {}
        self.workflow_bone_mapping_vars: dict[int, tk.StringVar] = {}
        self.workflow_bone_mapping_source: list[dict[str, object]] = []
        self.workflow_target_bone_indices: dict[str, int] = {}
        self.workflow_bone_mapping_status: tk.StringVar | None = None
        self.workflow_bone_mapping_container: ttk.Frame | None = None
        self.workflow_selected_texture: dict[str, str] | None = None
        self.workflow_selected_texture_label: tk.StringVar | None = None
        self.workflow_loading_state = False
        self.workflow_mod_var = tk.StringVar()
        self.workflow_mod_combobox: ttk.Combobox | None = None
        self.workflow_mod_options: dict[str, dict[str, str]] = {}
        self.workflow_built_mod_list: tk.Listbox | None = None
        self.workflow_selected_label: tk.StringVar | None = None
        self.scrollable_step_canvases: dict[tk.Widget, tk.Canvas] = {}
        self.project_listbox: tk.Listbox | None = None
        self.project_count_label: tk.StringVar | None = None
        self.home_navigation_buttons: list[ttk.Button] = []
        self.workflow_project_subtitle = tk.StringVar(value="Project belum dibuka")
        self.busy = False

        main = ttk.Frame(root, padding=(18, 14), style="App.TFrame")
        main.pack(fill="both", expand=True)
        self.status = tk.StringVar(value="Siap.")
        self.footer = ttk.Frame(main, style="App.TFrame")
        ttk.Label(
            self.footer,
            textvariable=self.status,
            style="Status.TLabel",
        ).pack(side="left", fill="x", expand=True)
        ttk.Button(
            self.footer,
            text="Bersihkan log",
            command=self._clear_log,
        ).pack(side="right")
        self.home_frame = ttk.Frame(main, style="App.TFrame")
        self.workflow_frame = ttk.Frame(main, style="App.TFrame")
        self._build_project_home(self.home_frame)
        self._build_workflow_tab(self.workflow_frame)
        self.home_frame.pack(fill="both", expand=True, pady=(0, 8))
        self.footer.pack(fill="x", pady=(0, 5))

        self.root.bind_all("<MouseWheel>", self._scroll_workflow_step, add="+")
        for key in ("workflow_blender", "source_blender"):
            if key in self.path_vars:
                self.path_vars[key].set(str(self.blender_executable))
        self.root.protocol("WM_DELETE_WINDOW", self._close)

    def _configure_styles(self) -> None:
        palette = {
            "page": "#F2F5FA",
            "surface": "#FFFFFF",
            "text": "#1D2B3F",
            "muted": "#607086",
            "border": "#D6DFEB",
            "accent": "#2864AD",
            "accent_hover": "#1F548F",
            "accent_light": "#E7F0FC",
        }
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")
        self.root.configure(background=palette["page"])
        self.root.option_add("*Font", ("Segoe UI", 10))
        style.configure(".", font=("Segoe UI", 10), foreground=palette["text"])
        style.configure("TFrame", background=palette["surface"])
        style.configure("App.TFrame", background=palette["page"])
        style.configure(
            "TLabel",
            background=palette["surface"],
            foreground=palette["text"],
        )
        style.configure(
            "Title.TLabel",
            background=palette["page"],
            foreground="#173B67",
            font=("Segoe UI", 22, "bold"),
        )
        style.configure(
            "Subtitle.TLabel",
            background=palette["page"],
            foreground=palette["muted"],
            font=("Segoe UI", 10),
        )
        style.configure(
            "Status.TLabel",
            background=palette["page"],
            foreground=palette["muted"],
            font=("Segoe UI", 9),
        )
        style.configure(
            "Card.TLabelframe",
            background=palette["surface"],
            bordercolor=palette["border"],
            relief="solid",
            borderwidth=1,
            padding=10,
        )
        style.configure(
            "Card.TLabelframe.Label",
            background=palette["surface"],
            foreground="#23466F",
            font=("Segoe UI", 10, "bold"),
        )
        style.configure(
            "TNotebook",
            background=palette["page"],
            borderwidth=0,
            tabmargins=(0, 0, 0, 0),
        )
        style.configure(
            "TNotebook.Tab",
            background="#E7ECF4",
            foreground="#40516A",
            padding=(14, 9),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", palette["surface"]), ("active", palette["accent_light"])],
            foreground=[("selected", palette["accent"]), ("active", palette["text"])],
        )
        style.configure(
            "TButton",
            background=palette["surface"],
            foreground="#24466F",
            bordercolor=palette["border"],
            padding=(11, 7),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TButton",
            background=[
                ("disabled", "#EEF1F5"),
                ("pressed", palette["accent_light"]),
                ("active", palette["accent_light"]),
            ],
            foreground=[("disabled", "#98A3B2"), ("active", palette["accent"])],
        )
        style.configure(
            "Primary.TButton",
            background=palette["accent"],
            foreground="#FFFFFF",
            bordercolor=palette["accent"],
            padding=(13, 8),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Primary.TButton",
            background=[
                ("disabled", "#A8BCD5"),
                ("pressed", palette["accent_hover"]),
                ("active", palette["accent_hover"]),
            ],
            foreground=[("disabled", "#F5F7FA"), ("!disabled", "#FFFFFF")],
        )
        style.configure(
            "TEntry",
            fieldbackground=palette["surface"],
            bordercolor=palette["border"],
            padding=6,
        )
        style.configure(
            "TCombobox",
            fieldbackground=palette["surface"],
            background=palette["surface"],
            bordercolor=palette["border"],
            padding=5,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", palette["surface"])],
            foreground=[("readonly", palette["text"])],
        )
        style.configure(
            "TCheckbutton",
            background=palette["surface"],
            foreground=palette["text"],
        )
        style.map(
            "TCheckbutton",
            background=[("active", palette["surface"])],
        )
        style.configure(
            "Vertical.TScrollbar",
            background="#DCE4EF",
            troughcolor=palette["page"],
            bordercolor=palette["page"],
            arrowsize=13,
        )
        self.palette = palette

    def _section(self, parent: ttk.Frame, title: str) -> ttk.LabelFrame:
        section = ttk.LabelFrame(
            parent,
            text=title,
            padding=10,
            style="Card.TLabelframe",
        )
        section.pack(fill="x", pady=5)
        return section

    def _workflow_group(self, parent: ttk.Frame, title: str) -> ttk.Frame:
        group = ttk.Frame(parent, padding=(0, 7), style="TFrame")
        group.pack(fill="x")
        ttk.Label(
            group,
            text=title,
            font=("Segoe UI", 13, "bold"),
            foreground="#173B67",
        ).pack(anchor="w", pady=(0, 2))
        return group

    def _help_section(self, parent: ttk.Frame, text: str) -> None:
        section = self._section(parent, "Cara pakai & catatan penting")
        ttk.Label(section, text=text, justify="left", wraplength=700).pack(fill="x")

    def _style_listbox(self, widget: tk.Listbox) -> None:
        widget.configure(
            background="#FFFFFF",
            foreground="#233044",
            selectbackground=self.palette["accent"],
            selectforeground="#FFFFFF",
            highlightbackground=self.palette["border"],
            highlightcolor=self.palette["accent"],
            highlightthickness=1,
            relief="flat",
            borderwidth=0,
            activestyle="none",
            font=("Segoe UI", 10),
        )

    def _path_row(
        self,
        parent: ttk.Frame | ttk.LabelFrame,
        label: str,
        key: str,
        mode: str,
        filetypes: list[tuple[str, str]] | None = None,
        default_extension: str = "",
    ) -> None:
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=label, width=19).pack(side="left")
        value = tk.StringVar()
        self.path_vars[key] = value
        ttk.Entry(row, textvariable=value).pack(side="left", fill="x", expand=True, padx=4)
        ttk.Button(
            row,
            text="Pilih...",
            command=lambda: self._pick_path(key, mode, filetypes, default_extension),
        ).pack(side="right")

    def _text_row(
        self,
        parent: ttk.Frame | ttk.LabelFrame,
        label: str,
        key: str,
        default: str = "",
    ) -> None:
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=label, width=19).pack(side="left")
        value = tk.StringVar(value=default)
        self.text_vars[key] = value
        ttk.Entry(row, textvariable=value).pack(side="left", fill="x", expand=True, padx=4)

    def _choice_row(
        self,
        parent: ttk.Frame | ttk.LabelFrame,
        label: str,
        key: str,
        options: list[str],
        default: str,
    ) -> None:
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=label, width=19).pack(side="left")
        value = tk.StringVar(value=default)
        self.choice_vars[key] = value
        ttk.Combobox(
            row,
            textvariable=value,
            values=options,
            state="readonly",
        ).pack(side="left", fill="x", expand=True, padx=4)

    def _force_row(self, parent: ttk.Frame | ttk.LabelFrame, key: str) -> None:
        value = tk.BooleanVar(value=False)
        self.force_vars[key] = value
        ttk.Checkbutton(parent, text="Timpa output yang sudah ada", variable=value).pack(
            anchor="w", pady=(3, 0)
        )

    def _action(
        self,
        parent: ttk.Frame | ttk.LabelFrame,
        text: str,
        command,
        primary: bool = False,
    ) -> None:
        button = ttk.Button(
            parent,
            text=text,
            command=lambda: self._invoke(command),
            style="Primary.TButton" if primary else "TButton",
        )
        button.pack(anchor="e", pady=(6, 0))
        self.action_buttons.append(button)

    def _scrollable_step(
        self,
        notebook: ttk.Notebook,
        title: str,
    ) -> ttk.Frame:
        tab = ttk.Frame(notebook, style="TFrame")
        notebook.add(tab, text=title)
        canvas = tk.Canvas(
            tab,
            background=self.palette["page"],
            borderwidth=0,
            highlightthickness=0,
        )
        scrollbar = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = ttk.Frame(canvas, padding=8, style="TFrame")
        window = canvas.create_window((0, 0), window=content, anchor="nw")
        self.scrollable_step_canvases[content] = canvas
        content.bind(
            "<Configure>",
            lambda _event, target=canvas: target.configure(
                scrollregion=target.bbox("all")
            ),
        )
        canvas.bind(
            "<Configure>",
            lambda event, target=canvas, item=window: target.itemconfigure(
                item,
                width=event.width,
            ),
        )
        return content

    def _scroll_workflow_step(self, event: tk.Event) -> str | None:
        widget = event.widget
        while widget is not None:
            canvas = self.scrollable_step_canvases.get(widget)
            if canvas is not None:
                units = -int(event.delta / 120)
                if units == 0:
                    units = -1 if event.delta > 0 else 1
                canvas.yview_scroll(units, "units")
                return "break"
            widget = getattr(widget, "master", None)
        return None

    def _build_project_home(self, parent: ttk.Frame) -> None:
        self.text_vars["workflow_project_name"] = tk.StringVar()
        self.path_vars["workflow_arc"] = tk.StringVar()
        self.path_vars["workflow_workdir"] = tk.StringVar()
        self.path_vars["workflow_output_arc"] = tk.StringVar()
        self.choice_vars["workflow_variant"] = tk.StringVar()
        self.project_paths: list[Path] = []

        header = ttk.Frame(parent, style="App.TFrame")
        header.pack(fill="x", pady=(8, 14))
        ttk.Label(header, text="Weapon Mod", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Buat project baru atau pilih project dari folder work.",
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(2, 0))

        actions = ttk.Frame(parent, style="App.TFrame")
        actions.pack(fill="x", pady=(0, 12))
        create_button = ttk.Button(
            actions,
            text="Buat project baru",
            command=self._open_create_project_dialog,
            style="Primary.TButton",
        )
        create_button.pack(side="left")
        self.home_navigation_buttons.append(create_button)
        self.project_load_button = ttk.Button(
            actions,
            text="Load project",
            command=lambda: self._invoke(self._open_selected_project),
            state="disabled",
        )
        self.project_load_button.pack(side="left", padx=(8, 0))
        self.home_navigation_buttons.append(self.project_load_button)
        scan_button = ttk.Button(
            actions,
            text="Scan ulang",
            command=self._refresh_project_list,
        )
        scan_button.pack(side="right")
        self.home_navigation_buttons.append(scan_button)

        project_section = self._section(parent, "Project")
        self.project_count_label = tk.StringVar()
        ttk.Label(project_section, textvariable=self.project_count_label).pack(
            anchor="w", pady=(0, 6)
        )
        list_frame = ttk.Frame(project_section)
        list_frame.pack(fill="both", expand=True)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical")
        self.project_listbox = tk.Listbox(
            list_frame,
            height=18,
            exportselection=False,
            yscrollcommand=scrollbar.set,
        )
        self._style_listbox(self.project_listbox)
        self.project_listbox.pack(side="left", fill="both", expand=True)
        scrollbar.configure(command=self.project_listbox.yview)
        scrollbar.pack(side="right", fill="y")
        self.project_listbox.bind(
            "<<ListboxSelect>>",
            self._project_selection_changed,
        )
        self._refresh_project_list()

    def _refresh_project_list(self) -> None:
        self.project_paths = list_work_projects(ROOT / "work")
        if self.project_listbox is not None:
            self.project_listbox.delete(0, "end")
            for project in self.project_paths:
                self.project_listbox.insert("end", project.name)
        if self.project_count_label is not None:
            count = len(self.project_paths)
            self.project_count_label.set(
                f"{count} project ditemukan di work/"
                if count else "Belum ada project di folder work."
            )
        if hasattr(self, "project_load_button"):
            self.project_load_button.configure(state="disabled")

    def _project_selection_changed(self, _event=None) -> None:
        if self.project_listbox is None:
            return
        self.project_load_button.configure(
            state=(
                "normal"
                if self.project_listbox.curselection() and not self.busy
                else "disabled"
            )
        )

    def _open_create_project_dialog(self) -> None:
        self._open_project_setup_dialog()

    def _open_project_setup_dialog(
        self,
        project_name: str = "",
        existing_project: Path | None = None,
    ) -> None:
        dialog = tk.Toplevel(self.root)
        dialog.title("Load project" if existing_project else "Buat project baru")
        dialog.geometry("720x300")
        dialog.resizable(False, False)
        dialog.transient(self.root)

        content = ttk.Frame(dialog, padding=18)
        content.pack(fill="both", expand=True)
        heading = "Pilih data project" if existing_project else "Buat project baru"
        ttk.Label(content, text=heading, font=("Segoe UI", 13, "bold")).pack(
            anchor="w", pady=(0, 10)
        )

        type_var = tk.StringVar(value=next(iter(self.workflow_weapon_type_labels)))
        arc_var = tk.StringVar()
        name_var = tk.StringVar(value=project_name)
        type_row = ttk.Frame(content)
        type_row.pack(fill="x", pady=4)
        ttk.Label(type_row, text="Tipe senjata", width=22).pack(side="left")
        type_combo = ttk.Combobox(
            type_row,
            textvariable=type_var,
            values=list(self.workflow_weapon_type_labels),
            state="readonly",
        )
        type_combo.pack(side="left", fill="x", expand=True)

        arc_row = ttk.Frame(content)
        arc_row.pack(fill="x", pady=4)
        ttk.Label(arc_row, text="Weapon ARC", width=22).pack(side="left")
        self.workflow_arc_combobox = ttk.Combobox(
            arc_row,
            textvariable=arc_var,
            state="readonly",
        )
        self.workflow_arc_combobox.pack(side="left", fill="x", expand=True)
        name_row = ttk.Frame(content)
        name_row.pack(fill="x", pady=4)
        ttk.Label(name_row, text="Nama project", width=22).pack(side="left")
        name_entry = ttk.Entry(name_row, textvariable=name_var)
        name_entry.pack(side="left", fill="x", expand=True)
        name_entry.configure(state="disabled" if existing_project else "normal")
        ttk.Label(
            content,
            text=(
                f"Folder project: {existing_project}"
                if existing_project else "Project akan dibuat di work/<nama project>."
            ),
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(4, 8))

        def update_weapon_type(_event=None) -> None:
            self.workflow_weapon_type_var.set(type_var.get())
            self._workflow_weapon_type_changed()
            arc_var.set(self.workflow_arc_var.get())

        type_combo.bind("<<ComboboxSelected>>", update_weapon_type)
        update_weapon_type()

        def submit() -> None:
            try:
                variant = self.workflow_weapon_type_labels.get(type_var.get())
                source = self.workflow_arc_paths.get(arc_var.get())
                if variant is None or source is None or not source.is_file():
                    raise ValueError("Pilih tipe senjata dan weapon ARC yang valid.")
                name = validate_project_name(name_var.get())
                self.choice_vars["workflow_variant"].set(variant)
                self.workflow_weapon_type_var.set(type_var.get())
                self.workflow_arc_var.set(arc_var.get())
                self.text_vars["workflow_project_name"].set(name)
                self.path_vars["workflow_arc"].set(str(source))
                work_dir = (
                    existing_project.resolve()
                    if existing_project is not None
                    else (ROOT / "work" / name).resolve()
                )
                self.path_vars["workflow_workdir"].set(str(work_dir))
                self.workflow_source_arc = source.resolve()
                self.workflow_work_dir = work_dir
                self.workflow_variant = variant
                if existing_project is None:
                    self._workflow_unpack_arc()
                else:
                    self._workflow_scan_existing()
                    self._workflow_save_state()
                    self._show_workflow()
            except (OSError, ValueError, KeyError, TypeError) as error:
                messagebox.showerror(
                    "Project tidak dapat dibuka",
                    str(error),
                    parent=dialog,
                )
                return
            dialog.destroy()

        buttons = ttk.Frame(content)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Batal", command=dialog.destroy).pack(side="right")
        ttk.Button(
            buttons,
            text="Load" if existing_project else "Buat project",
            command=submit,
            style="Primary.TButton",
        ).pack(side="right", padx=(0, 8))
        dialog.bind("<Return>", lambda _event: submit())
        dialog.deiconify()
        dialog.grab_set()
        name_entry.focus_set()

    def _open_selected_project(self) -> None:
        if self.project_listbox is None:
            raise ValueError("Daftar project belum siap.")
        selection = self.project_listbox.curselection()
        if not selection:
            raise ValueError("Pilih project yang akan dibuka.")
        project = self.project_paths[int(selection[0])]
        state_path = project / "_weaponmod_workflow.json"
        if not state_path.is_file():
            self._open_project_setup_dialog(project.name, project)
            return
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            raise ValueError("File status project memiliki format yang tidak didukung.")
        variant = state.get("variant")
        source_text = state.get("source_arc")
        if (
            not isinstance(variant, str)
            or variant not in self.workflow_weapon_catalog
            or not isinstance(source_text, str)
        ):
            raise ValueError("Status project tidak menyimpan tipe senjata dan ARC.")
        saved_source = Path(source_text)
        if saved_source.suffix.lower() != ".arc" or not saved_source.stem.isdigit():
            raise ValueError("ARC sumber di status project tidak valid.")
        source = self.arc_directory / variant / saved_source.name
        if not source.is_file():
            raise FileNotFoundError(
                f"ARC {saved_source.name} tidak ditemukan di setup lokal: "
                f"{self.arc_directory / variant}"
            )
        self._workflow_select_project(project, variant, source)
        self._workflow_scan_existing()
        self._show_workflow()

    def _workflow_select_project(
        self,
        project: Path,
        variant: str,
        source: Path,
    ) -> None:
        if variant not in self.workflow_weapon_catalog or not source.is_file():
            raise ValueError("Folder project atau ARC sumber tidak valid.")
        options = list_weapon_arc_options(
            self.arc_directory,
            variant,
            self.workflow_weapon_catalog,
        )
        matching_label = next(
            (label for label, path in options if path.resolve() == source.resolve()),
            None,
        )
        if matching_label is None:
            raise ValueError(
                f"ARC {source.name} tidak ditemukan pada kategori {variant} di setup lokal."
            )
        self.workflow_arc_paths = dict(options)
        self.workflow_arc_var.set(matching_label)
        self.workflow_weapon_type_var.set(
            f"{variant} - {self.workflow_weapon_catalog[variant]['weapon_type']}"
        )
        self.choice_vars["workflow_variant"].set(variant)
        self.path_vars["workflow_arc"].set(str(source.resolve()))
        self.path_vars["workflow_workdir"].set(str(project.resolve()))
        self.path_vars["workflow_output_arc"].set("")
        self.text_vars["workflow_project_name"].set(project.name)
        self.workflow_source_arc = source.resolve()
        self.workflow_work_dir = project.resolve()
        self.workflow_variant = variant

    def _show_workflow(self) -> None:
        if self.workflow_work_dir is None:
            raise ValueError("Project belum dipilih.")
        self.workflow_project_subtitle.set(self.workflow_work_dir.name)
        self.home_frame.pack_forget()
        self.workflow_frame.pack(
            fill="both",
            expand=True,
            pady=(0, 8),
            before=self.footer,
        )

    def _show_home(self) -> None:
        if self.busy:
            messagebox.showwarning(
                "Operasi sedang berjalan",
                "Tunggu sampai proses selesai sebelum keluar dari project.",
                parent=self.root,
            )
            return
        self._workflow_stop_sound_preview()
        self.workflow_frame.pack_forget()
        self._refresh_project_list()
        self.home_frame.pack(fill="both", expand=True, pady=(0, 8), before=self.footer)

    def _build_workflow_tab(self, parent: ttk.Frame) -> None:
        self.path_vars["workflow_bone_map"] = tk.StringVar()
        self.path_vars["workflow_map_output"] = tk.StringVar()
        header = ttk.Frame(parent, style="App.TFrame")
        header.pack(fill="x", pady=(0, 8))
        title_block = ttk.Frame(header, style="App.TFrame")
        title_block.pack(side="left", fill="x", expand=True)
        ttk.Label(title_block, text="Weapon Mod", style="Title.TLabel").pack(
            anchor="w"
        )
        ttk.Label(
            title_block,
            textvariable=self.workflow_project_subtitle,
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(2, 0))
        ttk.Button(
            header,
            text="Keluar dari project",
            command=self._show_home,
        ).pack(side="right", anchor="n")

        mod_section = self._section(parent, "File MOD yang diedit")
        self.workflow_mod_combobox = ttk.Combobox(
            mod_section,
            textvariable=self.workflow_mod_var,
            state="disabled",
        )
        self.workflow_mod_combobox.pack(fill="x")
        self.workflow_mod_combobox.bind(
            "<<ComboboxSelected>>",
            self._select_workflow_mod,
        )
        inspect_actions = ttk.Frame(mod_section)
        inspect_actions.pack(fill="x", pady=(8, 0))
        structure_button = ttk.Button(
            inspect_actions,
            text="Lihat struktur mesh & bone",
            command=lambda: self._invoke(self._workflow_inspect_structure),
        )
        structure_button.pack(side="left")
        self.action_buttons.append(structure_button)
        blender_inspect_button = ttk.Button(
            inspect_actions,
            text="Buka model asli di Blender",
            command=lambda: self._invoke(self._workflow_open_original_blender),
            style="Primary.TButton",
        )
        blender_inspect_button.pack(side="left", padx=(8, 0))
        self.action_buttons.append(blender_inspect_button)

        canvas = tk.Canvas(
            parent,
            background=self.palette["page"],
            borderwidth=0,
            highlightthickness=0,
        )
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = ttk.Frame(canvas, padding=8, style="TFrame")
        window = canvas.create_window((0, 0), window=content, anchor="nw")
        self.scrollable_step_canvases[content] = canvas
        content.bind(
            "<Configure>",
            lambda _event, target=canvas: target.configure(
                scrollregion=target.bbox("all")
            ),
        )
        canvas.bind(
            "<Configure>",
            lambda event, target=canvas, item=window: target.itemconfigure(
                item,
                width=event.width,
            ),
        )
        model_step = self._workflow_group(content, "Modeling")
        source = self._section(model_step, "Impor model custom")
        self._path_row(
            source, "Model atau paket ZIP", "workflow_model", "open", SOURCE_MODEL_TYPES
        )
        self._path_row(source, "Blender", "workflow_blender", "open", BLENDER_TYPES)
        self._path_row(
            source, "Simpan source JSON", "workflow_source_json", "save", JSON_TYPES, ".json"
        )
        self._action(
            source,
            "Impor model custom",
            self._workflow_export_source,
            primary=True,
        )
        ttk.Label(
            source,
            text="Charge aura eksperimental: centang satu atau beberapa mesh blade "
                 "dan atur offset masing-masing (0.25-3.0, langkah 0.25). "
                 "Mesh terpilih harus berbagi "
                 "Base Color image yang sama. Periksa hasilnya di game untuk "
                 "memastikan efek Spirit/Valor.",
            wraplength=700,
        ).pack(anchor="w", pady=(8, 3))
        aura_frame = ttk.Frame(source)
        aura_frame.pack(fill="x")
        aura_canvas = tk.Canvas(
            aura_frame,
            height=100,
            borderwidth=0,
            highlightthickness=0,
        )
        aura_scrollbar = ttk.Scrollbar(
            aura_frame,
            orient="vertical",
            command=aura_canvas.yview,
        )
        aura_canvas.configure(yscrollcommand=aura_scrollbar.set)
        aura_canvas.pack(side="left", fill="both", expand=True)
        aura_scrollbar.pack(side="right", fill="y")
        self.workflow_aura_mesh_container = ttk.Frame(aura_canvas)
        aura_canvas.create_window(
            (0, 0),
            window=self.workflow_aura_mesh_container,
            anchor="nw",
            tags="aura_mesh_checklist",
        )
        self.workflow_aura_mesh_container.bind(
            "<Configure>",
            lambda _event: aura_canvas.configure(
                scrollregion=aura_canvas.bbox("all")
            ),
        )
        aura_canvas.bind(
            "<Configure>",
            lambda event: aura_canvas.itemconfigure(
                "aura_mesh_checklist",
                width=event.width,
            ),
        )

        rig = self._section(model_step, "Sesuaikan rig dengan MOD terpilih")
        self.workflow_selected_label = tk.StringVar(value="Belum memilih MOD.")
        ttk.Label(
            rig,
            textvariable=self.workflow_selected_label,
            wraplength=700,
        ).pack(anchor="w", pady=(0, 4))
        self._choice_row(
            rig,
            "Mode tulang",
            "workflow_bone_mode",
            ["auto-root", "manual"],
            "auto-root",
        )
        bone_mapping = self._section(rig, "Bone model sumber → bone asli MOD")
        self.workflow_bone_mapping_status = tk.StringVar(
            value="Impor model custom untuk menampilkan daftar bone."
        )
        ttk.Label(
            bone_mapping,
            textvariable=self.workflow_bone_mapping_status,
            wraplength=700,
        ).pack(anchor="w", pady=(0, 5))
        mapping_frame = ttk.Frame(bone_mapping)
        mapping_frame.pack(fill="x")
        mapping_canvas = tk.Canvas(
            mapping_frame,
            height=190,
            borderwidth=0,
            highlightthickness=0,
        )
        mapping_scrollbar = ttk.Scrollbar(
            mapping_frame,
            orient="vertical",
            command=mapping_canvas.yview,
        )
        mapping_canvas.configure(yscrollcommand=mapping_scrollbar.set)
        mapping_canvas.pack(side="left", fill="both", expand=True)
        mapping_scrollbar.pack(side="right", fill="y")
        self.workflow_bone_mapping_container = ttk.Frame(mapping_canvas)
        mapping_canvas.create_window(
            (0, 0),
            window=self.workflow_bone_mapping_container,
            anchor="nw",
            tags="bone_mapping_rows",
        )
        self.workflow_bone_mapping_container.bind(
            "<Configure>",
            lambda _event: mapping_canvas.configure(
                scrollregion=mapping_canvas.bbox("all")
            ),
        )
        mapping_canvas.bind(
            "<Configure>",
            lambda event: mapping_canvas.itemconfigure(
                "bone_mapping_rows",
                width=event.width,
            ),
        )
        self._action(
            bone_mapping,
            "Simpan pilihan mapping bone",
            self._workflow_save_bone_mapping,
        )
        self._choice_row(
            rig,
            "Mode skala",
            "workflow_scale_mode",
            ["fit-template", "fit-bounds", "factor"],
            "fit-template",
        )
        self._text_row(rig, "Faktor skala", "workflow_scale_factor", "1.0")
        self._path_row(
            rig,
            "Simpan retarget JSON",
            "workflow_retarget_json",
            "save",
            JSON_TYPES,
            ".json",
        )
        self._action(
            rig,
            "Retarget ke rig MOD",
            self._workflow_retarget,
            primary=True,
        )
        self._choice_row(
            rig,
            "Layout preview",
            "workflow_preview_layout",
            ["overlay", "side_by_side"],
            "overlay",
        )
        self._action(
            rig,
            "Bandingkan & atur posisi di Blender",
            self._workflow_blender_preview,
        )
        self._help_section(
            rig,
            "fit-template menjaga origin; fit-bounds menskalakan dan memusatkan bounds "
            "model ke template. Periksa kesesuaian gagang di Blender dan koreksi dengan "
            "G/R/S sebelum ekspor posisi.",
        )

        texture_step = self._workflow_group(content, "Tekstur")
        texture_target = self._section(
            texture_step, "Pilih TEX pada folder weapon yang dipilih"
        )
        self.workflow_selected_texture_label = tk.StringVar(value="Belum memilih TEX.")
        ttk.Label(
            texture_target,
            textvariable=self.workflow_selected_texture_label,
            wraplength=700,
        ).pack(anchor="w", pady=(0, 4))
        texture_frame = ttk.Frame(texture_target)
        texture_frame.pack(fill="both", expand=True)
        texture_scroll = ttk.Scrollbar(texture_frame, orient="vertical")
        self.workflow_texture_list = tk.Listbox(
            texture_frame,
            height=5,
            exportselection=False,
            yscrollcommand=texture_scroll.set,
        )
        self._style_listbox(self.workflow_texture_list)
        self.workflow_texture_list.pack(side="left", fill="both", expand=True)
        texture_scroll.configure(command=self.workflow_texture_list.yview)
        texture_scroll.pack(side="right", fill="y")
        self.workflow_texture_list.bind(
            "<<ListboxSelect>>", self._select_workflow_texture
        )
        self._path_row(
            texture_target,
            "Simpan preview PNG",
            "workflow_texture_preview",
            "save",
            PNG_TYPES,
            ".png",
        )
        self._action(
            texture_target,
            "Preview TEX terpilih",
            self._workflow_preview_texture,
        )
        self._path_row(
            texture_target,
            "Gambar sumber",
            "workflow_texture_image",
            "open",
            IMAGE_TYPES,
        )
        self._path_row(
            texture_target,
            "Simpan TEX baru",
            "workflow_texture_output",
            "save",
            TEX_TYPES,
            ".tex",
        )
        self._action(
            texture_target,
            "Encode TEX & antrekan penggantian",
            self._workflow_encode_texture,
        )
        queued = self._section(texture_step, "TEX yang akan diganti saat ekspor ARC")
        queue_frame = ttk.Frame(queued)
        queue_frame.pack(fill="both", expand=True)
        queue_scroll = ttk.Scrollbar(queue_frame, orient="vertical")
        self.workflow_texture_override_list = tk.Listbox(
            queue_frame,
            height=4,
            exportselection=False,
            yscrollcommand=queue_scroll.set,
        )
        self._style_listbox(self.workflow_texture_override_list)
        self.workflow_texture_override_list.pack(side="left", fill="both", expand=True)
        queue_scroll.configure(command=self.workflow_texture_override_list.yview)
        queue_scroll.pack(side="right", fill="y")
        self._action(
            queued,
            "Hapus penggantian terpilih dari antrean",
            self._workflow_remove_texture_override,
        )
        transparency = self._section(
            texture_step,
            "Mode transparan untuk MOD dan TEX terpilih",
        )
        self._text_row(
            transparency,
            "Opasitas akhir (%)",
            "workflow_opacity",
            "50",
        )
        self._path_row(
            transparency,
            "Simpan TEX transparan",
            "workflow_transparency_texture_output",
            "save",
            TEX_TYPES,
            ".tex",
        )
        self._path_row(
            transparency,
            "Simpan MRL transparan",
            "workflow_transparency_mrl_output",
            "save",
            MRL_TYPES,
            ".mrl",
        )
        self._action(
            transparency,
            "Terapkan transparansi (TEX + MRL)",
            self._workflow_make_transparent,
        )
        ttk.Label(
            transparency,
            text="Opasitas 50% berarti alpha gambar dikalikan 0,5; alpha cutout yang sudah ada tetap dipertahankan.",
            wraplength=700,
        ).pack(anchor="w", pady=(2, 4))
        ttk.Label(transparency, text="MRL yang akan diatur").pack(anchor="w")
        self.workflow_mrl_override_list = tk.Listbox(
            transparency,
            height=3,
            exportselection=False,
        )
        self._style_listbox(self.workflow_mrl_override_list)
        self.workflow_mrl_override_list.pack(fill="both", expand=True)
        self._help_section(
            texture_step,
            "Model FBX/PMX boleh dipilih langsung atau sebagai ZIP yang berisi tepat "
            "satu model dan semua gambar pendukung; struktur folder ZIP dipertahankan "
            "saat impor ke Blender. Saat membangun MOD, setiap material dengan satu "
            "Image Texture yang terhubung langsung ke Base Color akan mendapat TEX "
            "baru dan binding MRL sendiri. Ukuran dan jumlah TEX tidak harus sama dengan "
            "template. Map normal/roughness belum dipetakan. Untuk mode transparan, "
            "pilih TEX albedo/base (biasanya berakhiran _BM, bukan _BM+A), lalu gunakan "
            "aksi TEX + MRL. TEX BC3/RGBA8 didukung; mode ini mempertahankan blok warna "
            "TEX dan mengatur blend/refleksi MRL weapon terkait. Jika TEX dipakai MRL "
            "lain, aplikasi akan meminta konfirmasi.",
        )
        texture_optimization = self._section(
            texture_step,
            "Kompresi dan ukuran TEX albedo",
        )
        self._choice_row(
            texture_optimization,
            "Kompresi",
            "workflow_texture_compression",
            ["auto", "template", "bc1", "bc3"],
            "auto",
        )
        self._choice_row(
            texture_optimization,
            "Binding albedo",
            "workflow_texture_binding",
            ["reuse", "append"],
            "reuse",
        )
        self._choice_row(
            texture_optimization,
            "Sisi maksimum",
            "workflow_texture_max_size",
            ["keep", "128", "256", "512", "1024", "2048"],
            "keep",
        )
        self._help_section(
            texture_optimization,
            "Auto memakai BC1 untuk gambar opaque dan BC3 untuk gambar dengan alpha. "
            "Reuse (default) mengganti payload TEX pada path MRL yang sudah ada dan "
            "dapat memindahkan selector albedo antar-slot yang aman; path itu mungkin "
            "dipakai material/MRL lain. Append menambah TEX ke ARC dan memakai slot "
            "albedo MRL asli yang aman (1-3); build berhenti bila slot aman tidak cukup. "
            "Resize tidak aktif pada keep; jika batas px dipilih, aplikasi menampilkan "
            "peringatan dan meminta konfirmasi sebelum memperkecil gambar. Ukuran px "
            "adalah batas sisi terpanjang dan rasio aspek tetap dijaga.",
        )

        sound_step = self._workflow_group(content, "Suara")
        sound_section = self._section(
            sound_step,
            "Slot suara pada weapon SND ARC",
        )
        self.workflow_sound_status = tk.StringVar(
            value="Buka project untuk memindai SND ARC."
        )
        ttk.Label(
            sound_section,
            textvariable=self.workflow_sound_status,
            wraplength=700,
        ).pack(anchor="w", pady=(0, 4))
        self.workflow_selected_sound_label = tk.StringVar(value="Belum memilih slot suara.")
        ttk.Label(
            sound_section,
            textvariable=self.workflow_selected_sound_label,
            wraplength=700,
        ).pack(anchor="w", pady=(0, 4))
        sound_frame = ttk.Frame(sound_section)
        sound_frame.pack(fill="both", expand=True)
        sound_scroll = ttk.Scrollbar(sound_frame, orient="vertical")
        self.workflow_sound_list = tk.Listbox(
            sound_frame,
            height=6,
            exportselection=False,
            yscrollcommand=sound_scroll.set,
        )
        self._style_listbox(self.workflow_sound_list)
        self.workflow_sound_list.pack(side="left", fill="both", expand=True)
        sound_scroll.configure(command=self.workflow_sound_list.yview)
        sound_scroll.pack(side="right", fill="y")
        self.workflow_sound_list.bind(
            "<<ListboxSelect>>",
            self._select_workflow_sound,
        )
        self._path_row(
            sound_section,
            "Suara pengganti",
            "workflow_sound_input",
            "open",
            AUDIO_TYPES,
        )
        sound_actions = ttk.Frame(sound_section)
        sound_actions.pack(fill="x", pady=(4, 0))
        for label, callback in (
            ("Putar suara asli", self._workflow_play_original_sound),
            ("Putar pengganti", self._workflow_play_replacement_sound),
            ("Stop", self._workflow_stop_sound_preview),
            ("Antrekan penggantian", self._workflow_queue_sound_override),
        ):
            button = ttk.Button(
                sound_actions,
                text=label,
                command=lambda operation=callback: self._invoke(operation),
            )
            button.pack(side="left", padx=(0, 6))
            self.action_buttons.append(button)
        sound_queue = self._section(sound_step, "Suara yang akan diganti saat ekspor")
        sound_queue_frame = ttk.Frame(sound_queue)
        sound_queue_frame.pack(fill="both", expand=True)
        sound_queue_scroll = ttk.Scrollbar(sound_queue_frame, orient="vertical")
        self.workflow_sound_override_list = tk.Listbox(
            sound_queue_frame,
            height=4,
            exportselection=False,
            yscrollcommand=sound_queue_scroll.set,
        )
        self._style_listbox(self.workflow_sound_override_list)
        self.workflow_sound_override_list.pack(side="left", fill="both", expand=True)
        sound_queue_scroll.configure(command=self.workflow_sound_override_list.yview)
        sound_queue_scroll.pack(side="right", fill="y")
        self._action(
            sound_queue,
            "Hapus penggantian terpilih dari antrean",
            self._workflow_remove_sound_override,
        )
        self._help_section(
            sound_step,
            "Slot dibaca dari arc/<kategori>/snd/<ID>.arc. Pilih slot dan file WAV, MP3, "
            "atau OGG, lalu antrekan penggantian. File otomatis dikonversi ke WAV PCM "
            "mono 48 kHz di generated/sound_input dan dipakai saat ekspor. Preview "
            "suara asli maupun pengganti diputar sebagai WAV sementara. MP3/OGG dan "
            "WAV selain PCM 8/16-bit memerlukan ffmpeg di PATH. WAV PCM itu kemudian "
            "dikodekan ke format SND ARC; suara asli tidak diubah.",
        )

        build_step = self._workflow_group(content, "Build & ekspor")
        build = self._section(build_step, "Bangun atau nonaktifkan MOD terpilih")
        self._path_row(
            build, "Simpan MOD custom", "workflow_built_mod", "save", MOD_TYPES, ".mod"
        )
        self._action(
            build,
            "Bangun MOD",
            self._workflow_build_mod,
            primary=True,
        )
        self._force_row(build, "workflow_build")
        self._action(
            build,
            "Hilangkan geometri MOD terpilih",
            self._workflow_disable_selected_mod,
        )
        ttk.Label(build, text="MOD yang akan dimasukkan ke ARC").pack(anchor="w")
        self.workflow_built_mod_list = tk.Listbox(
            build,
            height=4,
            exportselection=False,
        )
        self._style_listbox(self.workflow_built_mod_list)
        self.workflow_built_mod_list.pack(fill="both", expand=True)
        self._action(
            build,
            "Hapus pilihan dari daftar ekspor",
            self._workflow_remove_built_mod,
        )
        export = self._section(build_step, "Kemas ARC baru dengan MOD pengganti")
        ttk.Label(
            export,
            text="ARC memakai nama ID aslinya; ZIP dibuat di finish/<nama proyek>.zip "
                 "dengan struktur romfs/nativeNX/arc/weapon/<tipe>/<ID>.arc.",
            wraplength=700,
        ).pack(anchor="w")
        self._action(
            export,
            "Ekspor ARC + ZIP",
            self._workflow_pack_arc,
            primary=True,
        )
        self._help_section(
            build_step,
            "Pembuatan MOD custom, penonaktifan geometri, dan penggantian TEX bersifat "
            "opsional. Nonaktifkan geometri dengan index count nol untuk menyembunyikan "
            "model (termasuk bayangannya, sesuai uji sebelumnya). Semua perubahan hanya "
            "menjadi override ketika ekspor; ARC asli dan file hasil ekstrak tetap aman. "
            "Saat ekspor beberapa build mode reuse dengan gambar base-color berbeda dari "
            "folder weapon yang sama, tool otomatis menggabungkan tekstur menjadi satu "
            "atlas, memetakan ulang UV, dan mengecilkan atlas bila sisinya melebihi 2480 px.",
        )
        log_section = self._section(content, "Aktivitas")
        self.log = scrolledtext.ScrolledText(
            log_section,
            height=6,
            state="disabled",
            wrap="word",
            font=("Consolas", 9),
            background="#FFFFFF",
            foreground="#233044",
            insertbackground="#233044",
            selectbackground="#2D67B2",
            selectforeground="#FFFFFF",
            relief="flat",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground="#D9E2EF",
            highlightcolor="#2D67B2",
        )
        self.log.pack(fill="x", expand=False)

    def _workflow_weapon_type_changed(self, _event=None) -> None:
        variant = self.workflow_weapon_type_labels.get(
            self.workflow_weapon_type_var.get()
        )
        self.choice_vars["workflow_variant"].set(variant or "")
        options = (
            list_weapon_arc_options(
                self.arc_directory,
                variant,
                self.workflow_weapon_catalog,
            )
            if variant is not None else []
        )
        self.workflow_arc_paths = dict(options)
        if self.workflow_arc_combobox is not None:
            labels = list(self.workflow_arc_paths)
            self.workflow_arc_combobox.configure(
                values=labels,
                state="readonly" if labels else "disabled",
            )
            self.workflow_arc_var.set(labels[0] if labels else "")
        selected_path = (
            self.workflow_arc_paths.get(self.workflow_arc_var.get())
            if self.workflow_arc_var.get() else None
        )
        self.path_vars["workflow_arc"].set(
            str(selected_path) if selected_path is not None else ""
        )
        self.path_vars["workflow_output_arc"].set("")

    def _workflow_arc_changed(self, _event=None) -> None:
        selected_path = self.workflow_arc_paths.get(self.workflow_arc_var.get())
        self.path_vars["workflow_arc"].set(
            str(selected_path) if selected_path is not None else ""
        )
        if selected_path is not None and self.workflow_work_dir is not None:
            output = self.workflow_work_dir / "generated" / f"{selected_path.stem}.arc"
            self.path_vars["workflow_output_arc"].set(str(output))

    def _workflow_selected_variant(self) -> str:
        variant = self.choice_vars["workflow_variant"].get()
        if variant not in self.workflow_weapon_catalog:
            raise ValueError("Pilih tipe senjata terlebih dahulu.")
        return variant

    def _workflow_selected_arc(self) -> Path:
        source = self.workflow_arc_paths.get(self.workflow_arc_var.get())
        if source is None or not source.is_file():
            raise ValueError("Pilih ARC dari daftar untuk tipe senjata tersebut.")
        self.path_vars["workflow_arc"].set(str(source))
        return source

    def _workflow_project_directory(self) -> Path:
        project_name = validate_project_name(
            self._required_text("workflow_project_name", "nama proyek")
        )
        work_dir = (ROOT / "work" / project_name).resolve()
        self.path_vars["workflow_workdir"].set(str(work_dir))
        return work_dir

    def _build_arc_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text="ARC")

        unpack = self._section(tab, "Ekstrak arsip")
        self._path_row(unpack, "File ARC", "unpack_input", "open", ARC_TYPES)
        self._path_row(unpack, "Folder tujuan", "unpack_output", "directory")
        self._force_row(unpack, "unpack")
        self._action(unpack, "Ekstrak ARC", self._unpack_arc)

        pack = self._section(tab, "Kemas folder kerja")
        self._path_row(pack, "Folder kerja", "pack_input", "directory")
        self._path_row(pack, "Simpan sebagai", "pack_output", "save", ARC_TYPES, ".arc")
        self._force_row(pack, "pack")
        self._action(pack, "Kemas ARC", self._pack_arc)

        self._help_section(
            tab,
            "Cara pakai: ekstrak ARC ke folder kerja, edit file hasil ekstrak, lalu kemas "
            "folder yang sama menjadi ARC baru.\nPenting: folder kerja harus memiliki "
            "_weaponmod_manifest.json. Kemas ARC hanya menyertakan entry yang tercatat "
            "di manifest; simpan hasil sebagai file baru agar arsip asli tetap aman.",
        )

    def _build_tex_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text="TEX")

        info = self._section(tab, "Informasi tekstur")
        self._path_row(info, "File TEX", "tex_info_input", "open", TEX_TYPES)
        self._action(info, "Lihat info TEX", self._tex_info)

        export = self._section(tab, "Ekspor TEX ke PNG")
        self._path_row(export, "File TEX", "tex_export_input", "open", TEX_TYPES)
        self._path_row(export, "Simpan PNG", "tex_export_output", "save", PNG_TYPES, ".png")
        self._text_row(export, "Mip level", "tex_mip", "0")
        self._force_row(export, "tex_export")
        self._action(export, "Ekspor PNG", self._tex_to_png)

        encode = self._section(tab, "Buat TEX dari PNG")
        self._path_row(encode, "File PNG", "png_input", "open", PNG_TYPES)
        self._path_row(encode, "TEX template", "png_template", "open", TEX_TYPES)
        self._path_row(encode, "Simpan TEX", "png_output", "save", TEX_TYPES, ".tex")
        self._force_row(encode, "png_encode")
        self._action(encode, "Buat TEX", self._png_to_tex)

        self._help_section(
            tab,
            "Cara pakai: lihat info TEX untuk memeriksa ukuran, format, dan mip. Saat "
            "ekspor, pilih mip yang diinginkan (0 adalah mip terbesar). Untuk membuat "
            "TEX, pilih PNG, TEX template asli, lalu lokasi output. Template menentukan "
            "format; ukuran sumber boleh berbeda dan mip penuh akan dibuat untuk ukuran "
            "baru. Ukuran yang sama mempertahankan jumlah mip template; "
            "mengubah alpha tekstur saja tidak mengatur transparansi material.",
        )

    def _build_mrl_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text="MRL")

        info = self._section(tab, "Referensi tekstur MRL")
        self._path_row(info, "File MRL", "mrl_info_input", "open", MRL_TYPES)
        self._action(info, "Lihat info MRL", self._mrl_info)

        replace = self._section(tab, "Ganti path tekstur")
        self._path_row(replace, "MRL sumber", "mrl_replace_input", "open", MRL_TYPES)
        self._path_row(replace, "Simpan MRL", "mrl_replace_output", "save", MRL_TYPES, ".mrl")
        self._text_row(replace, "Path lama", "mrl_from")
        self._text_row(replace, "Path baru", "mrl_to")
        self._force_row(replace, "mrl_replace")
        self._action(replace, "Ganti path MRL", self._mrl_replace)

        self._help_section(
            tab,
            "Cara pakai: lihat referensi tekstur pada MRL, lalu salin path lama yang "
            "ingin diganti secara persis. Isi path baru dan simpan sebagai MRL baru.\n"
            "Penting: path harus ASCII, cocok tepat satu kali, dan path lama/baru harus "
            "sama panjang. Operasi ini hanya mengubah referensi; tidak membuat file TEX "
            "atau mengatur transparansi material.",
        )

    def _build_mod_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text="MOD")

        info = self._section(tab, "Informasi model")
        self._path_row(info, "File MOD", "mod_info_input", "open", MOD_TYPES)
        self._action(info, "Lihat info MOD", self._mod_info)

        patch = self._section(tab, "Terapkan posisi vertex dari Blender")
        self._path_row(patch, "MOD sumber", "mod_patch_input", "open", MOD_TYPES)
        self._path_row(patch, "Posisi JSON", "mod_positions", "open", JSON_TYPES)
        self._path_row(patch, "Simpan MOD", "mod_patch_output", "save", MOD_TYPES, ".mod")
        self._force_row(patch, "mod_patch")
        self._action(patch, "Patch vertex", self._mod_patch)

        self._help_section(
            tab,
            "Cara pakai: periksa MOD, lalu pilih file posisi JSON hasil ekspor dari "
            "Blender dan simpan hasil patch sebagai MOD baru.\nPenting: jumlah mesh dan "
            "vertex harus tetap. Ubah vertex di Edit Mode; jangan mengubah topology "
            "(menambah/menghapus vertex) atau transform objek.",
        )

    def _build_model_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text="Impor model")

        source = self._section(tab, "Ekspor model sumber untuk retarget")
        self._path_row(
            source, "Model atau paket ZIP", "source_model", "open", SOURCE_MODEL_TYPES
        )
        self._path_row(
            source, "MOD template", "source_template", "open", MOD_TYPES
        )
        self._path_row(
            source, "Blender", "source_blender", "open", BLENDER_TYPES
        )
        self._path_row(
            source, "Simpan data JSON", "source_output", "save", JSON_TYPES, ".json"
        )
        self._action(source, "Impor & ekspor data", self._export_weapon_source)

        self._help_section(
            tab,
            "Langkah awal alur penggantian model: pilih BLEND, FBX, PMX, GLB/GLTF, OBJ, "
            "DAE, STL, PLY, atau ZIP berisi tepat satu model dan file pendamping. ZIP "
            "mempertahankan struktur folder agar tekstur relatif ditemukan. FBX/GLTF/OBJ/"
            "DAE/STL/PLY memakai importer Blender; PMX memerlukan MMD Tools terpasang "
            "dan aktif pada Blender yang dipilih di form ini. Format "
            "statis tanpa rig otomatis diberi satu bone root (rigid) agar dapat diproses. "
            "Data geometri, UV, material, skeleton, dan weight disimpan ke JSON; gambar "
            "packed diekstrak ke folder tekstur di samping JSON. Penggantian TEX game "
            "dilakukan pada langkah Tekstur/build.",
        )

    def _build_retarget_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text="Rig & skala")

        mapping = self._section(tab, "Pemetaan skeleton")
        self._path_row(mapping, "Model source JSON", "retarget_input", "open", JSON_TYPES)
        self._choice_row(
            mapping,
            "Mode tulang",
            "retarget_bone_mode",
            ["auto-root", "manual"],
            "auto-root",
        )
        self._path_row(mapping, "File mapping", "retarget_bone_map", "open", JSON_TYPES)
        self._path_row(
            mapping,
            "Simpan template map",
            "retarget_map_output",
            "save",
            JSON_TYPES,
            ".json",
        )
        self._action(mapping, "Buat template mapping", self._make_retarget_map_template)

        scale = self._section(tab, "Skala dan output")
        self._choice_row(
            scale,
            "Mode skala",
            "retarget_scale_mode",
            ["fit-template", "fit-bounds", "factor"],
            "fit-template",
        )
        self._text_row(scale, "Faktor skala", "retarget_scale_factor", "1.0")
        self._path_row(
            scale,
            "Simpan hasil JSON",
            "retarget_output",
            "save",
            JSON_TYPES,
            ".json",
        )
        self._action(scale, "Retarget skeleton", self._retarget_weapon_json)
        self._help_section(
            tab,
            "auto-root hanya untuk model sumber satu tulang; tulang itu dipetakan ke root "
            "target. Model berskeleton banyak memakai manual: buat template map, isi setiap "
            "target_index berdasarkan urutan bone pada MOD (0, 1, ...), lalu pilih file map. "
            "fit-template menghitung skala seragam tanpa menggeser origin. fit-bounds "
            "menskalakan lalu memusatkan bounds model pada bounds template; periksa gagang "
            "dan koreksi di Blender. Mode factor memakai nilai manual. Hasilnya JSON "
            "retarget, belum MOD siap game.",
        )

    def _build_mod_writer_tab(self, notebook: ttk.Notebook) -> None:
        tab = ttk.Frame(notebook, padding=8)
        notebook.add(tab, text="MOD baru")

        writer = self._section(tab, "Bangun MOD dari JSON retarget")
        self._path_row(writer, "Retarget JSON", "writer_input", "open", JSON_TYPES)
        self._path_row(writer, "Simpan MOD baru", "writer_output", "save", MOD_TYPES, ".mod")
        self._text_row(writer, "Material index", "writer_material_index")
        self._action(writer, "Bangun MOD", self._build_mod_from_json)
        self._help_section(
            tab,
            "Writer awal mendukung mesh topology baru dengan satu influence penuh ke bone "
            "target 0. Format vertex one-weight dipilih dari MOD template; skeleton, group, "
            "dan tabel material berasal dari template. Material index kosong memakai "
            "material mesh template yang kompatibel. Tekstur/MRL belum diganti. Periksa "
            "MOD hasilnya sebelum mengganti entry di folder ARC kerja.",
        )

    def _pick_path(
        self,
        key: str,
        mode: str,
        filetypes: list[tuple[str, str]] | None,
        default_extension: str,
    ) -> None:
        current = self.path_vars[key].get().strip()
        current_path = Path(current) if current else None
        initial_dir = (
            current_path if current_path and current_path.is_dir()
            else current_path.parent if current_path and current_path.parent.exists()
            else ROOT
        )
        if mode == "directory":
            selected = filedialog.askdirectory(
                title="Pilih folder",
                initialdir=str(initial_dir),
                mustexist=False,
            )
        elif mode == "save":
            selected = filedialog.asksaveasfilename(
                title="Pilih lokasi output",
                initialdir=str(initial_dir),
                initialfile=current_path.name if current_path else "",
                defaultextension=default_extension,
                filetypes=filetypes or [("Semua file", "*.*")],
            )
        else:
            selected = filedialog.askopenfilename(
                title="Pilih file",
                initialdir=str(initial_dir),
                filetypes=filetypes or [("Semua file", "*.*")],
            )
        if selected:
            self.path_vars[key].set(selected)

    def _required_path(self, key: str, label: str) -> str:
        value = self.path_vars[key].get().strip()
        if not value:
            raise ValueError(f"Pilih {label} terlebih dahulu.")
        return value

    def _required_text(self, key: str, label: str) -> str:
        value = self.text_vars[key].get().strip()
        if not value:
            raise ValueError(f"Isi {label} terlebih dahulu.")
        return value

    def _force_args(self, key: str) -> list[str]:
        return ["--force"] if self.force_vars[key].get() else []

    def _submit(
        self,
        label: str,
        *arguments: str,
        on_success: Callable[[], None] | None = None,
    ) -> None:
        self._submit_command(
            label,
            [sys.executable, str(CONVERTER), *arguments],
            on_success=on_success,
        )

    def _submit_command(
        self,
        label: str,
        command: list[str],
        on_success: Callable[[], None] | None = None,
    ) -> None:
        if self.busy:
            return
        self._append_log(f"\n[{label}]")
        environment = os.environ.copy()
        environment["PYTHONUTF8"] = "1"
        log_file = None
        self.process_success_callback = on_success
        try:
            log_file = tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                errors="replace",
                prefix="weaponmod-",
                suffix=".log",
                delete=False,
            )
            self.process_log_path = Path(log_file.name)
            self.process = subprocess.Popen(
                command,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as error:
            if log_file is not None:
                log_file.close()
                try:
                    Path(log_file.name).unlink()
                except OSError as cleanup_error:
                    self._append_log(f"Gagal menghapus log sementara: {cleanup_error}")
            self.process_log_path = None
            self.process_success_callback = None
            self.status.set(f"Gagal memulai: {label}.")
            self._append_log(str(error))
            messagebox.showerror("Gagal memulai converter", str(error), parent=self.root)
            return
        log_file.close()
        self.busy = True
        self.status.set(f"Menjalankan: {label}...")
        for button in self.action_buttons:
            button.configure(state="disabled")
        for button in self.home_navigation_buttons:
            button.configure(state="disabled")
        self.root.after(100, self._poll_process, label)

    def _poll_process(self, label: str) -> None:
        process = self.process
        if process is None:
            return
        return_code = process.poll()
        if return_code is None:
            self.root.after(100, self._poll_process, label)
            return
        process.communicate()
        stdout = ""
        log_path = self.process_log_path
        if log_path is not None:
            try:
                stdout = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError as error:
                stdout = f"Gagal membaca log proses: {error}"
            try:
                log_path.unlink()
            except OSError as error:
                stdout += f"\nGagal menghapus log sementara: {error}"
        self.process = None
        self.process_log_path = None
        self._finish(label, return_code, stdout, "")

    def _finish(self, label: str, return_code: int, stdout: str, stderr: str) -> None:
        if stdout:
            self._append_log(stdout.rstrip())
        if stderr:
            self._append_log(stderr.rstrip())
        self.busy = False
        for button in self.action_buttons:
            button.configure(state="normal")
        for button in self.home_navigation_buttons:
            button.configure(state="normal")
        self._project_selection_changed()
        if return_code == 0:
            self.status.set(f"Selesai: {label}.")
            callback = self.process_success_callback
            self.process_success_callback = None
            if callback is not None:
                self._invoke(callback)
        else:
            self.process_success_callback = None
            self.status.set(f"Gagal: {label}.")
            messagebox.showerror(
                "Operasi gagal",
                stderr.strip() or stdout.strip() or f"Proses keluar dengan kode {return_code}.",
                parent=self.root,
            )

    def _append_log(self, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        if not self.busy:
            self.status.set("Siap.")

    def _close(self) -> None:
        if self.busy:
            messagebox.showwarning(
                "Operasi sedang berjalan",
                "Tunggu sampai proses selesai sebelum menutup GUI.",
                parent=self.root,
            )
            return
        self._workflow_stop_sound_preview()
        self.root.destroy()

    def _invoke(self, operation) -> None:
        try:
            operation()
        except (OSError, ValueError, KeyError, TypeError) as error:
            messagebox.showerror("Operasi tidak dapat dilanjutkan", str(error), parent=self.root)

    def _workflow_unpack_arc(self) -> None:
        variant = self._workflow_selected_variant()
        source = self._workflow_selected_arc()
        work_dir = self._workflow_project_directory()
        if work_dir.exists():
            if not work_dir.is_dir():
                raise ValueError(f"Folder proyek bukan direktori: {work_dir}")
            if next(work_dir.iterdir(), None) is not None:
                raise ValueError(
                    "Folder project sudah berisi file. Gunakan 'Buka / scan project "
                    "yang sudah ada' untuk melanjutkan."
                )
        self.workflow_source_arc = source.resolve()
        self.workflow_work_dir = work_dir.resolve()
        self.workflow_variant = variant
        self.workflow_selected_entry = None
        self.workflow_mod_entries = []
        self.workflow_texture_entries = []
        self.workflow_texture_overrides = []
        self.workflow_sound_archive_path = None
        self.workflow_sound_output_path = None
        self.workflow_sound_slots = []
        self.workflow_sound_overrides = {}
        self.workflow_selected_sound = None
        self.workflow_mrl_entries = []
        self.workflow_mrl_overrides = []
        self.workflow_selected_texture = None
        self.path_vars["workflow_texture_image"].set("")
        self.workflow_built_template = None
        self.workflow_built_output = None
        self.workflow_built_mods = {}
        self._workflow_refresh_built_mod_list()
        self.workflow_selected_entry = None
        self.workflow_mod_options = {}
        self.workflow_mod_var.set("")
        if self.workflow_mod_combobox is not None:
            self.workflow_mod_combobox.configure(values=(), state="disabled")
        if self.workflow_selected_label is not None:
            self.workflow_selected_label.set("Belum memilih MOD.")
        if self.workflow_texture_list is not None:
            self.workflow_texture_list.delete(0, "end")
        if self.workflow_selected_texture_label is not None:
            self.workflow_selected_texture_label.set("Belum memilih TEX.")
        if self.workflow_texture_override_list is not None:
            self.workflow_texture_override_list.delete(0, "end")
        if self.workflow_sound_list is not None:
            self.workflow_sound_list.delete(0, "end")
        if self.workflow_sound_override_list is not None:
            self.workflow_sound_override_list.delete(0, "end")
        if self.workflow_mrl_override_list is not None:
            self.workflow_mrl_override_list.delete(0, "end")
        if self.workflow_sound_status is not None:
            self.workflow_sound_status.set("Memindai sound ARC...")
        if self.workflow_selected_sound_label is not None:
            self.workflow_selected_sound_label.set("Belum memilih slot suara.")
        self.path_vars["workflow_sound_input"].set("")
        self._submit(
            "Buat project dan ekstrak ARC",
            "arc-unpack",
            str(source),
            str(work_dir),
            on_success=self._workflow_project_created,
        )

    def _workflow_project_created(self) -> None:
        self._scan_workflow_mods()
        self._workflow_scan_sound_archive()
        self._workflow_save_state()
        self._refresh_project_list()
        self._show_workflow()

    def _workflow_scan_existing(self) -> None:
        variant = self._workflow_selected_variant()
        source = self._workflow_selected_arc()
        work_dir = self._workflow_project_directory()
        if not work_dir.is_dir() or not (work_dir / "_weaponmod_manifest.json").is_file():
            raise ValueError("Folder project tidak memiliki manifest ARC hasil ekstraksi.")
        self.workflow_source_arc = source.resolve()
        self.workflow_work_dir = work_dir.resolve()
        self.workflow_variant = variant
        self.workflow_selected_entry = None
        self.workflow_selected_texture = None
        self.workflow_built_template = None
        self.workflow_built_output = None
        self.workflow_built_mods = {}
        self.workflow_texture_overrides = []
        self.workflow_sound_overrides = {}
        self.workflow_sound_output_path = None
        self.workflow_mrl_overrides = []
        self._workflow_refresh_built_mod_list()
        self.workflow_mod_options = {}
        self.workflow_mod_var.set("")
        if self.workflow_mod_combobox is not None:
            self.workflow_mod_combobox.configure(values=(), state="disabled")
        if self.workflow_texture_list is not None:
            self.workflow_texture_list.delete(0, "end")
        if self.workflow_texture_override_list is not None:
            self.workflow_texture_override_list.delete(0, "end")
        if self.workflow_sound_list is not None:
            self.workflow_sound_list.delete(0, "end")
        if self.workflow_sound_override_list is not None:
            self.workflow_sound_override_list.delete(0, "end")
        if self.workflow_mrl_override_list is not None:
            self.workflow_mrl_override_list.delete(0, "end")
        if self.workflow_selected_label is not None:
            self.workflow_selected_label.set("Belum memilih MOD.")
        if self.workflow_selected_texture_label is not None:
            self.workflow_selected_texture_label.set("Belum memilih TEX.")
        if self.workflow_sound_status is not None:
            self.workflow_sound_status.set("Memindai sound ARC...")
        if self.workflow_selected_sound_label is not None:
            self.workflow_selected_sound_label.set("Belum memilih slot suara.")
        self.path_vars["workflow_sound_input"].set("")
        self._scan_workflow_mods()
        self._workflow_scan_sound_archive()
        self._workflow_load_state()

    def _scan_workflow_mods(self) -> None:
        if self.workflow_work_dir is None or self.workflow_variant is None:
            raise ValueError("Informasi proyek tidak tersedia; ekstrak ulang ARC.")
        manifest_path = self.workflow_work_dir / "_weaponmod_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if not isinstance(manifest, dict):
            raise ValueError("Isi manifest proyek tidak valid.")
        if manifest.get("format") != "MHGU ARC" or manifest.get("version") != 0x11:
            raise ValueError("Manifest proyek bukan arsip MHGU ARC v0x11.")
        records = manifest.get("entries")
        if not isinstance(records, list):
            raise ValueError("Manifest proyek tidak memiliki daftar entry.")

        work_root = self.workflow_work_dir.resolve()
        self.workflow_mod_entries = []
        self.workflow_texture_entries = []
        self.workflow_mrl_entries = []
        self.workflow_texture_overrides = []
        self.workflow_mrl_overrides = []
        if self.workflow_texture_override_list is not None:
            self.workflow_texture_override_list.delete(0, "end")
        if self.workflow_mrl_override_list is not None:
            self.workflow_mrl_override_list.delete(0, "end")
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("Manifest berisi entry dengan format tidak valid.")
            type_hash = int(record.get("type_hash", -1))
            if type_hash not in (0x58A15856, 0x241F5DEB, 0x2749C8A8):
                continue
            archive_path = str(record.get("path", "")).replace("\\", "/").strip("/")
            if (
                type_hash != 0x2749C8A8
                and self.workflow_variant not in archive_path.split("/")
            ):
                continue
            expected_suffix = {
                0x58A15856: ".mod",
                0x241F5DEB: ".tex",
                0x2749C8A8: ".mrl",
            }[type_hash]
            relative_text = str(record.get("file", ""))
            absolute, relative = self._workflow_resolve_manifest_file(
                work_root,
                relative_text,
                expected_suffix,
            )
            target = {
                "archive_path": archive_path,
                "file": relative.as_posix(),
                "full_path": str(absolute),
            }
            if type_hash == 0x58A15856:
                self.workflow_mod_entries.append(target)
            elif type_hash == 0x241F5DEB:
                self.workflow_texture_entries.append(target)
            else:
                self.workflow_mrl_entries.append(target)

        if self.workflow_mod_combobox is None:
            raise ValueError("Daftar MOD proyek belum siap.")
        self.workflow_mod_options = {}
        for entry in self.workflow_mod_entries:
            self.workflow_mod_options[self._workflow_mod_label(entry)] = entry
        labels = list(self.workflow_mod_options)
        self.workflow_mod_combobox.configure(
            values=labels,
            state="readonly" if labels else "disabled",
        )
        self.workflow_mod_var.set("")
        self.workflow_selected_entry = None
        if not self.workflow_mod_entries:
            self.status.set(f"Tidak ada file MOD untuk varian {self.workflow_variant}.")
            messagebox.showwarning(
                "MOD tidak ditemukan",
                f"ARC ini tidak memiliki entry MOD untuk {self.workflow_variant}.",
                parent=self.root,
            )
        else:
            self.status.set(
                f"Ditemukan {len(self.workflow_mod_entries)} file MOD untuk "
                f"{self.workflow_variant}; pilih file yang akan diganti."
            )

    def _workflow_scan_sound_archive(self) -> None:
        self._workflow_stop_sound_preview()
        self.workflow_sound_slots = []
        self.workflow_sound_overrides = {}
        self.workflow_selected_sound = None
        self.workflow_sound_output_path = None
        if self.workflow_source_arc is None or self.workflow_variant is None:
            raise ValueError("Informasi ARC untuk memindai suara tidak tersedia.")

        source = (
            self.arc_directory
            / self.workflow_variant
            / "snd"
            / f"{self.workflow_source_arc.stem}.arc"
        )
        self.workflow_sound_archive_path = source.resolve()
        self.path_vars["workflow_sound_input"].set("")
        if self.workflow_sound_list is not None:
            self.workflow_sound_list.delete(0, "end")
        if self.workflow_sound_override_list is not None:
            self.workflow_sound_override_list.delete(0, "end")
        if self.workflow_selected_sound_label is not None:
            self.workflow_selected_sound_label.set("Belum memilih slot suara.")

        if not source.is_file():
            if self.workflow_sound_status is not None:
                self.workflow_sound_status.set(f"Sound ARC tidak ditemukan: {source}")
            self._append_log(f"Sound ARC tidak ditemukan untuk weapon ini: {source}")
            return

        try:
            _, entries = voice.load_arc(str(source))
        except (SystemExit, struct.error, zlib.error, OSError) as error:
            raise ValueError(f"Sound ARC tidak valid: {source}") from error

        seen_slots: set[str] = set()
        for name, extension, payload in entries:
            if extension != voice.WAV_EXT:
                continue
            slot = voice.slot_of(name)
            if slot in seen_slots:
                raise ValueError(f"Nama slot suara duplikat di {source}: {slot}")
            seen_slots.add(slot)
            try:
                duration = len(voice.decode(payload)) / voice.RATE
            except (IndexError, ValueError, struct.error, zlib.error) as error:
                raise ValueError(f"Data suara rusak di {source}: {name}") from error
            self.workflow_sound_slots.append({
                "entry_name": name,
                "slot": slot,
                "payload": payload,
                "duration": duration,
            })

        if self.workflow_sound_status is not None:
            self.workflow_sound_status.set(
                f"{source} — {len(self.workflow_sound_slots)} slot suara"
            )
        self._workflow_refresh_sound_list()

    def _workflow_refresh_sound_list(self) -> None:
        if self.workflow_sound_list is None:
            return
        self.workflow_sound_list.delete(0, "end")
        for item in self.workflow_sound_slots:
            self.workflow_sound_list.insert(
                "end",
                f"{item['slot']}  |  {float(item['duration']):.3f} dtk",
            )

    def _workflow_refresh_sound_override_list(self) -> None:
        if self.workflow_sound_override_list is None:
            return
        self.workflow_sound_override_list.delete(0, "end")
        for item in self.workflow_sound_overrides.values():
            self.workflow_sound_override_list.insert(
                "end",
                f"{item['entry_name']} <= "
                f"{Path(item['source_file']).name} (WAV)",
            )

    def _select_workflow_sound(self, _event=None) -> None:
        if self.workflow_sound_list is None:
            return
        selection = self.workflow_sound_list.curselection()
        if not selection:
            return
        self._workflow_stop_sound_preview()
        item = self.workflow_sound_slots[int(selection[0])]
        entry_name = str(item["entry_name"])
        self.workflow_selected_sound = entry_name
        if self.workflow_selected_sound_label is not None:
            self.workflow_selected_sound_label.set(
                f"{item['slot']} — {float(item['duration']):.3f} detik"
            )
        queued = self.workflow_sound_overrides.get(entry_name)
        queued_source = (
            Path(queued["source_file"])
            if queued is not None
            else None
        )
        queued_audio = queued["audio_file"] if queued is not None else ""
        if queued_source is not None and queued_source.is_file():
            queued_audio = str(queued_source)
        self.path_vars["workflow_sound_input"].set(queued_audio)

    def _workflow_selected_sound_clip(self) -> WorkflowSoundSlot:
        if self.workflow_selected_sound is None:
            raise ValueError("Pilih slot suara terlebih dahulu.")
        for item in self.workflow_sound_slots:
            if item["entry_name"] == self.workflow_selected_sound:
                return item
        raise ValueError("Slot suara terpilih tidak tersedia.")

    def _workflow_read_sound_replacement(self) -> np.ndarray:
        source = Path(
            self._required_path("workflow_sound_input", "file audio pengganti")
        )
        return read_replacement_audio(source)

    def _workflow_converted_sound_path(self, entry_name: str) -> Path:
        if self.workflow_work_dir is None:
            raise ValueError("Folder project untuk menyimpan WAV hasil konversi tidak tersedia.")
        name_hash = hashlib.sha256(entry_name.encode("utf-8")).hexdigest()
        return (
            self.workflow_work_dir
            / "generated"
            / "sound_input"
            / f"{name_hash}.wav"
        )

    def _workflow_start_sound_preview(self, samples: np.ndarray, label: str) -> None:
        self._workflow_stop_sound_preview()
        try:
            import winsound
        except ImportError as error:
            raise ValueError("Preview suara GUI hanya tersedia di Windows.") from error

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as temporary:
            preview_path = Path(temporary.name)
        try:
            voice.save_wav(str(preview_path), samples)
            winsound.PlaySound(
                str(preview_path),
                winsound.SND_FILENAME | winsound.SND_ASYNC,
            )
        except (OSError, RuntimeError) as error:
            try:
                preview_path.unlink()
            except OSError as cleanup_error:
                self._append_log(f"Gagal menghapus WAV preview: {cleanup_error}")
            raise ValueError(f"Tidak dapat memutar preview suara: {error}") from error
        self.workflow_sound_preview_path = preview_path
        self.status.set(f"Memutar {label}.")

    def _workflow_stop_sound_preview(self) -> None:
        preview_path = self.workflow_sound_preview_path
        if preview_path is None:
            return
        try:
            import winsound
        except ImportError:
            winsound = None
        if winsound is not None:
            try:
                winsound.PlaySound(None, 0)
            except RuntimeError as error:
                self._append_log(f"Gagal menghentikan preview suara: {error}")
        try:
            preview_path.unlink(missing_ok=True)
        except OSError as error:
            self._append_log(f"Gagal menghapus WAV preview: {error}")
        self.workflow_sound_preview_path = None

    def _workflow_play_original_sound(self) -> None:
        item = self._workflow_selected_sound_clip()
        samples = voice.decode(bytes(item["payload"]))
        self._workflow_start_sound_preview(samples, str(item["slot"]))

    def _workflow_play_replacement_sound(self) -> None:
        item = self._workflow_selected_sound_clip()
        samples = voice.loudness(self._workflow_read_sound_replacement())
        self._workflow_start_sound_preview(samples, f"pengganti {item['slot']}")

    def _workflow_queue_sound_override(self) -> None:
        item = self._workflow_selected_sound_clip()
        source = Path(
            self._required_path("workflow_sound_input", "file audio pengganti")
        )
        samples = read_replacement_audio(source)
        entry_name = str(item["entry_name"])
        converted_audio = convert_audio_to_wav(
            samples,
            self._workflow_converted_sound_path(entry_name),
        )
        self.workflow_sound_overrides[entry_name] = {
            "entry_name": entry_name,
            "slot": str(item["slot"]),
            "audio_file": str(converted_audio),
            "source_file": str(source.resolve()),
        }
        self._workflow_refresh_sound_override_list()
        self._workflow_save_state()

    def _workflow_remove_sound_override(self) -> None:
        if self.workflow_sound_override_list is None:
            return
        selection = self.workflow_sound_override_list.curselection()
        if not selection:
            raise ValueError("Pilih penggantian suara yang akan dikeluarkan.")
        entry_names = list(self.workflow_sound_overrides)
        entry_name = entry_names[int(selection[0])]
        del self.workflow_sound_overrides[entry_name]
        self._workflow_refresh_sound_override_list()
        self._workflow_save_state()

    def _workflow_save_state(self) -> None:
        if (
            self.workflow_loading_state
            or self.workflow_work_dir is None
            or self.workflow_source_arc is None
        ):
            return
        state = {
            "schema_version": 1,
            "source_arc": str(self.workflow_source_arc),
            "variant": self.workflow_variant,
            "charge_aura_meshes": self._workflow_selected_aura_meshes(),
            "charge_aura_offsets": (
                self._workflow_current_aura_offsets()
                or self.workflow_saved_aura_offsets
            ),
            "selected_mod": (
                self.workflow_selected_entry["archive_path"]
                if self.workflow_selected_entry is not None else None
            ),
            "built_mod": {
                "template": str(self.workflow_built_template),
                "output": str(self.workflow_built_output),
            } if self.workflow_built_template and self.workflow_built_output else None,
            "built_mods": list(self.workflow_built_mods.values()),
            "texture_overrides": self.workflow_texture_overrides,
            "sound_overrides": list(self.workflow_sound_overrides.values()),
            "mrl_overrides": self.workflow_mrl_overrides,
        }
        state_path = self.workflow_work_dir / "_weaponmod_workflow.json"
        try:
            state_path.write_text(
                json.dumps(state, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as error:
            self.status.set("Gagal menyimpan status proyek.")
            self._append_log(f"Gagal menyimpan status workflow: {error}")
            messagebox.showerror("Gagal menyimpan proyek", str(error), parent=self.root)

    def _workflow_load_state(self) -> None:
        if self.workflow_work_dir is None or self.workflow_source_arc is None:
            return
        state_path = self.workflow_work_dir / "_weaponmod_workflow.json"
        if not state_path.is_file():
            return
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or state.get("schema_version") != 1:
            raise ValueError("File status workflow memiliki format yang tidak didukung.")
        saved_source = Path(str(state.get("source_arc", "")))
        if (
            saved_source.name != self.workflow_source_arc.name
            or state.get("variant") != self.workflow_variant
        ):
            messagebox.showwarning(
                "Status proyek tidak cocok",
                "Status workflow diabaikan karena ARC atau varian berbeda.",
                parent=self.root,
            )
            return
        saved_aura_meshes = state.get("charge_aura_meshes", [])
        if not isinstance(saved_aura_meshes, list) or any(
            not isinstance(name, str) for name in saved_aura_meshes
        ):
            raise ValueError("Daftar mesh charge aura di status workflow tidak valid.")
        self.workflow_saved_aura_meshes = saved_aura_meshes
        saved_aura_offsets = state.get("charge_aura_offsets", {})
        if not isinstance(saved_aura_offsets, dict) or any(
            not isinstance(name, str) or not name for name in saved_aura_offsets
        ):
            raise ValueError("Offset mesh charge aura di status workflow tidak valid.")
        self.workflow_saved_aura_offsets = {
            name: converter._normalize_charge_aura_surface_offset(value, name)
            for name, value in saved_aura_offsets.items()
        }
        self.workflow_built_mods = {}
        mod_entries_by_path = {
            entry["archive_path"]: entry for entry in self.workflow_mod_entries
        }
        saved_built_mods = state.get("built_mods", [])
        if not isinstance(saved_built_mods, list):
            raise ValueError("Daftar MOD hasil build di status workflow tidak valid.")
        for item in saved_built_mods:
            if not isinstance(item, dict):
                continue
            archive_path = item.get("archive_path")
            template_text = item.get("template")
            output_text = item.get("output")
            entry = mod_entries_by_path.get(archive_path)
            if (
                entry is None
                or not isinstance(template_text, str)
                or not isinstance(output_text, str)
            ):
                continue
            template = Path(template_text)
            output = Path(output_text)
            if (
                template.resolve() != Path(entry["full_path"]).resolve()
                or not output.is_file()
            ):
                continue
            self.workflow_built_mods[archive_path] = {
                "archive_path": archive_path,
                "template": str(template.resolve()),
                "output": str(output.resolve()),
            }
        legacy_mod = state.get("built_mod")
        legacy_path = state.get("selected_mod")
        legacy_entry = mod_entries_by_path.get(legacy_path)
        if not self.workflow_built_mods and isinstance(legacy_mod, dict) and legacy_entry:
            legacy_template = Path(str(legacy_mod.get("template", "")))
            legacy_output = Path(str(legacy_mod.get("output", "")))
            if (
                legacy_template.resolve() == Path(legacy_entry["full_path"]).resolve()
                and legacy_output.is_file()
            ):
                self.workflow_built_mods[legacy_path] = {
                    "archive_path": legacy_path,
                    "template": str(legacy_template.resolve()),
                    "output": str(legacy_output.resolve()),
                }
        selected_path = state.get("selected_mod")
        if isinstance(selected_path, str):
            selected_index = next(
                (
                    index for index, entry in enumerate(self.workflow_mod_entries)
                    if entry["archive_path"] == selected_path
                ),
                None,
            )
            if selected_index is not None and self.workflow_mod_combobox is not None:
                self.workflow_mod_var.set(
                    self._workflow_mod_label(self.workflow_mod_entries[selected_index])
                )
                self.workflow_loading_state = True
                try:
                    self._select_workflow_mod()
                finally:
                    self.workflow_loading_state = False

        valid_texture_paths = {
            entry["archive_path"] for entry in self.workflow_texture_entries
        }
        saved_overrides = state.get("texture_overrides", [])
        if not isinstance(saved_overrides, list):
            raise ValueError("Daftar penggantian TEX di status workflow tidak valid.")
        for item in saved_overrides:
            if (
                not isinstance(item, dict)
                or item.get("archive_path") not in valid_texture_paths
                or not isinstance(item.get("output"), str)
                or not Path(item["output"]).is_file()
            ):
                continue
            self.workflow_texture_overrides.append({
                "archive_path": str(item["archive_path"]),
                "image": str(item.get("image", "")),
                "output": str(Path(item["output"]).resolve()),
                "operation": str(item.get("operation", "image")),
            })
            if self.workflow_texture_override_list is not None:
                self.workflow_texture_override_list.insert(
                    "end",
                    f"{item['archive_path']} <= {Path(str(item.get('image', ''))).name}",
                )

        valid_mrl_paths = {entry["archive_path"] for entry in self.workflow_mrl_entries}
        saved_mrl_overrides = state.get("mrl_overrides", [])
        if not isinstance(saved_mrl_overrides, list):
            raise ValueError("Daftar penggantian MRL di status workflow tidak valid.")
        for item in saved_mrl_overrides:
            if (
                not isinstance(item, dict)
                or item.get("archive_path") not in valid_mrl_paths
                or item.get("texture_archive_path")
                not in {override["archive_path"] for override in self.workflow_texture_overrides}
                or not isinstance(item.get("output"), str)
                or not Path(item["output"]).is_file()
            ):
                continue
            self.workflow_mrl_overrides.append({
                "archive_path": str(item["archive_path"]),
                "texture_archive_path": str(item["texture_archive_path"]),
                "output": str(Path(item["output"]).resolve()),
            })
        self._workflow_refresh_mrl_override_list()

        sound_slots_by_name = {
            str(item["entry_name"]): item for item in self.workflow_sound_slots
        }
        saved_sound_overrides = state.get("sound_overrides", [])
        if not isinstance(saved_sound_overrides, list):
            raise ValueError("Daftar penggantian suara di status workflow tidak valid.")
        for item in saved_sound_overrides:
            if not isinstance(item, dict):
                continue
            entry_name = item.get("entry_name")
            audio_file = item.get("audio_file")
            if not isinstance(entry_name, str) or not isinstance(audio_file, str):
                continue
            slot = sound_slots_by_name.get(entry_name)
            source_audio = Path(audio_file)
            if (
                slot is None
                or source_audio.suffix.lower() not in {".wav", ".mp3", ".ogg"}
                or not source_audio.is_file()
            ):
                continue
            source_file = item.get("source_file")
            if not isinstance(source_file, str):
                source_file = audio_file
            converted_audio = self._workflow_converted_sound_path(entry_name)
            if source_audio.resolve() != converted_audio.resolve():
                converted_audio = convert_audio_to_wav(
                    read_replacement_audio(source_audio),
                    converted_audio,
                )
            self.workflow_sound_overrides[entry_name] = {
                "entry_name": entry_name,
                "slot": str(slot["slot"]),
                "audio_file": str(converted_audio),
                "source_file": source_file,
            }
        self._workflow_refresh_sound_override_list()

        self._workflow_refresh_built_mod_list()
        self._workflow_sync_selected_build()
        self._workflow_save_state()

    def _workflow_resolve_manifest_file(
        self,
        work_root: Path,
        relative_text: str,
        expected_suffix: str,
    ) -> tuple[Path, PurePosixPath]:
        normalized = relative_text.replace("\\", "/")
        relative = PurePosixPath(normalized)
        windows_relative = PureWindowsPath(normalized)
        if (
            not relative.parts
            or relative.is_absolute()
            or windows_relative.is_absolute()
            or windows_relative.drive
            or any(part in ("", ".", "..") for part in relative.parts)
            or relative.suffix.lower() != expected_suffix
        ):
            raise ValueError(f"Path file di manifest tidak aman: {relative_text}")
        absolute = (work_root / Path(*relative.parts)).resolve()
        try:
            absolute.relative_to(work_root)
        except ValueError as error:
            raise ValueError(f"File manifest keluar dari folder proyek: {relative_text}") from error
        if not absolute.is_file():
            raise ValueError(f"File manifest tidak ditemukan: {absolute}")
        return absolute, relative

    @staticmethod
    def _workflow_mod_label(entry: dict[str, str]) -> str:
        return f"{entry['file']}  |  {entry['archive_path']}"

    def _select_workflow_mod(self, _event=None) -> None:
        if self.workflow_mod_combobox is None or self.workflow_work_dir is None:
            return
        entry = self.workflow_mod_options.get(self.workflow_mod_var.get())
        if entry is None:
            return
        changed_selection = (
            self.workflow_selected_entry is None
            or self.workflow_selected_entry["archive_path"] != entry["archive_path"]
        )
        self.workflow_selected_entry = entry
        if changed_selection:
            self.workflow_selected_texture = None
            if self.workflow_texture_list is not None:
                self.workflow_texture_list.delete(0, "end")
                selected_directory = entry["archive_path"].rsplit("/", 1)[0]
                for texture in self.workflow_texture_entries:
                    if texture["archive_path"].rsplit("/", 1)[0] == selected_directory:
                        self.workflow_texture_list.insert("end", texture["file"])
            if self.workflow_selected_texture_label is not None:
                self.workflow_selected_texture_label.set(
                    "Pilih TEX dari folder weapon yang sama."
                )
        if self.workflow_selected_label is not None:
            self.workflow_selected_label.set(f"MOD template: {entry['file']}")
        generated = self.workflow_work_dir / "generated"
        archive_parts = PurePosixPath(entry["archive_path"]).parts
        stem = "_".join(archive_parts[-2:])
        self.path_vars["workflow_source_json"].set(
            str(generated / f"{stem}_source.json")
        )
        self._workflow_refresh_aura_meshes()
        self.path_vars["workflow_map_output"].set(
            str(generated / f"{stem}_bone_map.json")
        )
        self._workflow_refresh_bone_mapping()
        self.path_vars["workflow_retarget_json"].set(
            str(generated / f"{stem}_retargeted.json")
        )
        self.path_vars["workflow_built_mod"].set(
            str(generated / f"{stem}_custom.mod")
        )
        self._workflow_sync_selected_build()
        matching_mrl = next(
            (
                item for item in self.workflow_mrl_entries
                if item["archive_path"] == entry["archive_path"]
            ),
            None,
        )
        if matching_mrl is not None:
            self.path_vars["workflow_transparency_mrl_output"].set(
                str(generated / f"{Path(matching_mrl['file']).stem}_transparent.mrl")
            )
        if self.workflow_source_arc is not None and self.workflow_work_dir is not None:
            self.path_vars["workflow_output_arc"].set(
                str(
                    self.workflow_work_dir
                    / "generated"
                    / f"{self.workflow_source_arc.stem}.arc"
                )
            )
        self._workflow_save_state()

    def _workflow_sync_selected_build(self) -> None:
        selected_path = (
            self.workflow_selected_entry["archive_path"]
            if self.workflow_selected_entry is not None else None
        )
        built = self.workflow_built_mods.get(selected_path)
        if built is None:
            self.workflow_built_template = None
            self.workflow_built_output = None
            if self.workflow_selected_entry is not None and self.workflow_work_dir is not None:
                parts = PurePosixPath(
                    self.workflow_selected_entry["archive_path"]
                ).parts
                stem = "_".join(parts[-2:])
                self.path_vars["workflow_built_mod"].set(
                    str(self.workflow_work_dir / "generated" / f"{stem}_custom.mod")
                )
            return
        self.workflow_built_template = Path(built["template"])
        self.workflow_built_output = Path(built["output"])
        self.path_vars["workflow_built_mod"].set(built["output"])

    def _workflow_refresh_built_mod_list(self) -> None:
        if self.workflow_built_mod_list is None:
            return
        self.workflow_built_mod_list.delete(0, "end")
        for item in self.workflow_built_mods.values():
            self.workflow_built_mod_list.insert(
                "end",
                f"{item['archive_path']} <= {Path(item['output']).name}",
            )

    def _workflow_remove_built_mod(self) -> None:
        if self.workflow_built_mod_list is None:
            return
        selection = self.workflow_built_mod_list.curselection()
        if not selection:
            raise ValueError("Pilih MOD pada daftar ekspor yang akan dikeluarkan.")
        archive_paths = list(self.workflow_built_mods)
        archive_path = archive_paths[int(selection[0])]
        del self.workflow_built_mods[archive_path]
        self._workflow_sync_selected_build()
        self._workflow_refresh_built_mod_list()
        self._workflow_save_state()

    def _workflow_require_template(self) -> Path:
        entry = self.workflow_selected_entry
        if entry is None or self.workflow_work_dir is None:
            raise ValueError("Ekstrak ARC, lalu pilih file MOD yang akan diganti.")
        if self._workflow_selected_variant() != self.workflow_variant:
            raise ValueError("Varian berubah; ekstrak dan scan ARC kembali.")
        if (
            self._workflow_selected_arc().resolve() != self.workflow_source_arc
            or self._workflow_project_directory() != self.workflow_work_dir
        ):
            raise ValueError("ARC atau nama project berubah; ekstrak dan scan kembali.")
        if self.workflow_variant not in entry["archive_path"].split("/"):
            raise ValueError("MOD terpilih tidak cocok dengan varian; scan ARC kembali.")
        template = Path(entry["full_path"])
        if not template.is_file():
            raise ValueError(f"MOD template tidak ditemukan: {template}")
        return template

    def _workflow_validate_json_template(
        self,
        json_path: Path,
        label: str,
        template: Path,
    ) -> None:
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{label} tidak memiliki format object JSON.")
        stored_template = Path(str(payload.get("template", "")))
        if stored_template.resolve() != template.resolve():
            raise ValueError(
                f"{label} dibuat memakai MOD template yang berbeda dari pilihan saat ini."
            )

    def _workflow_selected_aura_meshes(self) -> list[str]:
        return [
            name for name, variable in self.workflow_aura_mesh_vars.items()
            if variable.get()
        ]

    def _workflow_current_aura_offsets(self) -> dict[str, float]:
        return {
            name: converter._normalize_charge_aura_surface_offset(
                variable.get(),
                name,
            )
            for name, variable in self.workflow_aura_offset_vars.items()
        }

    def _workflow_selected_aura_offsets(self) -> dict[str, float]:
        selected_meshes = set(self._workflow_selected_aura_meshes())
        return {
            name: offset
            for name, offset in self._workflow_current_aura_offsets().items()
            if name in selected_meshes
        }

    def _workflow_aura_selection_changed(self, _event=None) -> None:
        if self.workflow_loading_state:
            return
        self.workflow_saved_aura_meshes = self._workflow_selected_aura_meshes()
        self._workflow_save_state()

    def _workflow_aura_offset_changed(self, mesh_name: str) -> None:
        if self.workflow_loading_state:
            return
        variable = self.workflow_aura_offset_vars.get(mesh_name)
        if variable is None:
            return
        self.workflow_saved_aura_offsets[mesh_name] = (
            converter._normalize_charge_aura_surface_offset(
                variable.get(),
                mesh_name,
            )
        )
        self._workflow_save_state()

    def _workflow_refresh_aura_meshes(self) -> None:
        container = self.workflow_aura_mesh_container
        if container is None:
            return
        source_text = self.path_vars["workflow_source_json"].get().strip()
        source_path = Path(source_text) if source_text else None
        if source_path is None or not source_path.is_file():
            for child in container.winfo_children():
                child.destroy()
            self.workflow_aura_mesh_vars.clear()
            self.workflow_aura_offset_vars.clear()
            self.workflow_saved_aura_meshes = []
            return

        try:
            payload = json.loads(source_path.read_text(encoding="utf-8"))
            meshes = payload.get("meshes") if isinstance(payload, dict) else None
            if not isinstance(meshes, list):
                raise ValueError("Source JSON tidak memiliki daftar mesh.")
            names = []
            for mesh in meshes:
                if not isinstance(mesh, dict) or not isinstance(mesh.get("name"), str):
                    raise ValueError("Nama mesh pada source JSON tidak valid.")
                names.append(mesh["name"])
            if len(set(names)) != len(names):
                raise ValueError("Source JSON berisi nama mesh yang duplikat.")
        except (OSError, json.JSONDecodeError, ValueError) as error:
            for child in container.winfo_children():
                child.destroy()
            self.workflow_aura_mesh_vars.clear()
            self.workflow_aura_offset_vars.clear()
            self.workflow_saved_aura_meshes = []
            self.status.set("Mesh aura tidak dapat dimuat.")
            self._append_log(f"Gagal membaca mesh untuk charge aura: {error}")
            messagebox.showerror("Gagal membaca source JSON", str(error), parent=self.root)
            return

        selected_names = set(self.workflow_saved_aura_meshes)
        if not selected_names:
            selected_names = set(self._workflow_selected_aura_meshes())
        previous_loading_state = self.workflow_loading_state
        self.workflow_loading_state = True
        try:
            for child in container.winfo_children():
                child.destroy()
            self.workflow_aura_mesh_vars.clear()
            self.workflow_aura_offset_vars.clear()
            for name in names:
                variable = tk.BooleanVar(
                    master=self.root,
                    value=name in selected_names,
                )
                self.workflow_aura_mesh_vars[name] = variable
                offset_variable = tk.DoubleVar(
                    master=self.root,
                    value=converter._normalize_charge_aura_surface_offset(
                        self.workflow_saved_aura_offsets.get(
                            name,
                            converter.CHARGE_AURA_SURFACE_OFFSET,
                        ),
                        name,
                    ),
                )
                self.workflow_aura_offset_vars[name] = offset_variable
                row = ttk.Frame(container)
                row.pack(fill="x")
                ttk.Checkbutton(
                    row,
                    text=name,
                    variable=variable,
                    command=self._workflow_aura_selection_changed,
                ).pack(side="left", anchor="w")
                tk.Scale(
                    row,
                    from_=converter.CHARGE_AURA_SURFACE_OFFSET_MIN,
                    to=converter.CHARGE_AURA_SURFACE_OFFSET_MAX,
                    resolution=converter.CHARGE_AURA_SURFACE_OFFSET_STEP,
                    orient="horizontal",
                    variable=offset_variable,
                    showvalue=True,
                    digits=2,
                    length=180,
                    command=lambda _value, mesh_name=name: (
                        self._workflow_aura_offset_changed(mesh_name)
                    ),
                ).pack(side="right", fill="x", expand=True)
        finally:
            self.workflow_loading_state = previous_loading_state
        self.workflow_saved_aura_meshes = self._workflow_selected_aura_meshes()
        self.workflow_saved_aura_offsets = self._workflow_current_aura_offsets()

    @staticmethod
    def _target_bone_label(index: int, bone: dict[str, object]) -> str:
        parent = bone.get("parent")
        parent_label = "root" if parent is None else str(parent)
        return f"Bone {index} (ID {bone.get('id', index)}, parent {parent_label})"

    def _workflow_refresh_bone_mapping(self) -> None:
        container = self.workflow_bone_mapping_container
        status = self.workflow_bone_mapping_status
        if container is None or status is None:
            return
        for child in container.winfo_children():
            child.destroy()
        self.workflow_bone_mapping_vars.clear()
        self.workflow_bone_mapping_source = []
        self.workflow_target_bone_indices = {}

        source_text = self.path_vars["workflow_source_json"].get().strip()
        source_path = Path(source_text) if source_text else None
        if (
            source_path is None
            or not source_path.is_file()
            or self.workflow_selected_entry is None
        ):
            status.set("Impor model custom untuk menampilkan daftar bone.")
            return

        try:
            template = self._workflow_require_template()
            self._workflow_validate_json_template(source_path, "Source JSON", template)
            payload = json.loads(source_path.read_text(encoding="utf-8"))
            source_skeleton = payload.get("source_skeleton")
            source_bones = (
                source_skeleton.get("bones")
                if isinstance(source_skeleton, dict) else None
            )
            target_skeleton = payload.get("target_skeleton")
            target_bones = (
                target_skeleton.get("bones")
                if isinstance(target_skeleton, dict) else None
            )
            if not isinstance(source_bones, list) or not source_bones:
                raise ValueError("Source JSON tidak memiliki bone sumber.")
            if not isinstance(target_bones, list) or not target_bones:
                raise ValueError("Source JSON tidak memiliki bone target dari MOD.")
            if any(not isinstance(bone, dict) for bone in source_bones + target_bones):
                raise ValueError("Daftar bone pada source JSON tidak valid.")

            target_labels = []
            for index, bone in enumerate(target_bones):
                label = self._target_bone_label(index, bone)
                self.workflow_target_bone_indices[label] = index
                target_labels.append(label)

            saved_mapping: dict[int, int] = {}
            map_text = self.path_vars["workflow_map_output"].get().strip()
            map_path = Path(map_text) if map_text else None
            if map_path is not None and map_path.is_file():
                mapping_payload = json.loads(map_path.read_text(encoding="utf-8"))
                if (
                    isinstance(mapping_payload, dict)
                    and mapping_payload.get("schema_version") == 1
                    and Path(str(mapping_payload.get("source_json", ""))).resolve()
                    == source_path.resolve()
                    and Path(str(mapping_payload.get("target_template", ""))).resolve()
                    == template.resolve()
                    and mapping_payload.get("source_sha256")
                    in (None, self._file_sha256(source_path))
                    and isinstance(mapping_payload.get("mapping"), list)
                ):
                    for entry in mapping_payload["mapping"]:
                        if not isinstance(entry, dict):
                            continue
                        source_index = entry.get("source_index")
                        target_index = entry.get("target_index")
                        if (
                            isinstance(source_index, int)
                            and not isinstance(source_index, bool)
                            and isinstance(target_index, int)
                            and not isinstance(target_index, bool)
                            and 0 <= target_index < len(target_bones)
                        ):
                            saved_mapping[source_index] = target_index

            self.workflow_bone_mapping_source = source_bones
            for bone in source_bones:
                source_index = bone.get("index")
                source_name = bone.get("name")
                if (
                    isinstance(source_index, bool)
                    or not isinstance(source_index, int)
                    or not isinstance(source_name, str)
                ):
                    raise ValueError("Index atau nama bone sumber tidak valid.")
                parent = bone.get("parent")
                parent_label = "root" if parent is None else str(parent)
                row = ttk.Frame(container)
                row.pack(fill="x", pady=2)
                ttk.Label(
                    row,
                    text=f"{source_index}: {source_name} (parent {parent_label})",
                    width=34,
                ).pack(side="left", anchor="w")
                variable = tk.StringVar(master=self.root)
                target_index = saved_mapping.get(source_index)
                if target_index is not None:
                    variable.set(target_labels[target_index])
                else:
                    variable.set("Pilih bone MOD...")
                self.workflow_bone_mapping_vars[source_index] = variable
                combo = ttk.Combobox(
                    row,
                    textvariable=variable,
                    values=["Pilih bone MOD...", *target_labels],
                    state="readonly",
                )
                combo.pack(side="left", fill="x", expand=True)
                combo.bind(
                    "<<ComboboxSelected>>",
                    lambda _event: self.choice_vars["workflow_bone_mode"].set("manual"),
                )
            status.set(
                f"{len(source_bones)} bone sumber; {len(target_bones)} bone asli di MOD. "
                "Pilih bone target untuk setiap bone sumber."
            )
        except (OSError, ValueError, KeyError, TypeError) as error:
            status.set("Daftar bone gagal dimuat.")
            self._append_log(f"Gagal memuat daftar bone: {error}")
            messagebox.showerror("Gagal memuat daftar bone", str(error), parent=self.root)

    def _workflow_save_bone_mapping(self) -> None:
        source = Path(self._required_path("workflow_source_json", "source JSON"))
        template = self._workflow_require_template()
        self._workflow_validate_json_template(source, "Source JSON", template)
        if not self.workflow_bone_mapping_source:
            raise ValueError("Impor model custom sebelum menyimpan mapping bone.")
        mapping = []
        for bone in self.workflow_bone_mapping_source:
            source_index = int(bone["index"])
            source_name = str(bone["name"])
            selected = self.workflow_bone_mapping_vars[source_index].get()
            target_index = self.workflow_target_bone_indices.get(selected)
            if target_index is None:
                raise ValueError(
                    f"Pilih bone MOD untuk bone sumber {source_index}: {source_name}."
                )
            mapping.append({
                "source_index": source_index,
                "source_name": source_name,
                "target_index": target_index,
            })

        output = Path(self._required_path("workflow_map_output", "output mapping bone"))
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "source_json": str(source.resolve()),
                    "target_template": str(template.resolve()),
                    "source_sha256": self._file_sha256(source),
                    "mapping": mapping,
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
        self.path_vars["workflow_bone_map"].set(str(output.resolve()))
        self.choice_vars["workflow_bone_mode"].set("manual")
        if self.workflow_bone_mapping_status is not None:
            self.workflow_bone_mapping_status.set(
                f"Mapping disimpan: {len(mapping)} bone."
            )

    def _workflow_source_exported(self) -> None:
        self._workflow_refresh_aura_meshes()
        self._workflow_refresh_bone_mapping()
        self._workflow_save_state()

    def _workflow_inspect_structure(self) -> None:
        template = self._workflow_require_template()
        info = converter.parse_mod(template.read_bytes())
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Struktur MOD asli - {template.name}")
        dialog.geometry("900x560")
        dialog.minsize(700, 420)
        dialog.transient(self.root)

        content = ttk.Frame(dialog, padding=14)
        content.pack(fill="both", expand=True)
        ttk.Label(
            content,
            text=template.name,
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            content,
            text=(
                f"Bone: {info['bones']}  |  Mesh: {info['meshes']}  |  "
                f"Material: {info['materials']}  |  Vertex: {info['vertices']}  |  "
                f"Index: {info['indices']}"
            ),
            style="Subtitle.TLabel",
        ).pack(anchor="w", pady=(2, 10))

        table_frame = ttk.Frame(content)
        table_frame.pack(fill="both", expand=True)
        columns = ("kind", "index", "bone_id", "parent", "vertices", "details")
        tree = ttk.Treeview(table_frame, columns=columns, show="headings")
        headings = {
            "kind": ("Jenis", 90),
            "index": ("Index", 65),
            "bone_id": ("Bone ID / Material", 135),
            "parent": ("Parent / Group", 125),
            "vertices": ("Vertex", 85),
            "details": ("Detail", 300),
        }
        for column, (heading, width) in headings.items():
            tree.heading(column, text=heading)
            tree.column(column, width=width, minwidth=55, stretch=column == "details")
        vertical = ttk.Scrollbar(
            table_frame,
            orient="vertical",
            command=tree.yview,
        )
        horizontal = ttk.Scrollbar(
            table_frame,
            orient="horizontal",
            command=tree.xview,
        )
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        for index, bone in enumerate(info["bone_table"]):
            parent = bone["parent"]
            tree.insert(
                "",
                "end",
                values=(
                    "Bone",
                    index,
                    bone["id"],
                    "root" if parent is None else parent,
                    "-",
                    f"Flags 0x{int(bone['flags']):04X}; nama bone tidak disimpan di MOD",
                ),
            )
        for mesh in info["mesh_table"]:
            tree.insert(
                "",
                "end",
                values=(
                    "Mesh",
                    mesh["id"],
                    mesh["material"],
                    mesh["group"],
                    mesh["vertex_count"],
                    (
                        f"Index {mesh['index_count']}; format 0x{mesh['format']:08X}; "
                        f"stride {mesh['stride']}; weights {mesh['weights']}; "
                        f"draw mode {mesh['draw_mode']}"
                    ),
                ),
            )
        ttk.Button(content, text="Tutup", command=dialog.destroy).pack(
            anchor="e", pady=(10, 0)
        )
        dialog.deiconify()
        dialog.focus_set()

    def _workflow_open_original_blender(self) -> None:
        template = self._workflow_require_template()
        blender = Path(self._required_path("workflow_blender", "program Blender"))
        if not blender.is_file():
            raise FileNotFoundError(f"Program Blender tidak ditemukan: {blender}")
        if not BLENDER_INSPECTOR.is_file():
            raise FileNotFoundError(
                f"Script inspector Blender tidak ditemukan: {BLENDER_INSPECTOR}"
            )
        if self.workflow_work_dir is None:
            raise ValueError("Folder project tidak tersedia.")

        generated = self.workflow_work_dir / "generated"
        stem = "_".join(
            PurePosixPath(self.workflow_selected_entry["archive_path"]).parts[-2:]
        )
        structure_json = generated / f"{stem}_original_structure.json"
        inspection_blend = generated / f"{stem}_original_structure.blend"
        if inspection_blend.exists() and not messagebox.askyesno(
            "Bangun ulang inspector?",
            "Scene inspector sudah ada. Blender akan membuat ulang file tersebut. "
            "Lanjutkan?",
            parent=self.root,
        ):
            return

        data = template.read_bytes()
        info = converter.parse_mod(data)
        bones = info["bone_table"]
        world_matrices = converter._target_bone_world_matrices(bones)
        material_bindings = self._workflow_original_material_bindings(
            data,
            generated,
            stem,
        )
        payload = {
            "schema_version": 1,
            "template": str(template.resolve()),
            "bones": bones,
            "world_matrices": [matrix.tolist() for matrix in world_matrices],
            "meshes": converter.decode_mod_preview(data),
            "material_bindings": material_bindings,
        }
        generated.mkdir(parents=True, exist_ok=True)
        structure_json.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
        self._submit_command(
            "Siapkan inspector model asli",
            [
                str(blender),
                "--background",
                "--python-exit-code",
                "1",
                "--python",
                str(BLENDER_INSPECTOR),
                "--",
                "--input-json",
                str(structure_json),
                "--output-blend",
                str(inspection_blend),
            ],
            on_success=lambda: self._launch_original_inspection(
                blender,
                inspection_blend,
            ),
        )

    def _workflow_original_material_bindings(
        self,
        mod_data: bytes,
        generated: Path,
        stem: str,
    ) -> list[dict[str, object]]:
        if self.workflow_work_dir is None or self.workflow_selected_entry is None:
            raise ValueError("MOD atau folder project tidak tersedia.")
        mod_path = self.workflow_selected_entry["archive_path"]
        mrl_entry = next(
            (
                entry for entry in self.workflow_mrl_entries
                if entry["archive_path"] == mod_path
            ),
            None,
        )
        if mrl_entry is None:
            self._append_log(
                f"MRL tidak ditemukan untuk {mod_path}; inspector memakai warna fallback."
            )
            return []

        mrl_data = Path(mrl_entry["full_path"]).read_bytes()
        mrl_info = converter.parse_mrl(mrl_data)
        texture_paths = [str(path) for path in mrl_info["texture_paths"]]
        material_map = converter.mod_to_mrl_material_map(mod_data, mrl_data)
        if material_map is None:
            self._append_log(
                f"Material MOD/MRL tidak dapat dipetakan dengan nama untuk {mod_path}; "
                "inspector memakai warna fallback."
            )
            return []
        material_states = converter.read_mrl_material_states(mrl_data)
        manifest_path = self.workflow_work_dir / "_weaponmod_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        texture_files = {}
        for record in manifest.get("entries", []):
            if (
                not isinstance(record, dict)
                or int(record.get("type_hash", -1)) != converter.EXTENSION_TYPES[".tex"]
            ):
                continue
            archive_path = str(record.get("path", "")).replace("\\", "/")
            texture_file, _ = self._workflow_resolve_manifest_file(
                self.workflow_work_dir,
                str(record.get("file", "")),
                ".tex",
            )
            texture_files[archive_path] = texture_file

        material_names = converter.mod_material_names(mod_data)
        if len(material_map) != len(material_names):
            raise ValueError("Jumlah material MOD dan nama material tidak cocok.")
        texture_outputs: dict[int, Path] = {}
        bindings = []
        texture_dir = generated / f"{stem}_original_textures"
        for mod_index, mrl_index in enumerate(material_map):
            state = material_states[mrl_index]
            slot = state.get("albedo_slot")
            if slot is None:
                slot = next(
                    (
                        index + 1
                        for index, path in enumerate(texture_paths)
                        if PurePosixPath(path.replace("\\", "/"))
                        .name.casefold()
                        .endswith("_bm")
                    ),
                    0,
                )
            if isinstance(slot, bool) or not isinstance(slot, int):
                raise ValueError(f"Slot albedo MRL tidak valid pada material {mrl_index}.")
            if slot == 0:
                continue
            if not 1 <= slot <= len(texture_paths):
                raise ValueError(
                    f"Slot albedo {slot} di luar tabel tekstur MRL pada material {mrl_index}."
                )

            archive_texture_path = texture_paths[slot - 1].replace("\\", "/")
            texture_file = texture_files.get(archive_texture_path)
            if texture_file is None:
                raise FileNotFoundError(
                    f"TEX albedo MRL tidak ditemukan di ARC project: "
                    f"{texture_paths[slot - 1]}"
                )
            png_path = texture_outputs.get(slot)
            if png_path is None:
                texture_info = converter.parse_tex(texture_file.read_bytes())
                image = converter.decode_tex_mip(texture_info)
                png_path = texture_dir / f"slot_{slot:02d}.png"
                png_path.parent.mkdir(parents=True, exist_ok=True)
                converter.Image.fromarray(image).save(png_path)
                texture_outputs[slot] = png_path

            bindings.append({
                "material_index": mod_index,
                "mrl_material_index": mrl_index,
                "albedo_slot": slot,
                "name": material_names[mod_index].decode("ascii", "replace"),
                "texture": str(png_path.resolve()),
            })
        return bindings

    def _launch_original_inspection(self, blender: Path, blend_file: Path) -> None:
        environment = os.environ.copy()
        environment["PYTHONUTF8"] = "1"
        try:
            subprocess.Popen(
                [str(blender), str(blend_file)],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as error:
            self.status.set("Gagal membuka inspector Blender.")
            self._append_log(f"Gagal membuka scene inspector: {error}")
            messagebox.showerror("Gagal membuka Blender", str(error), parent=self.root)
            return
        self.status.set("Model asli dan rig dibuka di Blender.")
        self._append_log(f"Scene inspector: {blend_file}")

    def _workflow_export_source(self) -> None:
        template = self._workflow_require_template()
        source_input = Path(self._required_path("workflow_model", "model atau paket ZIP"))
        blender = Path(self._required_path("workflow_blender", "program Blender"))
        output = Path(self._required_path("workflow_source_json", "source JSON"))
        if not blender.is_file():
            raise ValueError(f"Program Blender tidak ditemukan: {blender}")
        overwrite = output.exists()
        if overwrite and not messagebox.askyesno(
            "Ganti source JSON?",
            "Source JSON ini akan dibuat ulang dari model dan material terkini. "
            "Data retarget sebelumnya tidak ikut dipertahankan. Lanjutkan?",
            parent=self.root,
        ):
            return
        if self.workflow_work_dir is None:
            raise ValueError("Folder proyek tidak tersedia; scan ulang ARC.")
        source = self._resolve_source_model(
            source_input,
            self.workflow_work_dir / "source_packages",
        )
        self._submit_command(
            "Impor model custom",
            [
                str(blender),
                "--background",
                "--log-level",
                "0",
                "--python-exit-code",
                "1",
                "--python",
                str(SOURCE_EXPORTER),
                "--",
                "--source",
                str(source),
                "--template",
                str(template),
                "--output",
                str(output),
                *(["--force"] if overwrite else []),
            ],
            on_success=self._workflow_source_exported,
        )

    def _resolve_source_model(self, source_input: Path, package_root: Path) -> Path:
        if not source_input.is_file():
            raise ValueError(f"File model atau ZIP tidak ditemukan: {source_input}")
        extension = source_input.suffix.lower()
        if extension == ".zip":
            model = extract_model_package(source_input, package_root)
            self._append_log(f"Paket ZIP diekstrak; model sumber: {model}")
            return model
        if extension not in MODEL_SUFFIXES:
            raise ValueError(
                "File sumber harus BLEND, FBX, PMX, GLB/GLTF, OBJ, DAE, STL, PLY, "
                "atau ZIP berisi satu model."
            )
        return source_input

    def _workflow_make_map(self) -> None:
        template = self._workflow_require_template()
        source = Path(self._required_path("workflow_source_json", "source JSON"))
        self._workflow_validate_json_template(source, "Source JSON", template)
        output = self._required_path("workflow_map_output", "file output bone map")
        self._submit(
            "Buat template bone map",
            "retarget-map-template",
            str(source),
            output,
            on_success=self._workflow_map_created,
        )

    def _workflow_map_created(self) -> None:
        self.path_vars["workflow_bone_map"].set(
            self.path_vars["workflow_map_output"].get()
        )

    @staticmethod
    def _file_sha256(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def _workflow_texture_options(self) -> tuple[str, int | None]:
        compression = self.choice_vars["workflow_texture_compression"].get()
        raw_max_size = self.choice_vars["workflow_texture_max_size"].get()
        max_size = None if raw_max_size == "keep" else int(raw_max_size)
        return compression, max_size

    def _confirm_texture_options(self, image_paths: list[Path]) -> bool:
        compression, max_size = self._workflow_texture_options()
        images = []
        alpha_images = []
        for path in sorted({item.resolve() for item in image_paths}):
            if not path.is_file():
                raise FileNotFoundError(f"Gambar tekstur tidak ditemukan: {path}")
            with converter.Image.open(path) as image:
                width, height = image.size
                if max_size is not None and max(width, height) > max_size:
                    scale = max_size / max(width, height)
                    target = (
                        max(1, int(round(width * scale))),
                        max(1, int(round(height * scale))),
                    )
                    images.append(
                        f"{path.name}: {width}x{height} -> {target[0]}x{target[1]}"
                    )
                if compression == "bc1" and image.convert("RGBA").getchannel("A").getextrema()[0] < 255:
                    alpha_images.append(path.name)
        if images:
            more = len(images) - 6
            details = "\n".join(images[:6])
            if more > 0:
                details += f"\n... dan {more} gambar lainnya"
            if not messagebox.askyesno(
                "Konfirmasi resize tekstur",
                "Gambar berikut akan diperkecil sebelum encode. Rasio aspek tetap dijaga:\n\n"
                f"{details}\n\nLanjutkan?",
                parent=self.root,
            ):
                return False
        if alpha_images:
            details = ", ".join(alpha_images[:6])
            if len(alpha_images) > 6:
                details += f", dan {len(alpha_images) - 6} gambar lainnya"
            if not messagebox.askyesno(
                "Konfirmasi kompresi BC1",
                "BC1 mengurangi alpha menjadi transparansi 1-bit dan dapat mengubah tepi "
                f"transparan pada: {details}\n\nLanjutkan?",
                parent=self.root,
            ):
                return False
        return True

    def _workflow_blender_preview(self) -> None:
        template = self._workflow_require_template()
        blender = Path(self._required_path("workflow_blender", "program Blender"))
        retargeted = Path(self._required_path("workflow_retarget_json", "retarget JSON"))
        self._workflow_validate_json_template(retargeted, "Retarget JSON", template)
        if not blender.is_file():
            raise FileNotFoundError(f"Program Blender tidak ditemukan: {blender}")
        if not BLENDER_PREVIEW.is_file():
            raise FileNotFoundError(f"Script preview Blender tidak ditemukan: {BLENDER_PREVIEW}")
        preview_blend = retargeted.with_name(retargeted.stem + "_preview.blend")
        reference_json = retargeted.with_name(retargeted.stem + "_reference.json")
        placement_json = retargeted.with_name(retargeted.stem + "_placement.json")
        if preview_blend.exists() and not messagebox.askyesno(
            "Bangun ulang preview?",
            "File preview sudah ada. Scene Blender akan dibuat ulang. Ekspor penyesuaian "
            "dari Blender terlebih dahulu jika ada perubahan yang belum disimpan.",
            parent=self.root,
        ):
            return

        input_json = retargeted
        if placement_json.is_file():
            previous = json.loads(placement_json.read_text(encoding="utf-8"))
            preview_info = previous.get("blender_preview", {})
            if (
                Path(str(preview_info.get("source_retargeted_json", ""))).resolve()
                == retargeted.resolve()
                and preview_info.get("source_sha256") == self._file_sha256(retargeted)
            ):
                input_json = placement_json
            else:
                messagebox.showwarning(
                    "Preview lama",
                    "Penyesuaian tersimpan berasal dari retarget JSON yang berbeda atau sudah "
                    "kedaluwarsa. Preview akan dimulai dari hasil retarget terbaru.",
                    parent=self.root,
                )

        self._submit(
            "Siapkan geometri referensi Blender",
            "mod-preview-json",
            str(template),
            str(reference_json),
            "--force",
            on_success=lambda: self._launch_blender_preview(
                blender,
                reference_json,
                input_json,
                retargeted,
                preview_blend,
                placement_json,
            ),
        )

    def _launch_blender_preview(
        self,
        blender: Path,
        reference_json: Path,
        input_json: Path,
        source_json: Path,
        output_blend: Path,
        adjusted_json: Path,
    ) -> None:
        command = [
            str(blender),
            "--python-exit-code",
            "1",
            "--python",
            str(BLENDER_PREVIEW),
            "--",
            "--reference-json",
            str(reference_json),
            "--input-json",
            str(input_json),
            "--source-json",
            str(source_json),
            "--output-blend",
            str(output_blend),
            "--adjusted-json",
            str(adjusted_json),
            "--layout",
            self.choice_vars["workflow_preview_layout"].get(),
        ]
        environment = os.environ.copy()
        environment["PYTHONUTF8"] = "1"
        try:
            subprocess.Popen(
                command,
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                env=environment,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as error:
            self.status.set("Gagal membuka Blender preview.")
            self._append_log(f"Gagal memulai Blender preview: {error}")
            messagebox.showerror("Gagal membuka Blender", str(error), parent=self.root)
            return
        self.status.set("Preview Blender dibuka.")
        self._append_log(f"Scene preview: {output_blend}")

    def _workflow_retarget(self) -> None:
        template = self._workflow_require_template()
        source = Path(self._required_path("workflow_source_json", "source JSON"))
        self._workflow_validate_json_template(source, "Source JSON", template)
        output = Path(self._required_path("workflow_retarget_json", "retarget JSON"))
        overwrite = output.exists()
        if overwrite and not messagebox.askyesno(
            "Ganti retarget JSON?",
            "Retarget JSON akan dibuat ulang dari source JSON terbaru. Penyesuaian "
            "posisi Blender yang tersimpan mungkin perlu diekspor ulang. Lanjutkan?",
            parent=self.root,
        ):
            return
        bone_mode = self.choice_vars["workflow_bone_mode"].get()
        if bone_mode == "manual":
            self._workflow_save_bone_mapping()
        scale_mode = self.choice_vars["workflow_scale_mode"].get()
        arguments = [
            "mod-retarget-json",
            str(source),
            str(output),
            "--bone-mode",
            bone_mode,
            "--scale-mode",
            scale_mode,
        ]
        if overwrite:
            arguments.append("--force")
        if bone_mode == "manual":
            arguments.extend([
                "--bone-map",
                self._required_path("workflow_bone_map", "file bone map"),
            ])
        if scale_mode == "factor":
            try:
                scale_factor = float(
                    self.text_vars["workflow_scale_factor"].get().strip()
                )
            except ValueError as error:
                raise ValueError("Faktor skala harus berupa angka.") from error
            arguments.extend(["--scale-factor", str(scale_factor)])
        self._submit("Retarget model ke MOD", *arguments)

    def _workflow_build_mod(self) -> None:
        template = self._workflow_require_template()
        source = Path(self._required_path("workflow_retarget_json", "retarget JSON"))
        self._workflow_validate_json_template(source, "Retarget JSON", template)
        placement_json = source.with_name(source.stem + "_placement.json")
        if placement_json.is_file():
            placement = json.loads(placement_json.read_text(encoding="utf-8"))
            preview_info = placement.get("blender_preview", {})
            if (
                Path(str(preview_info.get("source_retargeted_json", ""))).resolve()
                != source.resolve()
                or preview_info.get("source_sha256") != self._file_sha256(source)
            ):
                raise ValueError(
                    "Penyesuaian Blender tidak cocok dengan retarget JSON saat ini. "
                    "Buka preview terbaru dan ekspor posisi lagi."
                )
            source = placement_json
            self._workflow_validate_json_template(source, "Blender placement", template)
            self._append_log(f"Build memakai transform Blender: {placement_json}")
        source_payload = json.loads(source.read_text(encoding="utf-8"))
        source_images = [
            Path(str(image))
            for mesh in source_payload.get("meshes", [])
            for image in mesh.get("material_textures", [])
            if image
        ]
        if not self._confirm_texture_options(source_images):
            return
        texture_binding = self.choice_vars["workflow_texture_binding"].get()
        if texture_binding == "reuse" and not messagebox.askyesno(
            "Ganti TEX albedo template",
            "Mode reuse mengganti TEX pada path MRL yang sudah ada dan dapat "
            "mengalihkan selector albedo ke slot bawaan yang aman. Path yang sama "
            "mungkin dipakai oleh material atau MRL lain. Lanjutkan?",
            parent=self.root,
        ):
            return
        output = Path(self._required_path("workflow_built_mod", "MOD custom"))
        if output.suffix.lower() != ".mod":
            raise ValueError("MOD custom harus menggunakan ekstensi .mod.")
        if output.resolve() == template.resolve():
            raise ValueError("MOD custom tidak boleh menimpa MOD template asli.")
        if self.workflow_selected_entry is None:
            raise ValueError("Pilih MOD template sebelum membangun model.")
        matching_mrl = next(
            (
                item for item in self.workflow_mrl_entries
                if item["archive_path"] == self.workflow_selected_entry["archive_path"]
            ),
            None,
        )
        if matching_mrl is None:
            raise ValueError("MRL yang cocok dengan MOD terpilih tidak ditemukan.")
        mrl_template = Path(matching_mrl["full_path"])
        pending_mrl = next(
            (
                item for item in self.workflow_mrl_overrides
                if item["archive_path"] == matching_mrl["archive_path"]
            ),
            None,
        )
        if pending_mrl is not None:
            mrl_template = Path(pending_mrl["output"])
        archive_prefix = PurePosixPath(
            self.workflow_selected_entry["archive_path"]
        ).parent.as_posix()
        mrl_output = output.with_name(output.stem + "_custom.mrl")
        assets_manifest = output.with_suffix(".assets.json")
        overwrite_build = self.force_vars["workflow_build"].get()
        existing_outputs = [
            path for path in (output, mrl_output, assets_manifest)
            if path.exists()
        ]
        if existing_outputs and not overwrite_build:
            raise FileExistsError(
                "Hasil build sebelumnya sudah ada. Centang 'Timpa output yang sudah ada' "
                "jika ingin membangunnya ulang."
            )
        if existing_outputs and not messagebox.askyesno(
            "Timpa hasil build?",
            "File hasil build berikut akan ditimpa:\n\n"
            + "\n".join(str(path) for path in existing_outputs)
            + "\n\nTEX generated yang sama juga dapat ditimpa.",
            parent=self.root,
        ):
            return
        arguments = [
            "mod-build-from-json",
            str(source),
            str(output),
            "--mrl-template",
            str(mrl_template),
            "--mrl-output",
            str(mrl_output),
            "--archive-mrl-path",
            matching_mrl["archive_path"],
            "--archive-texture-prefix",
            archive_prefix,
            "--assets-manifest",
            str(assets_manifest),
            "--texture-compression",
            self.choice_vars["workflow_texture_compression"].get(),
            "--texture-binding",
            texture_binding,
        ]
        aura_meshes = self._workflow_selected_aura_meshes()
        aura_offsets = self._workflow_selected_aura_offsets()
        for mesh_name in aura_meshes:
            arguments.extend(["--aura-mesh", mesh_name])
            arguments.extend([
                "--aura-mesh-offset",
                f"{mesh_name}={aura_offsets[mesh_name]:g}",
            ])
        if aura_meshes:
            self._append_log(
                "Charge aura overlay pada mesh: "
                + ", ".join(
                    f"{name} (offset {aura_offsets[name]:g})"
                    for name in aura_meshes
                )
            )
        if texture_binding == "reuse":
            arguments.extend(["--mask-mode", "keep"])
        if overwrite_build:
            arguments.append("--force")
        max_size = self.choice_vars["workflow_texture_max_size"].get()
        if max_size != "keep":
            arguments.extend(["--texture-max-size", max_size])
        self._submit(
            "Bangun MOD custom",
            *arguments,
            on_success=lambda: self._workflow_mod_built(template, output, absorb_mrl=True),
        )

    def _workflow_disable_selected_mod(self) -> None:
        template = self._workflow_require_template()
        output = Path(self._required_path("workflow_built_mod", "MOD output"))
        if output.suffix.lower() != ".mod":
            raise ValueError("MOD output harus menggunakan ekstensi .mod.")
        if output.resolve() == template.resolve():
            raise ValueError("File output tidak boleh menimpa MOD asli.")
        if output.exists():
            raise ValueError(f"File MOD output sudah ada; pilih nama baru: {output}")
        self._submit(
            "Hilangkan geometri MOD",
            "mod-disable-meshes",
            str(template),
            str(output),
            on_success=lambda: self._workflow_mod_built(template, output),
        )

    def _workflow_mod_built(
        self,
        template: Path,
        output: Path,
        absorb_mrl: bool = False,
    ) -> None:
        if self.workflow_selected_entry is None:
            raise ValueError("Pilih MOD sebelum menyimpan hasil build ke daftar ekspor.")
        archive_path = self.workflow_selected_entry["archive_path"]
        self.workflow_built_template = template.resolve()
        self.workflow_built_output = output.resolve()
        self.workflow_built_mods[archive_path] = {
            "archive_path": archive_path,
            "template": str(template.resolve()),
            "output": str(output.resolve()),
        }
        if absorb_mrl and self.workflow_selected_entry is not None:
            selected_path = self.workflow_selected_entry["archive_path"]
            self.workflow_mrl_overrides = [
                item for item in self.workflow_mrl_overrides
                if item["archive_path"] != selected_path
            ]
            self._workflow_refresh_mrl_override_list()
        self._workflow_refresh_built_mod_list()
        self._workflow_save_state()

    def _select_workflow_texture(self, _event=None) -> None:
        if self.workflow_texture_list is None:
            return
        selection = self.workflow_texture_list.curselection()
        if not selection:
            return
        selected_file = self.workflow_texture_list.get(selection[0])
        self.workflow_selected_texture = next(
            (
                entry for entry in self.workflow_texture_entries
                if entry["file"] == selected_file
                and self.workflow_selected_entry is not None
                and entry["archive_path"].rsplit("/", 1)[0]
                == self.workflow_selected_entry["archive_path"].rsplit("/", 1)[0]
            ),
            None,
        )
        if self.workflow_selected_texture is None:
            raise ValueError("TEX terpilih tidak cocok dengan MOD yang sedang dipilih.")
        if self.workflow_selected_texture_label is not None:
            self.workflow_selected_texture_label.set(
                f"TEX template: {self.workflow_selected_texture['file']}"
            )
        if self.workflow_work_dir is not None:
            stem = Path(self.workflow_selected_texture["file"]).stem
            output = self.workflow_work_dir / "generated" / f"{stem}_custom.tex"
            self.path_vars["workflow_texture_output"].set(str(output))
            self.path_vars["workflow_transparency_texture_output"].set(
                str(self.workflow_work_dir / "generated" / f"{stem}_transparent.tex")
            )
            self.path_vars["workflow_texture_preview"].set(
                str(self.workflow_work_dir / "generated" / f"{stem}_preview.png")
            )

    def _workflow_preview_texture(self) -> None:
        if self.workflow_selected_texture is None:
            raise ValueError("Pilih TEX target untuk preview.")
        template = Path(self.workflow_selected_texture["full_path"])
        output = Path(self._required_path("workflow_texture_preview", "preview PNG"))
        if not template.is_file():
            raise ValueError(f"TEX template tidak ditemukan: {template}")
        if output.suffix.lower() != ".png":
            raise ValueError("File preview harus menggunakan ekstensi .png.")
        if output.exists():
            raise ValueError(f"File preview sudah ada; pilih nama baru: {output}")
        self._submit(
            "Ekspor preview TEX",
            "tex-to-png",
            str(template),
            str(output),
        )

    def _workflow_encode_texture(self) -> None:
        if self.workflow_selected_entry is None or self.workflow_selected_texture is None:
            raise ValueError("Pilih MOD dan TEX target terlebih dahulu.")
        image = Path(self._required_path("workflow_texture_image", "gambar tekstur"))
        output = Path(self._required_path("workflow_texture_output", "TEX output"))
        template = Path(self.workflow_selected_texture["full_path"])
        entry_path = self.workflow_selected_texture["archive_path"]
        if not image.is_file():
            raise ValueError(f"File gambar tidak ditemukan: {image}")
        if not template.is_file():
            raise ValueError(f"TEX template tidak ditemukan: {template}")
        if image.suffix.lower() not in (".png", ".tga", ".jpg", ".jpeg", ".bmp"):
            raise ValueError("Gambar tekstur harus PNG, TGA, JPG, JPEG, atau BMP.")
        if output.suffix.lower() != ".tex":
            raise ValueError("Output texture harus menggunakan ekstensi .tex.")
        if output.resolve() == template.resolve():
            raise ValueError("TEX output tidak boleh menimpa TEX template asli.")
        if output.exists():
            raise ValueError(f"File TEX output sudah ada; pilih nama baru: {output}")
        if any(item["archive_path"] == entry_path for item in self.workflow_texture_overrides):
            raise ValueError(
                "TEX ini sudah ada di antrean. Hapus penggantian lama terlebih dahulu."
            )
        if not self._confirm_texture_options([image]):
            return
        compression, max_size = self._workflow_texture_options()
        arguments = [
            "png-to-tex",
            str(image),
            str(output),
            "--template",
            str(template),
            "--compression",
            compression,
        ]
        if max_size is not None:
            arguments.extend(["--max-dimension", str(max_size)])
        self._submit(
            "Encode TEX custom",
            *arguments,
            on_success=lambda: self._workflow_texture_encoded(
                entry_path,
                image,
                output,
            ),
        )

    def _workflow_texture_encoded(
        self,
        entry_path: str,
        image: Path,
        output: Path,
    ) -> None:
        self.workflow_texture_overrides.append({
            "archive_path": entry_path,
            "image": str(image.resolve()),
            "output": str(output.resolve()),
            "operation": "image",
        })
        if self.workflow_texture_override_list is not None:
            self.workflow_texture_override_list.insert(
                "end",
                f"{entry_path} <= {image.name}",
            )
        self._workflow_save_state()

    def _workflow_remove_texture_override(self) -> None:
        if self.workflow_texture_override_list is None:
            return
        selection = self.workflow_texture_override_list.curselection()
        if not selection:
            raise ValueError("Pilih penggantian TEX yang akan dihapus dari antrean.")
        index = int(selection[0])
        removed = self.workflow_texture_overrides.pop(index)
        self.workflow_texture_override_list.delete(index)
        self.workflow_mrl_overrides = [
            item for item in self.workflow_mrl_overrides
            if item["texture_archive_path"] != removed["archive_path"]
        ]
        self._workflow_refresh_mrl_override_list()
        self._workflow_save_state()

    @staticmethod
    def _normalize_archive_path(path: str) -> str:
        return path.replace("\\", "/").strip("/").casefold()

    def _workflow_refresh_mrl_override_list(self) -> None:
        if self.workflow_mrl_override_list is None:
            return
        self.workflow_mrl_override_list.delete(0, "end")
        for item in self.workflow_mrl_overrides:
            self.workflow_mrl_override_list.insert(
                "end",
                f"{item['archive_path']} <= {Path(item['output']).name}",
            )

    def _workflow_make_transparent(self) -> None:
        self._workflow_require_template()
        if self.workflow_selected_entry is None or self.workflow_selected_texture is None:
            raise ValueError("Pilih MOD dan TEX albedo/base yang akan dibuat transparan.")
        selected_mrl = next(
            (
                item for item in self.workflow_mrl_entries
                if item["archive_path"] == self.workflow_selected_entry["archive_path"]
            ),
            None,
        )
        if selected_mrl is None:
            raise ValueError("MRL yang cocok dengan MOD terpilih tidak ditemukan.")
        mrl_source_path = Path(selected_mrl["full_path"])
        queued_mrl = next(
            (
                item for item in self.workflow_mrl_overrides
                if item["archive_path"] == selected_mrl["archive_path"]
            ),
            None,
        )
        if queued_mrl is not None:
            mrl_source_path = Path(queued_mrl["output"])
        elif self.workflow_built_output is not None:
            assets_manifest = self.workflow_built_output.with_suffix(".assets.json")
            if assets_manifest.is_file():
                assets = json.loads(assets_manifest.read_text(encoding="utf-8"))
                if assets.get("archive_mrl_path") == selected_mrl["archive_path"]:
                    mrl_source_path = Path(str(assets.get("mrl_output", "")))

        try:
            opacity = float(self.text_vars["workflow_opacity"].get().strip())
        except ValueError as error:
            raise ValueError("Opasitas akhir harus berupa angka 1 sampai 99.") from error
        if not 1 <= opacity <= 99:
            raise ValueError("Opasitas akhir harus di antara 1 dan 99 persen.")

        texture_path = self.workflow_selected_texture["archive_path"]
        normalized_texture = self._normalize_archive_path(texture_path)
        if not mrl_source_path.is_file():
            raise FileNotFoundError(f"MRL untuk workflow tidak ditemukan: {mrl_source_path}")
        mrl_payload = mrl_source_path.read_bytes()
        mrl_info = converter.parse_mrl(mrl_payload)
        converter.make_mrl_transparent(mrl_payload)
        normalized_mrl_textures = {
            self._normalize_archive_path(path)
            for path in mrl_info["texture_paths"]
        }
        if normalized_texture not in normalized_mrl_textures:
            raise ValueError(
                "MRL MOD terpilih tidak merujuk TEX ini. Pilih TEX yang digunakan "
                "oleh material tersebut."
            )

        source_texture = Path(self.workflow_selected_texture["full_path"])
        existing_texture_override = next(
            (
                item for item in self.workflow_texture_overrides
                if item["archive_path"] == texture_path
            ),
            None,
        )
        if existing_texture_override is not None:
            if existing_texture_override.get("operation") == "opacity":
                raise ValueError(
                    "TEX ini sudah diproses transparansi. Hapus override tersebut "
                    "sebelum menerapkan opacity baru."
                )
            source_texture = Path(existing_texture_override["output"])
        if not source_texture.is_file():
            raise ValueError(f"TEX sumber transparansi tidak ditemukan: {source_texture}")
        source_info = converter.parse_tex(source_texture.read_bytes())
        if int(source_info["format"]) not in (0x07, 0x17):
            raise ValueError(
                "TEX terpilih bukan RGBA8 atau BC3 sehingga tidak mendukung opasitas halus."
            )

        shared_mrls = []
        unreadable_mrls = []
        for candidate in self.workflow_mrl_entries:
            if candidate["archive_path"] == selected_mrl["archive_path"]:
                continue
            try:
                candidate_info = converter.parse_mrl(
                    Path(candidate["full_path"]).read_bytes()
                )
            except (OSError, UnicodeError, ValueError) as error:
                unreadable_mrls.append(f"{candidate['archive_path']}: {error}")
                continue
            if normalized_texture in {
                self._normalize_archive_path(path)
                for path in candidate_info["texture_paths"]
            }:
                shared_mrls.append(candidate["archive_path"])

        if shared_mrls or unreadable_mrls:
            warning = []
            if shared_mrls:
                warning.append(
                    "TEX ini juga dirujuk MRL lain:\n"
                    + "\n".join(shared_mrls[:8])
                )
            if unreadable_mrls:
                warning.append(
                    "Sebagian MRL tidak dapat diperiksa untuk penggunaan bersama:\n"
                    + "\n".join(unreadable_mrls[:5])
                )
            warning.append(
                "Lanjutkan? TEX bersama dapat mengubah tampilan material lain."
            )
            if not messagebox.askyesno(
                "Periksa penggunaan TEX bersama",
                "\n\n".join(warning),
                parent=self.root,
            ):
                return

        texture_output = Path(
            self._required_path(
                "workflow_transparency_texture_output",
                "TEX transparan",
            )
        )
        mrl_output = Path(
            self._required_path(
                "workflow_transparency_mrl_output",
                "MRL transparan",
            )
        )
        if texture_output.suffix.lower() != ".tex":
            raise ValueError("Output transparansi harus menggunakan ekstensi .tex.")
        if mrl_output.suffix.lower() != ".mrl":
            raise ValueError("Output material transparan harus menggunakan ekstensi .mrl.")
        if texture_output.resolve() in (
            Path(self.workflow_selected_texture["full_path"]).resolve(),
            source_texture.resolve(),
        ):
            raise ValueError("TEX transparan harus disimpan sebagai file baru.")
        if mrl_output.resolve() == mrl_source_path.resolve():
            raise ValueError("MRL transparan tidak boleh menimpa MRL sumber.")
        if texture_output.exists():
            raise ValueError(f"File TEX transparan sudah ada: {texture_output}")
        existing_mrl_override = next(
            (
                item for item in self.workflow_mrl_overrides
                if item["archive_path"] == selected_mrl["archive_path"]
            ),
            None,
        )
        overwrite_mrl = (
            existing_mrl_override is not None
            and Path(existing_mrl_override["output"]).resolve() == mrl_output.resolve()
        )
        if mrl_output.exists() and not overwrite_mrl:
            raise ValueError(f"File MRL transparan sudah ada: {mrl_output}")

        self._submit(
            "Atur alpha TEX",
            "tex-set-opacity",
            str(source_texture),
            str(texture_output),
            "--opacity",
            str(opacity),
            on_success=lambda: self._workflow_transparency_texture_built(
                texture_path,
                source_texture,
                texture_output,
                selected_mrl,
                mrl_source_path,
                mrl_output,
                overwrite_mrl,
            ),
        )

    def _workflow_transparency_texture_built(
        self,
        texture_path: str,
        source_texture: Path,
        texture_output: Path,
        mrl_entry: dict[str, str],
        mrl_source_path: Path,
        mrl_output: Path,
        overwrite_mrl: bool,
    ) -> None:
        arguments = [
            "mrl-make-transparent",
            str(mrl_source_path),
            str(mrl_output),
        ]
        if overwrite_mrl:
            arguments.append("--force")
        self._submit(
            "Atur blending dan refleksi MRL",
            *arguments,
            on_success=lambda: self._workflow_transparency_queued(
                texture_path,
                source_texture,
                texture_output,
                mrl_entry["archive_path"],
                mrl_output,
            ),
        )

    def _workflow_transparency_queued(
        self,
        texture_path: str,
        source_texture: Path,
        texture_output: Path,
        mrl_path: str,
        mrl_output: Path,
    ) -> None:
        texture_override = {
            "archive_path": texture_path,
            "image": str(source_texture.resolve()),
            "output": str(texture_output.resolve()),
            "operation": "opacity",
        }
        current_texture = next(
            (
                index for index, item in enumerate(self.workflow_texture_overrides)
                if item["archive_path"] == texture_path
            ),
            None,
        )
        if current_texture is None:
            self.workflow_texture_overrides.append(texture_override)
        else:
            self.workflow_texture_overrides[current_texture] = texture_override
            if self.workflow_texture_override_list is not None:
                self.workflow_texture_override_list.delete(current_texture)
                self.workflow_texture_override_list.insert(
                    current_texture,
                    f"{texture_path} <= opacity ({Path(source_texture).name})",
                )
        if current_texture is None and self.workflow_texture_override_list is not None:
            self.workflow_texture_override_list.insert(
                "end",
                f"{texture_path} <= opacity ({Path(source_texture).name})",
            )

        self.workflow_mrl_overrides = [
            item for item in self.workflow_mrl_overrides
            if item["archive_path"] != mrl_path
        ]
        self.workflow_mrl_overrides.append({
            "archive_path": mrl_path,
            "texture_archive_path": texture_path,
            "output": str(mrl_output.resolve()),
        })
        self._workflow_refresh_mrl_override_list()
        self._workflow_save_state()

    def _workflow_pack_arc(self) -> None:
        if self.workflow_source_arc is None or self.workflow_work_dir is None:
            raise ValueError("Informasi ARC proyek tidak tersedia; ekstrak ulang ARC.")
        if self._workflow_selected_variant() != self.workflow_variant:
            raise ValueError("Tipe senjata berubah; scan ulang project.")
        if (
            self._workflow_selected_arc().resolve() != self.workflow_source_arc
            or self._workflow_project_directory() != self.workflow_work_dir
        ):
            raise ValueError("ARC atau nama project berubah; scan project kembali.")
        output = (
            self.workflow_work_dir
            / "generated"
            / f"{self.workflow_source_arc.stem}.arc"
        )
        self.path_vars["workflow_output_arc"].set(str(output))
        entries_by_path = {
            entry["archive_path"]: entry for entry in self.workflow_mod_entries
        }
        replacements: dict[tuple[str, str], tuple[str, str]] = {}
        additions: dict[tuple[str, str], tuple[str, str]] = {}
        built_assets: list[dict] = []
        atlas_builds: list[tuple[str, Path, Path]] = []

        def queue_payload(
            target: dict[tuple[str, str], tuple[str, str]],
            archive_path: str,
            file_path: str,
        ) -> None:
            file = Path(file_path)
            if not file.is_file():
                raise ValueError(f"File pengganti tidak ditemukan: {file}")
            key = (self._normalize_archive_path(archive_path), file.suffix.lower())
            existing = target.get(key)
            if existing is not None:
                if Path(existing[1]).read_bytes() != file.read_bytes():
                    raise ValueError(
                        f"Beberapa MOD menghasilkan aset berbeda untuk entry bersama "
                        f"{archive_path}; gunakan TEX/MRL terpisah atau sisakan satu "
                        "penggantian."
                    )
                return
            target[key] = (archive_path, str(file.resolve()))

        for archive_path, built in self.workflow_built_mods.items():
            entry = entries_by_path.get(archive_path)
            template = Path(built["template"])
            replacement = Path(built["output"])
            if (
                entry is None
                or template.resolve() != Path(entry["full_path"]).resolve()
            ):
                raise ValueError(
                    f"Template MOD untuk hasil build {archive_path} tidak cocok "
                    "dengan proyek ini; scan ulang atau build kembali."
                )
            if not replacement.is_file():
                raise ValueError(f"MOD custom tidak ditemukan: {replacement}")
            queue_payload(replacements, archive_path, str(replacement))
            assets_path = replacement.with_suffix(".assets.json")
            if not assets_path.is_file():
                continue
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            if (
                not isinstance(assets, dict)
                or assets.get("schema_version") != 1
                or assets.get("archive_mrl_path") != archive_path
                or not isinstance(assets.get("added_textures"), list)
                or not isinstance(assets.get("replaced_textures", []), list)
                or not isinstance(assets.get("mrl_output"), str)
                or not Path(assets["mrl_output"]).is_file()
            ):
                raise ValueError(
                    f"Daftar aset TEX/MRL hasil build tidak cocok: {assets_path}"
                )
            built_assets.append(assets)
            if isinstance(assets.get("material_plan"), list):
                atlas_builds.append((archive_path, replacement, assets_path))
            else:
                for replaced_texture in assets.get("replaced_textures", []):
                    if (
                        not isinstance(replaced_texture, dict)
                        or not isinstance(replaced_texture.get("archive_path"), str)
                        or not isinstance(replaced_texture.get("file"), str)
                    ):
                        raise ValueError("Entry TEX pengganti hasil build tidak valid.")
                    queue_payload(
                        replacements,
                        replaced_texture["archive_path"],
                        replaced_texture["file"],
                    )

        if (
            not self.workflow_built_mods
            and not self.workflow_texture_overrides
            and not self.workflow_mrl_overrides
            and not self.workflow_sound_overrides
        ):
            raise ValueError(
                "Bangun/nonaktifkan MOD atau antrekan penggantian TEX/MRL/suara sebelum ekspor."
            )
        for texture in self.workflow_texture_overrides:
            if not Path(texture["output"]).is_file():
                raise ValueError(f"TEX hasil encode tidak ditemukan: {texture['output']}")
        for material in self.workflow_mrl_overrides:
            if not Path(material["output"]).is_file():
                raise ValueError(f"MRL hasil transparansi tidak ditemukan: {material['output']}")

        sound_output = None
        if self.workflow_sound_overrides:
            if (
                self.workflow_sound_archive_path is None
                or not self.workflow_sound_archive_path.is_file()
                or not VOICE_TOOL.is_file()
            ):
                raise ValueError("Sound ARC sumber atau tool penggantian suara tidak ditemukan.")
            sound_slots_by_name = {
                str(item["entry_name"]): item for item in self.workflow_sound_slots
            }
            for entry_name, replacement in self.workflow_sound_overrides.items():
                slot = sound_slots_by_name.get(entry_name)
                audio_file = Path(replacement["audio_file"])
                if (
                    slot is None
                    or replacement["slot"] != str(slot["slot"])
                    or not audio_file.is_file()
                    or audio_file.suffix.lower() != ".wav"
                ):
                    raise ValueError(
                        f"Antrean WAV suara tidak cocok atau file hasil konversi hilang: "
                        f"{entry_name}"
                    )
            sound_output = (
                self.workflow_work_dir
                / "generated"
                / "snd"
                / f"{self.workflow_source_arc.stem}.arc"
            )

        for texture in self.workflow_texture_overrides:
            queue_payload(replacements, texture["archive_path"], texture["output"])

        mrl_replacements: dict[str, tuple[str, str]] = {}
        for assets in built_assets:
            if (
                assets.get("texture_binding") == "reuse"
                and isinstance(assets.get("material_plan"), list)
            ):
                continue
            mrl_path = assets["archive_mrl_path"]
            mrl_output = str(Path(assets["mrl_output"]).resolve())
            normalized_mrl = self._normalize_archive_path(mrl_path)
            previous = mrl_replacements.get(normalized_mrl)
            if previous is not None and Path(previous[1]).read_bytes() != Path(mrl_output).read_bytes():
                raise ValueError(
                    f"Beberapa MOD menghasilkan MRL berbeda untuk entry bersama "
                    f"{mrl_path}; sisakan satu penggantian."
                )
            mrl_replacements[normalized_mrl] = (mrl_path, mrl_output)
            for added_texture in assets["added_textures"]:
                if (
                    not isinstance(added_texture, dict)
                    or not isinstance(added_texture.get("archive_path"), str)
                    or not isinstance(added_texture.get("file"), str)
                ):
                    raise ValueError("Entry TEX tambahan hasil build tidak valid.")
                queue_payload(
                    additions,
                    added_texture["archive_path"],
                    added_texture["file"],
                )

        for material in self.workflow_mrl_overrides:
            normalized_mrl = self._normalize_archive_path(material["archive_path"])
            mrl_replacements[normalized_mrl] = (
                material["archive_path"],
                str(Path(material["output"]).resolve()),
            )
        for archive_path, mrl_output in mrl_replacements.values():
            queue_payload(replacements, archive_path, mrl_output)

        overlap = set(replacements).intersection(additions)
        if overlap:
            archive_path = replacements[next(iter(overlap))][0]
            raise ValueError(
                f"Entry {archive_path} tidak dapat sekaligus diganti dan ditambahkan."
            )
        zip_output = ROOT / "finish" / f"{self.workflow_work_dir.name}.zip"
        if output.exists() and not output.is_file():
            raise ValueError(f"Path ARC output bukan file: {output}")
        if sound_output is not None and sound_output.exists() and not sound_output.is_file():
            raise ValueError(f"Path SND output bukan file: {sound_output}")
        if zip_output.exists() and not zip_output.is_file():
            raise ValueError(f"Path ZIP output bukan file: {zip_output}")
        existing_outputs = [
            path
            for path in (output, sound_output, zip_output)
            if path is not None and path.exists()
        ]
        if existing_outputs:
            output_names = "\n".join(str(path) for path in existing_outputs)
            if not messagebox.askyesno(
                "Timpa hasil ekspor?",
                f"Hasil ekspor berikut sudah ada:\n{output_names}\n\nGanti?",
                parent=self.root,
            ):
                return
        arguments = [
            "arc-pack",
            str(self.workflow_work_dir),
            str(output),
        ]
        if output.exists():
            arguments.append("--force")
        for archive_path, file_path in replacements.values():
            arguments.extend(["--replace-file", archive_path, file_path])
        for archive_path, file_path in additions.values():
            arguments.extend(["--add-file", archive_path, file_path])
        for mod_archive_path, mod_file, assets_path in atlas_builds:
            arguments.extend([
                "--atlas-build",
                mod_archive_path,
                str(mod_file),
                str(assets_path),
            ])
        self.workflow_sound_output_path = sound_output
        if sound_output is not None:
            sound_output.parent.mkdir(parents=True, exist_ok=True)
            voice_command = [
                sys.executable,
                str(VOICE_TOOL),
                str(self.workflow_sound_archive_path),
                str(sound_output),
            ]
            voice_command.extend(
                f"{item['slot']}={item['audio_file']}"
                for item in self.workflow_sound_overrides.values()
            )
            self._submit_command(
                "Ganti suara pada SND ARC",
                voice_command,
                on_success=lambda: self._submit(
                    "Ekspor ARC + ZIP",
                    *arguments,
                    on_success=self._workflow_export_zip,
                ),
            )
            return
        self._submit(
            "Ekspor ARC + ZIP",
            *arguments,
            on_success=self._workflow_export_zip,
        )

    def _workflow_export_zip(self) -> None:
        if (
            self.workflow_source_arc is None
            or self.workflow_work_dir is None
            or self.workflow_variant is None
        ):
            raise ValueError("Informasi project untuk membuat ZIP tidak tersedia.")
        arc_output = (
            self.workflow_work_dir
            / "generated"
            / f"{self.workflow_source_arc.stem}.arc"
        )
        sound_output = (
            self.workflow_sound_output_path
            if self.workflow_sound_overrides
            else None
        )
        zip_output = create_project_zip(
            arc_output,
            ROOT / "finish",
            self.workflow_work_dir.name,
            self.workflow_variant,
            sound_arc=sound_output,
        )
        self.status.set("Selesai: Ekspor ARC + ZIP.")
        self._append_log(f"ZIP mod dibuat: {zip_output}")
        messagebox.showinfo(
            "Ekspor selesai",
            f"ZIP mod dibuat:\n{zip_output}",
            parent=self.root,
        )

    def _unpack_arc(self) -> None:
        source = self._required_path("unpack_input", "file ARC")
        output = self._required_path("unpack_output", "folder tujuan")
        self._submit(
            "Ekstrak ARC",
            "arc-unpack",
            source,
            output,
            *self._force_args("unpack"),
        )

    def _pack_arc(self) -> None:
        source = self._required_path("pack_input", "folder kerja")
        output = self._required_path("pack_output", "file output ARC")
        self._submit(
            "Kemas ARC",
            "arc-pack",
            source,
            output,
            *self._force_args("pack"),
        )

    def _tex_info(self) -> None:
        self._submit("Info TEX", "tex-info", self._required_path("tex_info_input", "file TEX"))

    def _tex_to_png(self) -> None:
        source = self._required_path("tex_export_input", "file TEX")
        output = self._required_path("tex_export_output", "file PNG")
        try:
            mip = int(self.text_vars["tex_mip"].get().strip())
        except ValueError as error:
            raise ValueError("Mip level harus berupa bilangan bulat.") from error
        if mip < 0:
            raise ValueError("Mip level tidak boleh negatif.")
        self._submit(
            "Ekspor TEX ke PNG",
            "tex-to-png",
            source,
            output,
            "--mip",
            str(mip),
            *self._force_args("tex_export"),
        )

    def _png_to_tex(self) -> None:
        source = self._required_path("png_input", "file PNG")
        template = self._required_path("png_template", "TEX template")
        output = self._required_path("png_output", "file output TEX")
        self._submit(
            "Buat TEX dari PNG",
            "png-to-tex",
            source,
            output,
            "--template",
            template,
            *self._force_args("png_encode"),
        )

    def _mrl_info(self) -> None:
        self._submit("Info MRL", "mrl-info", self._required_path("mrl_info_input", "file MRL"))

    def _mrl_replace(self) -> None:
        source = self._required_path("mrl_replace_input", "MRL sumber")
        output = self._required_path("mrl_replace_output", "MRL output")
        from_path = self._required_text("mrl_from", "path lama")
        to_path = self._required_text("mrl_to", "path baru")
        self._submit(
            "Ganti path tekstur MRL",
            "mrl-replace-texture",
            source,
            output,
            "--from-path",
            from_path,
            "--to-path",
            to_path,
            *self._force_args("mrl_replace"),
        )

    def _mod_info(self) -> None:
        self._submit("Info MOD", "mod-info", self._required_path("mod_info_input", "file MOD"))

    def _mod_patch(self) -> None:
        source = self._required_path("mod_patch_input", "MOD sumber")
        positions = self._required_path("mod_positions", "file posisi JSON")
        output = self._required_path("mod_patch_output", "MOD output")
        self._submit(
            "Patch vertex MOD",
            "mod-patch-vertices",
            source,
            positions,
            output,
            *self._force_args("mod_patch"),
        )

    def _export_weapon_source(self) -> None:
        source_input = Path(self._required_path("source_model", "model atau paket ZIP"))
        template = Path(self._required_path("source_template", "MOD template"))
        blender = Path(self._required_path("source_blender", "program Blender"))
        output = Path(self._required_path("source_output", "file output JSON"))
        if not blender.is_file():
            raise ValueError(f"Program Blender tidak ditemukan: {blender}")
        overwrite = output.exists()
        if overwrite and not messagebox.askyesno(
            "Ganti source JSON?",
            "Source JSON ini akan dibuat ulang dari model dan material terkini. "
            "Data retarget sebelumnya tidak ikut dipertahankan. Lanjutkan?",
            parent=self.root,
        ):
            return
        source = self._resolve_source_model(
            source_input,
            output.parent / "source_packages",
        )
        self._submit_command(
            "Impor model sumber",
            [
                str(blender),
                "--background",
                "--log-level",
                "0",
                "--python-exit-code",
                "1",
                "--python",
                str(SOURCE_EXPORTER),
                "--",
                "--source",
                str(source),
                "--template",
                str(template),
                "--output",
                str(output),
                *(["--force"] if overwrite else []),
            ],
        )

    def _make_retarget_map_template(self) -> None:
        source = self._required_path("retarget_input", "model source JSON")
        output = self._required_path("retarget_map_output", "file output mapping JSON")
        self._submit(
            "Buat template mapping",
            "retarget-map-template",
            source,
            output,
        )

    def _retarget_weapon_json(self) -> None:
        source = self._required_path("retarget_input", "model source JSON")
        output = self._required_path("retarget_output", "file output JSON")
        bone_mode = self.choice_vars["retarget_bone_mode"].get()
        scale_mode = self.choice_vars["retarget_scale_mode"].get()
        arguments = [
            "mod-retarget-json",
            source,
            output,
            "--bone-mode",
            bone_mode,
            "--scale-mode",
            scale_mode,
        ]
        if bone_mode == "manual":
            arguments.extend([
                "--bone-map",
                self._required_path("retarget_bone_map", "file mapping tulang"),
            ])
        if scale_mode == "factor":
            try:
                scale_factor = float(self.text_vars["retarget_scale_factor"].get().strip())
            except ValueError as error:
                raise ValueError("Faktor skala harus berupa angka.") from error
            arguments.extend(["--scale-factor", str(scale_factor)])
        self._submit("Retarget model JSON", *arguments)

    def _build_mod_from_json(self) -> None:
        source = self._required_path("writer_input", "JSON retarget")
        output = self._required_path("writer_output", "file output MOD")
        arguments = ["mod-build-from-json", source, output]
        material_index = self.text_vars["writer_material_index"].get().strip()
        if material_index:
            try:
                parsed_index = int(material_index)
            except ValueError as error:
                raise ValueError("Material index harus berupa bilangan bulat.") from error
            arguments.extend(["--material-index", str(parsed_index)])
        self._submit("Bangun MOD topology baru", *arguments)


def main() -> None:
    root = tk.Tk()
    root.withdraw()
    try:
        weapon_catalog = load_weapon_catalog(ROOT)
    except (OSError, ValueError) as error:
        messagebox.showerror("Data senjata tidak siap", str(error), parent=root)
        root.destroy()
        return

    setup_error = None
    try:
        setup = load_app_setup(SETUP_PATH, weapon_catalog)
    except (OSError, ValueError) as error:
        setup = None
        setup_error = str(error)
    if setup is None:
        initial_arc_directory = ROOT / "arc"
        root.title("WeaponMod - Setup awal")
        root.geometry("480x160")
        root.deiconify()
        dialog = SetupDialog(
            root,
            weapon_catalog,
            initial_arc_directory=(
                str(initial_arc_directory)
                if initial_arc_directory.is_dir() else ""
            ),
            error_message=setup_error,
        )
        root.wait_window(dialog)
        setup = dialog.result
    if setup is None:
        root.destroy()
        return

    root.deiconify()
    WeaponModGUI(root, setup, weapon_catalog)
    root.mainloop()


if __name__ == "__main__":
    main()
