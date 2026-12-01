#!/usr/bin/env python3

"""

h3-dashboard server.py — HTTP-мост для управления h3-ncnn-vulkan.

Только stdlib: http.server, ThreadingHTTPServer, subprocess, threading, json, pathlib.

MOCK-режим: env H3_DASHBOARD_MOCK=1 (обязателен для тестов без GPU).

"""

from __future__ import annotations

import contextlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

# ============================================================

# Конфигурация и константы

# ============================================================


MOCK_MODE = os.environ.get("H3_DASHBOARD_MOCK", "0") == "1"

VERSION = "1.0.0"


# Пути (кроссплатформенно через pathlib)

ROOT: Path = Path.cwd()

WEB_DIR = (
    Path(__file__).resolve().parent / "web"
)  # web лежит рядом с server.py (SPEC), не в --root

OUT_DIR = ROOT / "out"

UPLOADS_DIR = ROOT / "uploads"

JOBS_DIR = ROOT / "jobs"


# Генератор

GENERATOR_EXE = ROOT / "h3-ncnn-vulkan.exe"

MODELS_DIR = ROOT / "models"


# MOCK GPU данные (специфицированы в SPEC)

MOCK_GPUS = [
    {"index": 0, "name": "MOCK RTX 2060", "total_mb": 12288, "used_mb": 8000},
    {"index": 1, "name": "MOCK V100", "total_mb": 32768, "used_mb": 30400},
]


# Дефолтные настройки (по SPEC)

DEFAULT_SETTINGS = {
    "gpu": 0,
    "mode": "t2va",
    "prompt": {"description": "", "soundscape": "", "music": ""},
    "canvas": [384, 256],
    "frames": 56,
    "steps": 50,
    "seed": 42,
    "rough_mode": 0,
    "vram_budget_mb": 6144,
    "ram_budget_mb": 2048,
    "lora": {"file": None, "strength": 0.8, "preset": None},
    "refine_strength": 0.45,
    "out_name": "",
}


# Разрешённые ключи для settings.set

ALLOWED_SETTINGS_KEYS = {
    "gpu",
    "mode",
    "canvas",
    "frames",
    "steps",
    "seed",
    "rough_mode",
    "vram_budget_mb",
    "ram_budget_mb",
    "out_name",
    "refine_strength",
    "lora",
}


# Шаблоны (встроенные дефолты, перезаписываются из web/prompts.json)

DEFAULT_TEMPLATES = [
    {
        "id": "t2va-teapot",
        "mode": "t2va",
        "label_ru": "Чайник (t2va)",
        "prompt": {
            "description": "A ceramic teapot rotating slowly, studio lighting, 4k",
            "soundscape": "quiet studio hum",
            "music": "ambient soft piano",
        },
    },
    {
        "id": "t2va-dialog",
        "mode": "t2va",
        "label_ru": "Диалог (t2va)",
        "prompt": {
            "description": "<d>[Chinese] 好耶！</d> character speaking, expressive face",
            "soundscape": "indoor room tone",
            "music": "none",
        },
    },
    {
        "id": "fl2va-victory",
        "mode": "fl2va",
        "label_ru": "Победа (fl2va)",
        "prompt": {
            "description": "Victory pose, confetti, bright colors",
            "soundscape": "crowd cheering",
            "music": "triumphant orchestral",
        },
    },
    {
        "id": "ref2va-xylophone",
        "mode": "ref2va",
        "label_ru": "Ксилофон (ref2va)",
        "prompt": {
            "description": "Playing xylophone, mallets striking bars, close up",
            "soundscape": "percussion room",
            "music": "xylophone melody",
        },
    },
]


# Пресеты (встроенные дефолты, перезаписываются из web/presets.json)

DEFAULT_PRESETS = [
    {
        "id": "safe-2060",
        "label_ru": "Безопасный (RTX 2060)",
        "settings": {
            "canvas": [384, 256],
            "frames": 56,
            "vram_budget_mb": 6144,
            "ram_budget_mb": 2048,
        },
    },
    {
        "id": "test-fast",
        "label_ru": "Быстрый тест",
        "settings": {
            "canvas": [384, 256],
            "frames": 16,
            "vram_budget_mb": 4096,
            "ram_budget_mb": 1024,
        },
    },
    {
        "id": "quality-1280",
        "label_ru": "Качество 1280",
        "settings": {
            "canvas": [1280, 736],
            "frames": 192,
            "vram_budget_mb": 10240,
            "ram_budget_mb": 4096,
        },
    },
]


# ============================================================

# Утилиты

# ============================================================


def now_iso() -> str:

    return datetime.now().isoformat(timespec="seconds")


def read_json_file(path: Path, default: Any) -> Any:

    try:
        if path.exists():
            with path.open("r", encoding="utf-8") as f:
                return json.load(f)

    except Exception:
        pass

    return default


def write_json_file(path: Path, data: Any) -> None:

    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_dir_free_mb(path: Path) -> int:

    try:
        stat = shutil.disk_usage(path)

        return stat.free // (1024 * 1024)

    except Exception:
        return 0


def parse_multipart(
    body: bytes, content_type: str
) -> tuple[dict[str, str], dict[str, bytes]]:
    """Простой парсер multipart/form-data (только для upload)."""

    fields = {}

    files = {}

    if not content_type or "multipart/form-data" not in content_type:
        return fields, files

    # boundary

    m = re.search(r"boundary=([^;]+)", content_type)

    if not m:
        return fields, files

    boundary = m.group(1).encode()

    parts = body.split(b"--" + boundary)

    for part in parts:
        if not part or part.strip() in (b"", b"--\r\n", b"--"):
            continue

        header_end = part.find(b"\r\n\r\n")

        if header_end == -1:
            continue

        headers_raw = part[:header_end].decode("utf-8", errors="ignore")

        content = part[header_end + 4 :]

        if content.endswith(b"\r\n"):
            content = content[:-2]

        # parse headers

        name = None

        filename = None

        for line in headers_raw.split("\r\n"):
            if line.lower().startswith("content-disposition:"):
                for token in line.split(";"):
                    token = token.strip()

                    if token.startswith("name="):
                        name = token[5:].strip('"')

                    elif token.startswith("filename="):
                        filename = token[9:].strip('"')

        if name and filename:
            files[name] = content

        elif name:
            fields[name] = content.decode("utf-8", errors="ignore")

    return fields, files


# ============================================================

# GPU обнаружение

# ============================================================


_GPU_ORDER_CACHE: list[
    str
] = []  # имена GPU в порядке перечисления генератора (индекс = -g)


def _generator_gpu_order() -> list[str]:
    """Имена GPU в том порядке, который видит генератор (Vulkan). Индекс строки = аргумент -g."""

    global _GPU_ORDER_CACHE

    if _GPU_ORDER_CACHE:
        return _GPU_ORDER_CACHE

    try:
        probe = subprocess.run(
            [
                str(GENERATOR_EXE),
                "-g",
                "999",
                "-p",
                "x",
                "-o",
                str(JOBS_DIR / "_probe.webm"),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            errors="replace",
        )

        order: list[str] = []

        for line in (probe.stdout + probe.stderr).splitlines():
            m = re.match(r"^\[(\d+) (.+?)\]\s+queueC=", line)

            if m and m.group(2) not in order:
                order.append(m.group(2))

        if order:
            _GPU_ORDER_CACHE = order

    except Exception:
        pass

    return _GPU_ORDER_CACHE


def get_gpus() -> list[dict[str, Any]]:

    if MOCK_MODE:
        gpus = []

        for g in MOCK_GPUS:
            gpu = dict(g)

            gpu["free_mb"] = gpu["total_mb"] - gpu["used_mb"]

            gpu["busy_procs"] = []

            gpus.append(gpu)

        return gpus

    # Реальные данные: память/процессы из nvidia-smi, ПОРЯДОК ИНДЕКСОВ из перечисления генератора

    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=index,name,uuid,memory.total,memory.used,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )

        by_name = {}

        for line in out.strip().split("\n"):
            _idx, name, uuid_, total, used, temp = [x.strip() for x in line.split(",")]

            total_mb = int(total)

            used_mb = int(used)

            by_name[name] = {
                "name": name,
                "uuid": uuid_,
                "total_mb": total_mb,
                "used_mb": used_mb,
                "free_mb": total_mb - used_mb,
                "temp_c": int(float(temp)),
                "busy_procs": [],
            }

        # Процессы на GPU: берём compute-apps, сопоставляем по uuid, исключаем системный UI (C:\Windows)

        try:
            apps = subprocess.check_output(
                [
                    "nvidia-smi",
                    "--query-compute-apps=gpu_uuid,process_name",
                    "--format=csv,noheader",
                ],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
                errors="replace",
            )

            for line in apps.strip().split("\n"):
                if "," not in line:
                    continue

                uuid_, pname = [x.strip() for x in line.split(",", 1)]

                if pname.lower().startswith("c:\\windows"):
                    continue

                for g in by_name.values():
                    if g["uuid"] == uuid_:
                        short = pname.rsplit("\\", 1)[-1].rsplit(".", 1)[0]

                        if short not in g["busy_procs"]:
                            g["busy_procs"].append(short)

        except Exception:
            pass

        # Порядок = генератор; если проба не удалась — порядок nvidia-smi

        order = _generator_gpu_order()

        gpus = []

        keys = [n for n in order if n in by_name] + [
            n for n in by_name if n not in order
        ]

        for i, name in enumerate(keys):
            g = dict(by_name[name])

            g.pop("uuid", None)

            g["index"] = i

            gpus.append(g)

        return gpus

    except Exception:
        return []


# ============================================================

# Валидация значений настроек (типы; диапазоны мягкие — финальная инстанция генератор)

# ============================================================


def _coerce_setting(key: str, value: Any) -> tuple[bool, Any]:

    """Возвращает (ok, значение_или_текст_ошибки)."""

    int_ranges = {

        "gpu": (0, 7),

        "frames": (16, 256),

        "steps": (1, 100),

        "seed": (0, 2**31 - 1),

        "rough_mode": (0, 1),

        # 0 = авто по доступной ёмкости (README автора)

        "vram_budget_mb": (0, 262144),

        "ram_budget_mb": (0, 262144),

    }

    if key in int_ranges:

        try:

            v = int(value)

        except (TypeError, ValueError):

            return False, f"{key}: ожидалось целое число"

        lo, hi = int_ranges[key]

        if not lo <= v <= hi:

            return False, f"{key}: вне диапазона {lo}..{hi}"

        return True, v

    if key == "canvas":

        if not isinstance(value, list) or len(value) != 2:

            return False, "canvas: ожидалось [ширина, высота]"

        try:

            w, h = int(value[0]), int(value[1])

        except (TypeError, ValueError):

            return False, "canvas: ожидалось два целых числа"

        if not (144 <= w <= 1920 and 144 <= h <= 1088):

            return False, "canvas: вне диапазона 144..1920 x 144..1088"

        if w % 32 or h % 32:

            return False, "canvas: размеры кратны 32"

        return True, [w, h]

    if key == "mode":

        if value not in ("t2va", "fl2va", "ref2va", "refine"):

            return False, "mode: неизвестный режим"

        return True, value

    if key == "refine_strength":

        try:

            v = float(value)

        except (TypeError, ValueError):

            return False, "refine_strength: ожидалось число"

        if not 0.0 <= v <= 1.0:

            return False, "refine_strength: вне диапазона 0..1"

        return True, v

    if key == "out_name":

        v = str(value or "")

        if v and (not re.fullmatch(r"[\w.-]+", v, re.UNICODE) or v.startswith(".")):

            return False, "out_name: буквы, цифры, . _ -; без / и ведущей точки"

        return True, v

    if key == "lora":

        if not isinstance(value, dict):

            return False, "lora: ожидался объект"

        clean: dict[str, Any] = {}

        if "file" in value:

            f = value["file"]

            if f not in (None, "") and not re.fullmatch(r"[A-Za-z0-9._/\\-]+", str(f)):

                return False, "lora.file: недопустимые символы"

            clean["file"] = f

        if "strength" in value:

            try:

                s = float(value["strength"])

            except (TypeError, ValueError):

                return False, "lora.strength: ожидалось число"

            if not 0.0 <= s <= 2.0:

                return False, "lora.strength: вне диапазона 0..2"

            clean["strength"] = s

        if "preset" in value:

            p = value["preset"]

            if p not in (None, "") and not re.fullmatch(r"[A-Za-z0-9._-]+", str(p)):

                return False, "lora.preset: недопустимые символы"

            clean["preset"] = p

        return True, clean

    return True, value


# ============================================================

# Состояние (thread-safe)

# ============================================================


# Диагностика падений генератора: сообщение CLI -> рекомендация


GEN_ERROR_RULES = [
    (
        r"conditioning sequence must contain",
        "Промпт пустой или не латиница — генератор токенизирует только "
        "английский. Перепишите промпт латиницей.",
    ),
    (
        r"must both be positive multiples of 32",
        "Canvas должен быть кратен 32. Нажмите пресет 384×256 или введите "
        "кратные 32 значения.",
    ),
    (
        r"cannot open .*(models|vocab)",
        "Файлы модели не найдены. Проверьте папку models/h3 на сервере "
        "и нажмите «Rescan».",
    ),
    (
        r"(insufficient|not enough|out of memory|budget)",
        "Не хватает памяти. Уменьшите canvas, frames или vram_budget_mb "
        "(пресет «Быстрый тест»).",
    ),
    (
        r"(no such file|file not found)",
        "Файл не найден. Проверьте путь к входным файлам и нажмите «Rescan».",
    ),
]


def _read_tail(path: Path, n: int = 40) -> list[str]:
    """Последние n строк файла лога (файл пишется построчно при стриминге)."""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            return f.readlines()[-n:]
    except OSError:
        return []


def _diagnose(tail: list[str], job_id: str) -> tuple[str, str]:
    """Возвращает (текст ошибки из вывода CLI, рекомендацию) по хвосту лога."""
    hints = re.compile(
        r"(must|cannot|failed|error|invalid|exception|refused|denied|"
        r"not found|not created|insufficient|unsupported|unknown)", re.IGNORECASE)
    err = ""
    for line in reversed(tail):
        if hints.search(line):
            err = line.strip()[:400]
            break
    if not err:
        err = "генератор завершился без явной ошибки"
    advice = f"Полный лог: jobs/{job_id}/gen.log. Уменьшите canvas/frames и повторите."
    for pattern, hint in GEN_ERROR_RULES:
        if re.search(pattern, "\n".join(tail), re.IGNORECASE):
            advice = hint
            break
    return err, advice


class State:
    def __init__(self, root: Path):

        self.root = root

        self.lock = threading.RLock()

        self.settings = dict(DEFAULT_SETTINGS)

        self.inputs = {
            "first": None,
            "last": None,
            "ref_image": None,
            "ref_video": None,
            "ref_audio": None,
            "refine_video": None,
        }

        self.templates = DEFAULT_TEMPLATES

        self.presets = DEFAULT_PRESETS

        self.queue: list[dict[str, Any]] = []

        self.gallery: list[dict[str, Any]] = []

        self.last_error: str | None = None

        self.worker = None  # подставляется в main для отмены running-джобов

        self._load_prompts_presets()

        self._scan_gallery()

    def _load_prompts_presets(self):

        prompts_path = WEB_DIR / "prompts.json"

        presets_path = WEB_DIR / "presets.json"

        prompts = read_json_file(prompts_path, None)

        if prompts and "templates" in prompts:
            self.templates = prompts["templates"]

        presets = read_json_file(presets_path, None)

        if presets and "presets" in presets:
            self.presets = presets["presets"]

    def _scan_gallery(self):

        out_dir = self.root / "out"

        out_dir.mkdir(parents=True, exist_ok=True)

        items = []

        for ext in (".webm", ".png", ".jpg", ".jpeg"):
            for f in out_dir.glob(f"*{ext}"):
                try:
                    stat = f.stat()

                    items.append(
                        {
                            "name": f.name,
                            "url": f"/files/out/{f.name}",
                            "size": stat.st_size,
                            "mtime": datetime.fromtimestamp(stat.st_mtime).isoformat(
                                timespec="seconds"
                            ),
                            "mode": "unknown",
                        }
                    )

                except Exception:
                    pass

        items.sort(key=lambda x: x["mtime"], reverse=True)

        self.gallery = items

    def snapshot(self) -> dict[str, Any]:

        with self.lock:
            gpus = get_gpus()

            service = {
                "exe": str(GENERATOR_EXE),
                "models_ok": MODELS_DIR.exists(),
                "tmpdir_free_mb": get_dir_free_mb(self.root),
            }

            validation = self._validate(gpus)

            return {
                "ok": True,
                "version": VERSION,
                "mock": MOCK_MODE,
                "service": service,
                "gpus": gpus,
                "settings": self.settings,
                "inputs": self.inputs,
                "templates": [
                    {
                        "id": t["id"],
                        "mode": t["mode"],
                        "label_ru": t.get("label_ru", t["id"]),
                    }
                    for t in self.templates
                ],
                "presets": [
                    {"id": p["id"], "label_ru": p.get("label_ru", p["id"])}
                    for p in self.presets
                ],
                "validation": validation,
                "queue": self.queue,
                "gallery": self.gallery,
                "last_error": self.last_error,
            }

    def _validate(self, gpus: list[dict[str, Any]] | None = None) -> dict[str, Any]:

        errors = []

        mode = self.settings.get("mode", "t2va")

        # Валидация по режимам

        if mode == "t2va":
            if not self.settings["prompt"]["description"].strip():
                errors.append("mode t2va: description пуст")

        elif mode == "fl2va":
            if not self.settings["prompt"]["description"].strip():
                errors.append("mode fl2va: description пуст")

            if not self.inputs["first"]:
                errors.append("mode fl2va: slot first пуст")

            if not self.inputs["last"]:
                errors.append("mode fl2va: slot last пуст")

        elif mode == "ref2va":
            if not self.settings["prompt"]["description"].strip():
                errors.append("mode ref2va: description пуст")

            if not self.inputs["ref_image"]:
                errors.append("mode ref2va: slot ref_image пуст")

        elif mode == "refine" and not self.inputs["refine_video"]:
            errors.append("mode refine: slot refine_video пуст")

        # Canvas/frames ограничения по GPU

        gpus = get_gpus() if gpus is None else gpus
        if not gpus:
            errors.append("GPU не найдены — генерация недоступна")
            return {"ok": False, "errors": errors}
        gpu_idx = self.settings.get("gpu", 0)
        if not (0 <= gpu_idx < len(gpus)):
            errors.append(f"gpu: индекс {gpu_idx} вне списка ({len(gpus)} карт)")
            gpu_idx = 0

        if gpus and 0 <= gpu_idx < len(gpus):
            free_mb = gpus[gpu_idx]["free_mb"]

            if free_mb < 8000:
                canvas = self.settings.get("canvas", [384, 256])

                frames = self.settings.get("frames", 56)

                if canvas[0] > 768 or canvas[1] > 512:
                    errors.append(
                        f"GPU free {free_mb}MB < 8000: canvas ограничен 768x512"
                    )

                if frames > 121:
                    errors.append(f"GPU free {free_mb}MB < 8000: frames ограничен 121")

        return {"ok": len(errors) == 0, "errors": errors}

    # ---------- Команды ----------

    def cmd_settings_set(self, key: str, value: Any) -> dict[str, Any]:

        if key not in ALLOWED_SETTINGS_KEYS:
            return {"ok": False, "error": f"unknown settings key: {key}"}

        ok, coerced = _coerce_setting(key, value)

        if not ok:
            return {"ok": False, "error": coerced}

        with self.lock:
            if key == "lora":
                self.settings["lora"].update(coerced)

            else:
                self.settings[key] = coerced

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_prompt_set(self, field: str, text: str) -> dict[str, Any]:

        if field not in ("description", "soundscape", "music"):
            return {"ok": False, "error": f"unknown prompt field: {field}"}

        with self.lock:
            self.settings["prompt"][field] = text

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_template_load(self, tid: str) -> dict[str, Any]:

        with self.lock:
            tmpl = next((t for t in self.templates if t["id"] == tid), None)

            if not tmpl:
                return {"ok": False, "error": f"template not found: {tid}"}

            self.settings["prompt"] = dict(tmpl.get("prompt", {}))

            self.settings["mode"] = tmpl["mode"]

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_preset_apply(self, pid: str) -> dict[str, Any]:

        with self.lock:
            preset = next((p for p in self.presets if p["id"] == pid), None)

            if not preset:
                return {"ok": False, "error": f"preset not found: {pid}"}

            for k, v in preset.get("settings", {}).items():
                if k in self.settings:
                    self.settings[k] = v

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_input_attach(self, slot: str, filename: str) -> dict[str, Any]:

        valid_slots = set(self.inputs.keys())

        if slot not in valid_slots:
            return {"ok": False, "error": f"unknown slot: {slot}"}

        # проверяем что файл существует в uploads/

        up = UPLOADS_DIR / filename

        if not up.exists():
            return {"ok": False, "error": f"file not found in uploads: {filename}"}

        with self.lock:
            self.inputs[slot] = filename

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_input_clear(self, slot: str) -> dict[str, Any]:

        if slot not in self.inputs:
            return {"ok": False, "error": f"unknown slot: {slot}"}

        with self.lock:
            self.inputs[slot] = None

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_job_start(self) -> dict[str, Any]:

        with self.lock:
            validation = self._validate()

            if not validation["ok"]:
                self.last_error = "validation failed"

                return {
                    "ok": False,
                    "error": "validation failed",
                    "state": self.snapshot(),
                }

            job_id = f"j{int(time.time() * 1000)}"

            settings_snapshot = json.loads(json.dumps(self.settings))
            inputs_snapshot = dict(self.inputs)

            job = {
                "id": job_id,
                "status": "queued",
                "settings": settings_snapshot,
                "inputs": inputs_snapshot,
                "mode": self.settings["mode"],
                "stage": "waiting",
                "step": 0,
                "total": self.settings["steps"],
                "elapsed_s": 0,
                "eta_s": 0,
                "out": f"out/{job_id}.webm",
                "error": None,
                "advice": None,
                "created_at": now_iso(),
            }

            self.queue.append(job)

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_job_cancel(self, jid: str) -> dict[str, Any]:

        with self.lock:
            job = next((j for j in self.queue if j["id"] == jid), None)

            if not job:
                return {"ok": False, "error": f"job not found: {jid}"}

            if job["status"] == "running":
                job["status"] = "cancelling"
                w = getattr(self, "worker", None)
                if w and w.current_job_id == job["id"] and w.current_proc:
                    with contextlib.suppress(Exception):
                        w.current_proc.terminate()

            elif job["status"] in ("queued", "waiting"):
                job["status"] = "cancelled"

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_job_clear_done(self) -> dict[str, Any]:

        with self.lock:
            self.queue = [
                j
                for j in self.queue
                if j["status"] not in ("done", "cancelled", "failed")
            ]

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_gallery_delete(self, name: str) -> dict[str, Any]:

        if not name or "/" in name or "\\" in name or name.startswith("."):
            return {"ok": False, "error": "bad name"}
        with self.lock:
            # удаляем файл

            for sub in ("out", "uploads", "jobs"):
                f = self.root / sub / name

                if f.exists():
                    with contextlib.suppress(Exception):
                        f.unlink()

            self._scan_gallery()

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def cmd_service_rescan(self) -> dict[str, Any]:

        global _GPU_ORDER_CACHE

        _GPU_ORDER_CACHE = []  # перечисление генератора могло измениться после смены драйвера

        with self.lock:
            self._scan_gallery()

            self.last_error = None

        return {"ok": True, "state": self.snapshot()}

    def execute_cmd(self, cmd: str, arg: dict[str, Any]) -> dict[str, Any]:

        handlers = {
            "settings.set": lambda: self.cmd_settings_set(
                arg.get("key"), arg.get("value")
            ),
            "prompt.set": lambda: self.cmd_prompt_set(
                arg.get("field"), arg.get("text", "")
            ),
            "template.load": lambda: self.cmd_template_load(arg.get("id", "")),
            "preset.apply": lambda: self.cmd_preset_apply(arg.get("id", "")),
            "input.attach": lambda: self.cmd_input_attach(
                arg.get("slot", ""), arg.get("filename", "")
            ),
            "input.clear": lambda: self.cmd_input_clear(arg.get("slot", "")),
            "job.start": lambda: self.cmd_job_start(),
            "job.cancel": lambda: self.cmd_job_cancel(arg.get("id", "")),
            "job.clear_done": lambda: self.cmd_job_clear_done(),
            "gallery.delete": lambda: self.cmd_gallery_delete(arg.get("name", "")),
            "service.rescan": lambda: self.cmd_service_rescan(),
        }

        if cmd not in handlers:
            return {"ok": False, "error": "unknown_cmd"}

        return handlers[cmd]()


# ============================================================

# Исполнение задач (backend worker)

# ============================================================


class JobWorker:
    def __init__(self, state: State, root: Path):

        self.state = state

        self.root = root

        self.current_proc: subprocess.Popen | None = None

        self.current_job_id: str | None = None

        self.lock = threading.Lock()

        self.running = True

        self.thread = threading.Thread(target=self._loop, daemon=True)

        self.thread.start()

    def _loop(self):

        while self.running:
            job = self._get_next_job()

            if job:
                self._run_job(job)

            else:
                time.sleep(0.5)

    def _get_next_job(self) -> dict[str, Any] | None:

        with self.state.lock:
            for job in self.state.queue:
                if job["status"] in ("queued", "waiting"):
                    job["status"] = "waiting"

                    return job

        return None

    def _run_job(self, job: dict[str, Any]):

        job_id = job["id"]

        self.current_job_id = job_id

        job_dir = JOBS_DIR / job_id

        job_dir.mkdir(parents=True, exist_ok=True)

        log_path = job_dir / "gen.log"

        # Собираем аргументы из снапшота джоба, а не из живых настроек

        with self.state.lock:
            s = job.get("settings") or self.state.settings

            mode = s["mode"]

            gpu = s["gpu"]

            canvas = s["canvas"]

            frames = s["frames"]

            steps = s["steps"]

            seed = s["seed"]

            rough = s["rough_mode"]

            vram = s["vram_budget_mb"]

            ram = s["ram_budget_mb"]

            prompt_parts = []

            if s["prompt"]["description"]:
                prompt_parts.append(s["prompt"]["description"])

            if s["prompt"]["soundscape"]:
                prompt_parts.append(f"overall_soundscape: {s['prompt']['soundscape']}")

            if s["prompt"]["music"]:
                prompt_parts.append(f"non_diegetic_music: {s['prompt']['music']}")

            prompt = "\n".join(prompt_parts)

            lora = s["lora"]

            refine_strength = s["refine_strength"]

            out_name = s["out_name"] or job_id

            inputs = job.get("inputs") or dict(self.state.inputs)

        # Выходной файл

        out_file = OUT_DIR / f"{out_name}.webm"

        OUT_DIR.mkdir(parents=True, exist_ok=True)

        # Аргументы

        args = [
            str(GENERATOR_EXE),
            "-g",
            str(gpu),
            "-t",
            mode,
            "-s",
            f"{canvas[0]},{canvas[1]}",
            "-f",
            str(frames),
            "-l",
            str(steps),
            "-r",
            str(seed),
            "--rough-mode",
            str(rough),
            "--vram-budget",
            str(vram),
            "--ram-budget",
            str(ram),
            "-p",
            prompt,
            "-o",
            str(out_file),
        ]

        if mode == "fl2va":
            if inputs["first"]:
                args.extend(["-i", str(UPLOADS_DIR / inputs["first"])])

            if inputs["last"]:
                args.extend(["-i", str(UPLOADS_DIR / inputs["last"])])

        elif mode == "ref2va":
            if inputs["ref_image"]:
                args.extend(["-i", str(UPLOADS_DIR / inputs["ref_image"])])

            if inputs["ref_video"]:
                args.extend(
                    ["--reference-video", str(UPLOADS_DIR / inputs["ref_video"])]
                )

            if inputs["ref_audio"]:
                args.extend(
                    ["--reference-audio", str(UPLOADS_DIR / inputs["ref_audio"])]
                )

        elif mode == "refine":
            if inputs["refine_video"]:
                args.extend(
                    ["--refine-input-video", str(UPLOADS_DIR / inputs["refine_video"])]
                )

                args.extend(["--refine-strength", str(refine_strength)])

        if lora.get("file"):
            args.extend(["--lora", f"{lora['file']}:{lora['strength']}"])

        if lora.get("preset"):
            args.extend(["--lora-preset", lora["preset"]])

        # Env для генератора

        env = os.environ.copy()

        if not MOCK_MODE:
            # VK_* наследуем из окружения как есть (задаёт лаунчер);
            # пустая строка активно ломает поиск драйвера — не пишем её.

            env.setdefault("H3_WEIGHT_TMPDIR", str(self.root / "h3tmp"))

        # Обновляем статус

        with self.state.lock:
            job["status"] = "running"

            job["stage"] = "starting"

            job["elapsed_s"] = 0

            job["eta_s"] = 0

        start_time = time.time()

        step_times = []

        try:
            if MOCK_MODE:
                self._run_mock_job(
                    job, job_dir, log_path, steps, start_time, step_times
                )

            else:
                self._run_real_job(
                    job, job_dir, log_path, args, env, start_time, step_times
                )

        except Exception as e:
            with self.state.lock:
                job["status"] = "failed"

                job["error"] = str(e)

                job["stage"] = "failed"

            self.state.last_error = str(e)

        # Финализация

        with self.state.lock:
            if job["status"] == "cancelling":
                job["status"] = "cancelled"
                job["stage"] = "cancelled"
            elif job["status"] == "running":
                if out_file.exists():
                    job["status"] = "done"

                    job["stage"] = "done"

                    job["out"] = f"out/{out_name}.webm"

                    self.state._scan_gallery()

                else:
                    job["status"] = "failed"

                    job["stage"] = "failed"

                    err, advice = _diagnose(_read_tail(log_path), job["id"])

                    job["error"] = err

                    job["advice"] = advice

        self.current_proc = None

        self.current_job_id = None

    def _run_mock_job(
        self,
        job: dict,
        job_dir: Path,
        log_path: Path,
        steps: int,
        start_time: float,
        step_times: list[float],
    ):
        """MOCK: пишет scripted-лог DiT N/49 с шагом 1, ~0.05с/шаг, создаёт пустой webm."""

        with log_path.open("w", encoding="utf-8") as log:
            log.write("loading models\n")

            with self.state.lock:
                job["stage"] = "loading"

            time.sleep(0.1)

            log.write("loading models done\n")

            for i in range(1, steps + 1):
                if not self.running:
                    break

                with self.state.lock:
                    if job["status"] == "cancelling":
                        job["status"] = "cancelled"

                        log.write("cancelled\n")

                        return

                step_start = time.time()

                log.write(f"DiT {i}/{steps}\n")

                with self.state.lock:
                    job["stage"] = "dit"

                    job["step"] = i

                    job["total"] = steps

                    elapsed = time.time() - start_time

                    job["elapsed_s"] = int(elapsed)

                    step_times.append(time.time() - step_start)

                    if len(step_times) > 1:
                        avg = sum(step_times) / len(step_times)

                        job["eta_s"] = int(avg * (steps - i))

                time.sleep(0.05)  # ~0.05с/шаг

            log.write("video VAE\n")

            with self.state.lock:
                job["stage"] = "vae"

            time.sleep(0.1)

            log.write("VAE and media output\n")

            with self.state.lock:
                job["stage"] = "finishing"

            time.sleep(0.05)

            # Создаём пустой webm

            out_file = OUT_DIR / f"{job['out'].split('/')[-1]}"

            out_file.write_bytes(b"MOCK WEBM")

            log.write("done\n")

    def _run_real_job(
        self,
        job: dict,
        job_dir: Path,
        log_path: Path,
        args: list[str],
        env: dict[str, str],
        start_time: float,
        step_times: list[float],
    ):

        with log_path.open("w", encoding="utf-8") as log:
            self.current_proc = subprocess.Popen(
                args,
                cwd=str(ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            for line in self.current_proc.stdout:
                line = line.rstrip()

                log.write(line + "\n")

                log.flush()

                if not self.running:
                    break

                with self.state.lock:
                    if job["status"] == "cancelling":
                        self.current_proc.terminate()

                        job["status"] = "cancelled"

                        return

                # Парсинг стадий

                if line.startswith("loading"):
                    with self.state.lock:
                        job["stage"] = "loading"

                elif "DiT" in line and "/" in line:
                    m = re.search(r"DiT\s+(\d+)/(\d+)", line)

                    if m:
                        n, m_tot = int(m.group(1)), int(m.group(2))

                        step_start = time.time()

                        with self.state.lock:
                            job["stage"] = "dit"

                            job["step"] = n

                            job["total"] = m_tot

                            elapsed = time.time() - start_time

                            job["elapsed_s"] = int(elapsed)

                            step_times.append(time.time() - step_start)

                            if len(step_times) > 1:
                                avg = sum(step_times) / len(step_times)

                                job["eta_s"] = int(avg * (m_tot - n))

                elif "video VAE" in line:
                    with self.state.lock:
                        job["stage"] = "vae"

                elif "VAE and media output" in line:
                    with self.state.lock:
                        job["stage"] = "finishing"

            self.current_proc.wait()

    def cancel_current(self):

        with self.lock:
            if self.current_proc:
                self.current_proc.terminate()

            with self.state.lock:
                if self.current_job_id:
                    job = next(
                        (j for j in self.state.queue if j["id"] == self.current_job_id),
                        None,
                    )

                    if job:
                        job["status"] = "cancelled"

    def stop(self):

        self.running = False

        self.cancel_current()

        self.thread.join(timeout=2)


# ============================================================

# HTTP Handler

# ============================================================


class DashboardHandler(BaseHTTPRequestHandler):
    state: State = None

    worker: JobWorker = None

    root: Path = None

    def do_GET(self):

        parsed = urlparse(self.path)

        path = parsed.path

        if path == "/api/state":
            self._send_json(self.state.snapshot())

        elif path == "/":
            self._serve_file(WEB_DIR / "index.html", "text/html")

        elif path.lstrip("/").replace("/", "").isascii() and any(
            path.endswith(ext)
            for ext in (".js", ".css", ".json", ".png", ".svg", ".ico")
        ):
            rel = path.lstrip("/")

            cand = (WEB_DIR / rel).resolve()

            if str(cand).startswith(str(WEB_DIR.resolve())) and cand.is_file():
                mime = {
                    ".js": "application/javascript",
                    ".css": "text/css",
                    ".json": "application/json",
                    ".png": "image/png",
                    ".svg": "image/svg+xml",
                    ".ico": "image/x-icon",
                }[cand.suffix]

                self._serve_file(cand, mime)

            else:
                self._send_error(404, "Not Found")

        elif path.startswith("/files/"):
            rel = path[len("/files/") :]

            self._serve_file_under_root(rel)

        else:
            self._send_error(404, "Not Found")

    def do_POST(self):

        parsed = urlparse(self.path)

        path = parsed.path

        if path == "/api/cmd":
            self._handle_cmd()

        elif path == "/api/upload":
            self._handle_upload()

        else:
            self._send_error(404, "Not Found")

    def _handle_cmd(self):

        content_length = int(self.headers.get("Content-Length", 0))

        body = self.rfile.read(content_length)

        try:
            data = json.loads(body.decode("utf-8"))

        except Exception:
            self._send_json({"ok": False, "error": "invalid json"}, 400)

            return

        cmd = data.get("cmd")

        arg = data.get("arg", {})

        if not cmd:
            self._send_json({"ok": False, "error": "missing cmd"}, 400)

            return

        result = self.state.execute_cmd(cmd, arg)

        status = 200 if result.get("ok") else 400

        self._send_json(result, status)

    def _handle_upload(self):

        content_type = self.headers.get("Content-Type", "")

        content_length = int(self.headers.get("Content-Length", 0))

        body = self.rfile.read(content_length)

        fields, files = parse_multipart(body, content_type)

        if "file" not in files:
            self._send_json({"ok": False, "error": "no file"}, 400)

            return

        file_data = files["file"]

        filename = fields.get("filename", f"upload_{uuid.uuid4().hex}")

        # безопасное имя

        safe_name = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)

        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

        dest = UPLOADS_DIR / safe_name

        # избегаем коллизий

        counter = 1

        stem, ext = dest.stem, dest.suffix

        while dest.exists():
            dest = UPLOADS_DIR / f"{stem}_{counter}{ext}"

            counter += 1

        dest.write_bytes(file_data)

        self._send_json({"ok": True, "filename": dest.name})

    def _serve_file(self, path: Path, mime: str = None):

        try:
            if not path.exists():
                self._send_error(404, "Not Found")

                return

            if mime is None:
                mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"

            data = path.read_bytes()

            self.send_response(200)

            self.send_header("Content-Type", mime)

            self.send_header("Content-Length", str(len(data)))

            self.send_header("Cache-Control", "no-store")

            self.end_headers()

            self.wfile.write(data)

        except Exception as e:
            self._send_error(500, str(e))

    def _serve_file_under_root(self, rel: str):

        # защита от path traversal

        try:
            rel_path = (ROOT / rel).resolve()

            # должен быть под out/, uploads/ или jobs/

            allowed = [OUT_DIR.resolve(), UPLOADS_DIR.resolve(), JOBS_DIR.resolve()]

            if not any(str(rel_path).startswith(str(a)) for a in allowed):
                self._send_error(403, "Forbidden")

                return

            self._serve_file(rel_path)

        except Exception:
            self._send_error(404, "Not Found")

    def _send_json(self, data: dict[str, Any], status: int = 200):

        body = json.dumps(data, ensure_ascii=False).encode("utf-8")

        self.send_response(status)

        self.send_header("Content-Type", "application/json; charset=utf-8")

        self.send_header("Content-Length", str(len(body)))

        self.send_header("Cache-Control", "no-store")

        self.end_headers()

        self.wfile.write(body)

    def _send_error(self, code: int, msg: str):

        self.send_response(code)

        self.send_header("Content-Type", "application/json; charset=utf-8")

        self.end_headers()

        self.wfile.write(json.dumps({"ok": False, "error": msg}).encode("utf-8"))

    def log_message(self, format, *args):

        # тихий лог

        pass


# ============================================================

# Main

# ============================================================


def main():

    import argparse

    parser = argparse.ArgumentParser(description="h3-dashboard server")

    parser.add_argument("--port", type=int, default=8790, help="Port to bind")

    parser.add_argument("--host", default="0.0.0.0", help="Host to bind")

    parser.add_argument("--root", type=Path, default=Path.cwd(), help="Root directory")

    args = parser.parse_args()

    global ROOT, WEB_DIR, OUT_DIR, UPLOADS_DIR, JOBS_DIR, GENERATOR_EXE, MODELS_DIR

    ROOT = args.root.resolve()

    WEB_DIR = Path(__file__).resolve().parent / "web"

    OUT_DIR = ROOT / "out"

    UPLOADS_DIR = ROOT / "uploads"

    JOBS_DIR = ROOT / "jobs"

    GENERATOR_EXE = ROOT / "h3-ncnn-vulkan.exe"

    MODELS_DIR = ROOT / "models"

    for d in (OUT_DIR, UPLOADS_DIR, JOBS_DIR):
        d.mkdir(parents=True, exist_ok=True)

    state = State(ROOT)

    worker = JobWorker(state, ROOT)

    state.worker = worker  # отмена running-джоба завершает процесс сразу

    DashboardHandler.state = state

    DashboardHandler.worker = worker

    DashboardHandler.root = ROOT

    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)

    print(
        f"h3-dashboard listening on http://{args.host}:{args.port} (mock={MOCK_MODE})",
        flush=True,
    )

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        pass

    finally:
        worker.stop()

        server.server_close()

        print("Server stopped", flush=True)


if __name__ == "__main__":
    main()
