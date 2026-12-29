#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""РЕШУ ВсОШ.ИИ — портал подготовки к ВсОШ по искусственному интеллекту.

Идеология вдохновлена «Решу ЕГЭ» (sdamgia.ru): каталог заданий, варианты,
тренажёр, личная статистика. Доступ — по регистрации.
"""
import io
import json
import mimetypes
import os
import random
import re
import shutil
import sqlite3
import uuid
import zipfile
from datetime import datetime
from functools import wraps

from flask import (Flask, abort, g, jsonify, redirect, render_template, request,
                   send_file, session)
from markupsafe import Markup
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "app.db")
UP_DIR = os.path.join(DATA_DIR, "uploads")
DRAFTS_DIR = os.path.join(DATA_DIR, "drafts")
EXAMPLES_DIR = os.path.join(BASE_DIR, "examples")

for _d in (DATA_DIR, UP_DIR, DRAFTS_DIR, EXAMPLES_DIR):
    os.makedirs(_d, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 160 * 1024 * 1024
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["JSON_AS_ASCII"] = False


def _load_secret_key():
    path = os.path.join(DATA_DIR, ".secret_key")
    if os.path.exists(path):
        return open(path, "rb").read()
    key = os.urandom(32).hex().encode()
    with open(path, "wb") as fh:
        fh.write(key)
    return key


app.secret_key = _load_secret_key()

# --------------------------------------------------------------------------
# Регулярки и константы
# --------------------------------------------------------------------------
TASK_FILE_RE = re.compile(r"^task[-_ ]?(\d+)\.txt$", re.I)
ANSWER_KEY_RE = re.compile(r"^task[-_ ]?(\d+)$", re.I)
FILE_REF_RE = re.compile(r'\{\s*"file"\s*:\s*"([^"]+)"\s*\}')
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif"}
SIZES = {"KB": 1024, "MB": 1024 * 1024}

SOURCE_LABELS = {"folder": "папка", "zip": "zip-архив", "pdf": "PDF", "manual": "вручную"}


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def fmt_date(s):
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").strftime("%d.%m.%Y")
    except Exception:
        return s or ""


def is_image(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in IMAGE_EXT:
        return True
    mt = mimetypes.guess_type(name)[0] or ""
    return mt.startswith("image/")


def human_size(n):
    n = int(n or 0)
    if n < 1024:
        return f"{n} Б"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} КБ"
    return f"{n / 1024 / 1024:.1f} МБ"


def decode_text(b):
    for enc in ("utf-8-sig", "utf-8", "cp1251", "koi8-r"):
        try:
            return b.decode(enc)
        except Exception:
            continue
    return b.decode("utf-8", errors="replace")


def safe_name(name):
    """Безопасное имя вложения (без .. и ведущих слэшей)."""
    parts = []
    for seg in str(name).replace("\\", "/").split("/"):
        seg = seg.strip()
        if not seg or seg in (".", ".."):
            continue
        parts.append(seg)
    return "/".join(parts) or "file"


def strip_file_tokens(text):
    """Текст без разметки {"file":"..."} — для превью и промптов."""
    return FILE_REF_RE.sub(lambda m: f"[файл: {m.group(1)}]", text or "")


def preview_text(text, n=120):
    t = re.sub(r"\s+", " ", strip_file_tokens(text or "")).strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


# --------------------------------------------------------------------------
# База данных
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS variants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    source TEXT NOT NULL DEFAULT 'folder',
    has_answers INTEGER NOT NULL DEFAULT 0,
    pdf_name TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id INTEGER,
    number INTEGER,
    text TEXT NOT NULL,
    answer TEXT,
    created_by INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant_id INTEGER,
    task_id INTEGER,
    name TEXT NOT NULL,
    stored TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    mime TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS modules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT DEFAULT '',
    created_by INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS module_tasks (
    module_id INTEGER NOT NULL,
    task_id INTEGER NOT NULL,
    PRIMARY KEY (module_id, task_id)
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    task_id INTEGER NOT NULL,
    answer TEXT DEFAULT '',
    is_correct INTEGER NOT NULL DEFAULT 0,
    self_checked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS drafts (
    id TEXT PRIMARY KEY,
    user_id INTEGER,
    kind TEXT DEFAULT 'folder',
    data TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attempts_user ON attempts(user_id, task_id);
CREATE INDEX IF NOT EXISTS idx_tasks_variant ON tasks(variant_id, number);
CREATE INDEX IF NOT EXISTS idx_files_variant ON files(variant_id);
CREATE INDEX IF NOT EXISTS idx_files_task ON files(task_id);
"""


def db_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_schema(conn):
    conn.executescript(SCHEMA)
    conn.commit()


def get_db():
    if "db" not in g:
        g.db = db_connect()
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# --------------------------------------------------------------------------
# Разбор загруженных файлов (папка / zip / pdf)
# --------------------------------------------------------------------------
def parse_entries(entries, default_title="Новый вариант", kind="folder"):
    """entries: [(original_path, bytes)]. Возвращает draft-data (dict)."""
    warnings = []
    clean = []
    folder_hint = None
    for path, data in entries:
        p = str(path or "").replace("\\", "/").strip()
        while p.startswith("./"):
            p = p[2:]
        p = p.lstrip("/")
        if not p or p.endswith("/"):
            continue
        low = p.lower()
        if low.startswith("__macosx/") or os.path.basename(low) == ".ds_store" or "/." in "/" + low:
            continue
        clean.append([p, data])

    # Общий корневой каталог (папка варианта) — снимаем
    if clean and all("/" in c[0] for c in clean):
        first = clean[0][0].split("/")[0]
        if all(c[0].split("/")[0] == first for c in clean):
            folder_hint = first
            for c in clean:
                c[0] = c[0].split("/", 1)[1]

    task_texts, answers, meta, attach, others = {}, {}, {}, [], []
    for p, b in clean:
        segs = p.split("/")
        base = segs[-1]
        low_dirs = [s.lower() for s in segs[:-1]]

        if "files" in low_dirs:  # вложения из папки files/
            i = low_dirs.index("files")
            attach.append((safe_name("/".join(segs[i + 1:])), p, b))
            continue

        tm = TASK_FILE_RE.match(base)
        if tm:
            n = int(tm.group(1))
            if n in task_texts:
                warnings.append(f"Файл задания №{n} встречается дважды — использован первый.")
            else:
                task_texts[n] = decode_text(b).strip()
            continue

        if base.lower() in ("meta.json", "variant.json"):
            try:
                m = json.loads(decode_text(b))
                if isinstance(m, dict):
                    for k in ("title", "description"):
                        if isinstance(m.get(k), str) and m[k].strip():
                            meta[k] = m[k].strip()
            except Exception:
                warnings.append(f"Не удалось прочитать {base} — пропущен.")
            continue

        if base.lower().endswith(".json"):
            try:
                d = json.loads(decode_text(b))
            except Exception:
                warnings.append(f"Файл {base} не является корректным JSON — пропущен.")
                continue
            if not isinstance(d, dict):
                warnings.append(f"Файл {base}: ожидался объект вида {{\"task-1\": \"ответ\"}} — пропущен.")
                continue
            for k, v in d.items():
                mm = ANSWER_KEY_RE.match(str(k).strip())
                if not mm:
                    continue
                n = int(mm.group(1))
                if isinstance(v, (list, tuple)):
                    v = "; ".join(str(x) for x in v)
                elif isinstance(v, dict):
                    warnings.append(f"Ответ задания №{n} имеет неверный формат — пропущен.")
                    continue
                elif v is None:
                    continue
                answers[n] = str(v).strip()
            continue

        others.append((p, b))

    # Файлы вне files/, на которые есть ссылка {"file": "..."} в текстах
    refs_all = set()
    for t in task_texts.values():
        refs_all.update(FILE_REF_RE.findall(t))
    for p, b in others:
        an = os.path.basename(p)
        if an in refs_all:
            attach.append((an, p, b))

    # Дубликаты имён вложений
    seen_names = {}
    files = []
    for i, (an, orig, b) in enumerate(attach):
        name = an
        if name in seen_names:
            stem, ext = os.path.splitext(name)
            name = f"{stem} ({seen_names[an] + 1}){ext}"
            warnings.append(f"Вложение «{an}» встречается дважды — переименовано в «{name}».")
        seen_names[an] = seen_names.get(an, 0) + 1
        files.append({
            "key": str(i),
            "attach_name": name,
            "orig": orig,
            "size": len(b),
            "is_image": is_image(name),
        })

    names = set()
    for f in files:
        names.add(f["attach_name"])
        names.add(os.path.basename(f["attach_name"]))

    tasks = []
    for n in sorted(set(task_texts) | set(answers)):
        text = task_texts.get(n, "").strip()
        if not text:
            if n in answers:
                warnings.append(f"Есть ответ для задания №{n}, но нет файла task-{n}.txt — задание пропущено.")
            continue
        refs = FILE_REF_RE.findall(text)
        missing = sorted({r for r in refs if r not in names and os.path.basename(r) not in names})
        tasks.append({
            "number": n,
            "text": text,
            "answer": answers.get(n),
            "refs": refs,
            "missing": missing,
        })

    if not tasks:
        raise ValueError(
            "В загруженных файлах не найдено ни одного задания. "
            "Нужны файлы вида task-1.txt, task-2.txt … (или PDF с текстом заданий)."
        )

    if files:
        unused = [f["attach_name"] for f in files
                  if f["attach_name"] not in refs_all and os.path.basename(f["attach_name"]) not in refs_all]
        if unused:
            warnings.append("Файлы из files/ не упомянуты в текстах заданий: "
                            + ", ".join(unused[:8]) + ("…" if len(unused) > 8 else ""))

    title = meta.get("title") or default_title or "Новый вариант"
    description = meta.get("description") or ""

    return {
        "kind": kind,
        "title": title,
        "description": description,
        "tasks": tasks,
        "files": files,
        "warnings": warnings,
        "pdf": None,
        "folder_hint": folder_hint,
    }


PDF_SPLIT_PATTERNS = [
    r"(?im)^\s*Задание\s*[№#]?\s*(\d+)\s*[.:)]?",
    r"(?im)^\s*Задача\s*[№#]?\s*(\d+)\s*[.:)]?",
    r"(?m)^\s*№\s*(\d+)\s*[.:)]?",
    r"(?m)^\s*(\d{1,2})\s*[.)]\s+",
]


def split_pdf_text(text):
    """Эвристически режет текст PDF на задания. Возвращает (tasks, warning)."""
    text = (text or "").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    for pat in PDF_SPLIT_PATTERNS:
        ms = list(re.finditer(pat, text))
        if len(ms) < 2:
            continue
        nums = [int(m.group(1)) for m in ms]
        if len(set(nums)) < max(2, len(nums) // 2 + 1):
            continue
        if nums != sorted(nums):
            continue
        tasks = []
        for i, m in enumerate(ms):
            end = ms[i + 1].start() if i + 1 < len(ms) else len(text)
            body = text[m.end():end].strip()
            if body:
                tasks.append({"number": nums[i], "text": body, "answer": None,
                              "refs": [], "missing": []})
        if tasks:
            intro = text[: ms[0].start()].strip()
            warn = None
            if len(intro) > 40:
                warn = ("Текст до первого задания (инструкция) не включён в вариант: "
                        + preview_text(intro, 90))
            return tasks, warn

    # Не удалось разбить — одно задание целиком
    return ([{"number": 1, "text": text.strip(), "answer": None, "refs": [], "missing": []}],
            "Не удалось автоматически разбить текст на задания — получилось одно задание. "
            "Отредактируйте тексты вручную (можно добавить задания кнопкой «+»).")


def extract_pdf_text(data):
    if PdfReader is None:
        raise ValueError("На сервере не установлен модуль pypdf — разбор PDF недоступен.")
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise ValueError("PDF защищён паролем — снимите защиту и загрузите снова.")
        parts = []
        for page in reader.pages:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                parts.append("")
        text = "\n\n".join(parts).strip()
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"Не удалось прочитать PDF: {exc}")
    if len(text) < 20:
        raise ValueError(
            "В PDF не найден текстовый слой (похоже, это скан или фото). "
            "Такой файл нельзя разобрать автоматически — загрузите задания текстом (папкой)."
        )
    return text


# --------------------------------------------------------------------------
# Хранение черновиков и публикация
# --------------------------------------------------------------------------
def build_raw_map(data, entries):
    """Сопоставляет вложения черновика с содержимым загруженных файлов.
    Возвращает {key: bytes}."""
    raw_map = {}
    by_base = {}
    for p, b in entries:
        by_base.setdefault(os.path.basename(str(p).replace("\\", "/")), []).append((p, b))
    for f in data.get("files") or []:
        orig = f.get("orig") or ""
        match = None
        for p, b in entries:
            if p == orig:
                match = b
                break
        if match is None:
            cands = (by_base.get(os.path.basename(f.get("attach_name") or ""))
                     or by_base.get(os.path.basename(orig)))
            if cands:
                match = cands[0][1]
        if match is not None:
            raw_map[f["key"]] = match
    return raw_map


def save_draft(conn, user_id, draft_data, raw_map):
    """raw_map: {key: bytes} — содержимое вложений."""
    did = uuid.uuid4().hex[:12]
    ddir = os.path.join(DRAFTS_DIR, did)
    os.makedirs(ddir, exist_ok=True)
    for key, b in raw_map.items():
        with open(os.path.join(ddir, str(key)), "wb") as fh:
            fh.write(b)
    conn.execute("INSERT INTO drafts (id, user_id, kind, data, created_at) VALUES (?,?,?,?,?)",
                 (did, user_id, draft_data.get("kind", "folder"), json.dumps(draft_data, ensure_ascii=False), now_str()))
    conn.commit()
    return did


def load_draft(conn, did):
    row = conn.execute("SELECT * FROM drafts WHERE id=?", (did,)).fetchone()
    if not row:
        return None, None
    return row, json.loads(row["data"])


def delete_draft(conn, did):
    conn.execute("DELETE FROM drafts WHERE id=?", (did,))
    conn.commit()
    shutil.rmtree(os.path.join(DRAFTS_DIR, did), ignore_errors=True)


def store_file_bytes(conn, attach_name, data, variant_id=None, task_id=None):
    ext = os.path.splitext(attach_name)[1][:16]
    stored_rel = f"v/{uuid.uuid4().hex}{ext}" if variant_id else f"t/{uuid.uuid4().hex}{ext}"
    full = os.path.join(UP_DIR, stored_rel)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as fh:
        fh.write(data)
    mime = mimetypes.guess_type(attach_name)[0] or "application/octet-stream"
    conn.execute(
        "INSERT INTO files (variant_id, task_id, name, stored, size, mime, created_at) VALUES (?,?,?,?,?,?,?)",
        (variant_id, task_id, attach_name, stored_rel, len(data), mime, now_str()),
    )
    return conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]


def publish_variant(conn, user_id, draft_id, draft_data, title, description, module_ids,
                    variant_id=None):
    """Создаёт (или полностью пересоздаёт) вариант по черновику."""
    title = (title or "").strip() or draft_data.get("title") or "Вариант"
    description = (description or "").strip()
    payload_tasks = [t for t in (draft_data.get("tasks") or []) if (t.get("text") or "").strip()]
    if not payload_tasks:
        raise ValueError("Нет ни одного задания с текстом.")

    if variant_id:
        old = conn.execute("SELECT * FROM variants WHERE id=?", (variant_id,)).fetchone()
        if not old:
            raise ValueError("Вариант не найден.")
        # Прогресс и старые задания/файлы удаляем
        conn.execute("DELETE FROM attempts WHERE task_id IN (SELECT id FROM tasks WHERE variant_id=?)", (variant_id,))
        conn.execute("DELETE FROM module_tasks WHERE task_id IN (SELECT id FROM tasks WHERE variant_id=?)", (variant_id,))
        for frow in conn.execute("SELECT stored FROM files WHERE variant_id=?", (variant_id,)).fetchall():
            try:
                os.remove(os.path.join(UP_DIR, frow["stored"]))
            except OSError:
                pass
        conn.execute("DELETE FROM files WHERE variant_id=?", (variant_id,))
        conn.execute("DELETE FROM tasks WHERE variant_id=?", (variant_id,))
        conn.execute("UPDATE variants SET title=?, description=?, source=?, has_answers=?, pdf_name=NULL WHERE id=?",
                     (title, description, draft_data.get("kind", old["source"]), 0, variant_id))
        vid = variant_id
    else:
        cur = conn.execute(
            "INSERT INTO variants (title, description, source, has_answers, created_by, created_at) VALUES (?,?,?,?,?,?)",
            (title, description, draft_data.get("kind", "folder"), 0, user_id, now_str()),
        )
        vid = cur.lastrowid

    # Задания
    any_answer = False
    task_ids = []
    for i, t in enumerate(payload_tasks, start=1):
        ans = (t.get("answer") or "").strip() if isinstance(t.get("answer"), str) else t.get("answer")
        ans = str(ans).strip() if ans not in (None, "") else None
        if ans:
            any_answer = True
        cur = conn.execute(
            "INSERT INTO tasks (variant_id, number, text, answer, created_by, created_at) VALUES (?,?,?,?,?,?)",
            (vid, i, str(t.get("text") or "").strip(), ans, user_id, now_str()),
        )
        task_ids.append(cur.lastrowid)

    # Файлы из черновика
    draft_dir = os.path.join(DRAFTS_DIR, draft_id)
    file_names = set()
    for f in draft_data.get("files") or []:
        src = os.path.join(draft_dir, str(f.get("key")))
        if not os.path.exists(src):
            continue
        with open(src, "rb") as fh:
            b = fh.read()
        store_file_bytes(conn, safe_name(f.get("attach_name") or "file"), b, variant_id=vid)
        file_names.add(f.get("attach_name"))

    # PDF-источник
    pdf_name = draft_data.get("pdf")
    if pdf_name and pdf_name in file_names:
        conn.execute("UPDATE variants SET pdf_name=? WHERE id=?", (pdf_name, vid))

    conn.execute("UPDATE variants SET has_answers=? WHERE id=?", (1 if any_answer else 0, vid))

    # Привязка к модулям
    mids = [int(m) for m in (module_ids or []) if str(m).isdigit()]
    for tid in task_ids:
        for mid in mids:
            conn.execute("INSERT OR IGNORE INTO module_tasks (module_id, task_id) VALUES (?,?)", (mid, tid))
    conn.commit()
    return vid, task_ids


# --------------------------------------------------------------------------
# Аутентификация
# --------------------------------------------------------------------------
def load_user():
    uid = session.get("uid")
    if not uid:
        return None
    row = g.db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return row


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if g.user is None:
            if request.path.startswith("/api/"):
                return jsonify(error="Требуется вход"), 401
            return redirect("/")
        return fn(*args, **kwargs)
    return wrapper


def can_edit(user, created_by):
    if not user:
        return False
    return bool(user["is_admin"]) or (created_by is not None and created_by == user["id"])


app.jinja_env.globals["can_edit"] = can_edit
app.jinja_env.globals["human_size"] = human_size
app.jinja_env.globals["bool"] = bool


def ru_plural(n, one, few, many):
    try:
        n = abs(int(n))
    except Exception:
        n = 0
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


app.jinja_env.globals["plural"] = ru_plural


@app.context_processor
def inject_globals():
    modules = []
    if "db" in g and g.db is not None:
        try:
            modules = [dict(r) for r in g.db.execute("SELECT id, title FROM modules ORDER BY id").fetchall()]
        except Exception:
            modules = []
    return {"user": g.get("user"), "APP_MODULES": modules}


@app.before_request
def before_request():
    g.db = get_db()
    g.user = load_user()


# --------------------------------------------------------------------------
# Проверка ответов
# --------------------------------------------------------------------------
def norm_ans(s):
    s = (s or "").strip().lower().replace("ё", "е").replace("\u00a0", " ")
    s = re.sub(r"\s+", " ", s).strip(" .;,")
    return s


def answer_matches(user_answer, expected):
    if user_answer is None or expected is None:
        return False
    alts = [a.strip() for a in re.split(r"\s*[;|]\s*", str(expected)) if a.strip()] or [str(expected)]
    nu = norm_ans(user_answer)
    for a in alts:
        if nu == norm_ans(a):
            return True
        try:
            if abs(float(nu.replace(",", ".")) - float(norm_ans(a).replace(",", "."))) < 1e-9:
                return True
        except Exception:
            pass
    return False


# --------------------------------------------------------------------------
# Рендер текста задания
# --------------------------------------------------------------------------
def files_index_for(variant_id=None, task_id=None):
    if variant_id is not None:
        rows = g.db.execute("SELECT * FROM files WHERE variant_id=?", (variant_id,)).fetchall()
    elif task_id is not None:
        rows = g.db.execute("SELECT * FROM files WHERE task_id=?", (task_id,)).fetchall()
    else:
        rows = []
    idx = {}
    for r in rows:
        d = {"id": r["id"], "name": r["name"], "is_image": is_image(r["name"])}
        idx[r["name"]] = d
        idx.setdefault(os.path.basename(r["name"]), d)
    return idx


def render_task_text(text, fidx):
    parts = []
    pos = 0
    for m in FILE_REF_RE.finditer(text or ""):
        parts.append(("t", text[pos:m.start()]))
        parts.append(("f", m.group(1)))
        pos = m.end()
    parts.append(("t", (text or "")[pos:]))

    out = []
    for kind, val in parts:
        if kind == "t":
            out.append(str(Markup.escape(val)))
        else:
            f = fidx.get(val) or fidx.get(os.path.basename(val))
            if not f:
                out.append(f'<span class="file-missing" title="Файл не найден">⚠ файл «{Markup.escape(val)}» не найден</span>')
            elif f["is_image"]:
                out.append(
                    f'<a class="task-image" href="/f/{f["id"]}" target="_blank" rel="noopener">'
                    f'<img src="/f/{f["id"]}" alt="{Markup.escape(val)}" loading="lazy"></a>'
                )
            else:
                out.append(
                    f'<a class="file-chip" href="/f/{f["id"]}"><span>📎</span>{Markup.escape(val)}</a>'
                )
    joined = "".join(out)
    blocks = re.split(r"\n\s*\n", joined)
    html = "".join("<p>" + b.replace("\n", "<br>") + "</p>" for b in blocks if b.strip())
    return str(Markup(html))


def task_html(task_row):
    vid = task_row["variant_id"]
    fidx = files_index_for(variant_id=vid) if vid else files_index_for(task_id=task_row["id"])
    return render_task_text(task_row["text"], fidx)


# --------------------------------------------------------------------------
# Вспомогательные выборки
# --------------------------------------------------------------------------
def my_status_map(conn, user_id):
    """task_id -> 'correct' | 'wrong' (любая верная попытка = решено верно)."""
    rows = conn.execute(
        "SELECT task_id, MAX(is_correct) AS c, COUNT(*) AS n FROM attempts WHERE user_id=? GROUP BY task_id",
        (user_id,),
    ).fetchall()
    return {r["task_id"]: ("correct" if r["c"] else "wrong") for r in rows}


def build_task_rows(conn, user_id, module_id=None, q=None):
    conds, args = [], []
    if module_id:
        conds.append("t.id IN (SELECT task_id FROM module_tasks WHERE module_id=?)")
        args.append(module_id)
    if q:
        conds.append("(t.text LIKE ? OR v.title LIKE ?)")
        args += ["%" + q + "%", "%" + q + "%"]
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    rows = conn.execute(
        f"""SELECT t.id, t.number, t.text, t.answer, t.variant_id, v.title AS variant_title
            FROM tasks t LEFT JOIN variants v ON v.id = t.variant_id
            {where}
            ORDER BY CASE WHEN t.variant_id IS NULL THEN 0 ELSE 1 END, t.variant_id, t.number, t.id""",
        args,
    ).fetchall()
    status = my_status_map(conn, user_id)
    mod_rows = conn.execute(
        "SELECT mt.task_id, m.id AS mid, m.title FROM module_tasks mt JOIN modules m ON m.id = mt.module_id"
    ).fetchall()
    mods = {}
    for r in mod_rows:
        mods.setdefault(r["task_id"], []).append({"id": r["mid"], "title": r["title"]})
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "number": r["number"],
            "variant_id": r["variant_id"],
            "variant_title": r["variant_title"],
            "preview": preview_text(r["text"], 140),
            "has_answer": bool((r["answer"] or "").strip()),
            "status": status.get(r["id"], ""),
            "modules": mods.get(r["id"], []),
            "url": (f"/variants/{r['variant_id']}?task={r['number']}" if r["variant_id"] else f"/task/{r['id']}"),
        })
    return out


# --------------------------------------------------------------------------
# Страницы
# --------------------------------------------------------------------------
@app.get("/")
def index():
    if g.user:
        conn = g.db
        counts = {
            "variants": conn.execute("SELECT COUNT(*) c FROM variants").fetchone()["c"],
            "tasks": conn.execute("SELECT COUNT(*) c FROM tasks").fetchone()["c"],
            "modules": conn.execute("SELECT COUNT(*) c FROM modules").fetchone()["c"],
            "users": conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"],
        }
        my = {
            "attempts": conn.execute("SELECT COUNT(*) c FROM attempts WHERE user_id=?", (g.user["id"],)).fetchone()["c"],
            "correct": conn.execute("SELECT COUNT(*) c FROM attempts WHERE user_id=? AND is_correct=1", (g.user["id"],)).fetchone()["c"],
            "solved": conn.execute(
                "SELECT COUNT(DISTINCT task_id) c FROM attempts WHERE user_id=? AND is_correct=1", (g.user["id"],)
            ).fetchone()["c"],
        }
        latest_variants = conn.execute(
            """SELECT v.*, (SELECT COUNT(*) FROM tasks t WHERE t.variant_id=v.id) AS n_tasks
               FROM variants v ORDER BY v.id DESC LIMIT 5"""
        ).fetchall()
        mods = conn.execute(
            """SELECT m.*, (SELECT COUNT(*) FROM module_tasks mt WHERE mt.module_id=m.id) AS n_tasks
               FROM modules m ORDER BY m.id"""
        ).fetchall()
        status = my_status_map(conn, g.user["id"])
        mod_stats = []
        for m in mods:
            tids = [r["task_id"] for r in conn.execute(
                "SELECT task_id FROM module_tasks WHERE module_id=?", (m["id"],)).fetchall()]
            done = sum(1 for t in tids if t in status)
            good = sum(1 for t in tids if status.get(t) == "correct")
            mod_stats.append({**dict(m), "done": done, "good": good})
        recent = conn.execute(
            """SELECT a.*, t.text AS ttext, t.number AS tnumber, t.variant_id AS tvid, v.title AS vtitle
               FROM attempts a JOIN tasks t ON t.id=a.task_id LEFT JOIN variants v ON v.id=t.variant_id
               WHERE a.user_id=? ORDER BY a.id DESC LIMIT 5""",
            (g.user["id"],),
        ).fetchall()
        return render_template("home.html", active="home", counts=counts, my=my,
                               latest_variants=latest_variants, mod_stats=mod_stats,
                               recent=recent, preview_text=preview_text, fmt_date=fmt_date)
    counts = {
        "variants": g.db.execute("SELECT COUNT(*) c FROM variants").fetchone()["c"],
        "tasks": g.db.execute("SELECT COUNT(*) c FROM tasks").fetchone()["c"],
        "modules": g.db.execute("SELECT COUNT(*) c FROM modules").fetchone()["c"],
        "users": g.db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"],
    }
    return render_template("landing.html", counts=counts)


@app.post("/api/register")
def api_register():
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()
    email = (d.get("email") or "").strip().lower()
    password = d.get("password") or ""
    if len(name) < 2:
        return jsonify(error="Укажите имя (минимум 2 символа)."), 400
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify(error="Некорректный email."), 400
    if len(password) < 6:
        return jsonify(error="Пароль должен быть не короче 6 символов."), 400
    if g.db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
        return jsonify(error="Пользователь с таким email уже зарегистрирован."), 400
    is_first = g.db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] == 0
    cur = g.db.execute(
        "INSERT INTO users (name, email, password_hash, is_admin, created_at) VALUES (?,?,?,?,?)",
        (name, email, generate_password_hash(password, method='pbkdf2:sha256', salt_length=16), 1 if is_first else 0, now_str()),
    )
    g.db.commit()
    session["uid"] = cur.lastrowid
    return jsonify(ok=True, is_admin=is_first)


@app.post("/api/login")
def api_login():
    d = request.get_json(silent=True) or {}
    email = (d.get("email") or "").strip().lower()
    password = d.get("password") or ""
    row = g.db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    if not row or not check_password_hash(row["password_hash"], password):
        return jsonify(error="Неверный email или пароль."), 400
    session["uid"] = row["id"]
    return jsonify(ok=True)


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/")


# ------------------------------- Варианты ---------------------------------
@app.get("/variants")
@login_required
def variants_page():
    rows = g.db.execute(
        """SELECT v.*, u.name AS author,
                  (SELECT COUNT(*) FROM tasks t WHERE t.variant_id=v.id) AS n_tasks
           FROM variants v LEFT JOIN users u ON u.id=v.created_by
           ORDER BY v.id DESC"""
    ).fetchall()
    status = my_status_map(g.db, g.user["id"])
    items = []
    for r in rows:
        tids = [x["id"] for x in g.db.execute("SELECT id FROM tasks WHERE variant_id=?", (r["id"],)).fetchall()]
        solved = sum(1 for t in tids if t in status)
        good = sum(1 for t in tids if status.get(t) == "correct")
        items.append({**dict(r), "solved": solved, "good": good})
    return render_template("variants.html", active="variants", variants=items,
                           source_labels=SOURCE_LABELS, fmt_date=fmt_date)


@app.get("/variants/<int:vid>")
@login_required
def variant_page(vid):
    conn = g.db
    variant = conn.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone()
    if not variant:
        abort(404)
    author = None
    if variant["created_by"]:
        a = conn.execute("SELECT name FROM users WHERE id=?", (variant["created_by"],)).fetchone()
        author = a["name"] if a else None
    task_rows = conn.execute(
        "SELECT * FROM tasks WHERE variant_id=? ORDER BY number, id", (vid,)
    ).fetchall()
    if not task_rows:
        abort(404)

    tasks = []
    for r in task_rows:
        tasks.append({
            "id": r["id"], "number": r["number"], "text": r["text"],
            "answer": (r["answer"] or "").strip(),
            "has_answer": bool((r["answer"] or "").strip()),
            "html": task_html(r),
        })

    # Прогресс пользователя
    tids = [t["id"] for t in tasks]
    ph = ",".join("?" * len(tids))
    att = conn.execute(
        f"SELECT task_id, MAX(is_correct) c, COUNT(*) n FROM attempts WHERE user_id=? AND task_id IN ({ph}) GROUP BY task_id",
        [g.user["id"]] + tids,
    ).fetchall()
    status_by_id = {r["task_id"]: ("correct" if r["c"] else "wrong") for r in att}
    statuses = {t["number"]: status_by_id.get(t["id"], "") for t in tasks}
    solved_n = sum(1 for t in tasks if t["id"] in status_by_id)
    correct_n = sum(1 for t in tasks if status_by_id.get(t["id"]) == "correct")

    # Текущее задание
    cur_num = None
    try:
        cur_num = int(request.args.get("task")) if request.args.get("task") else None
    except ValueError:
        cur_num = None
    cur_idx = 0
    if cur_num is not None:
        for i, t in enumerate(tasks):
            if t["number"] == cur_num:
                cur_idx = i
                break
    else:
        for i, t in enumerate(tasks):
            if not statuses.get(t["number"]):
                cur_idx = i
                break
    cur = tasks[cur_idx]
    prev_t = tasks[cur_idx - 1] if cur_idx > 0 else None
    next_t = tasks[cur_idx + 1] if cur_idx + 1 < len(tasks) else None

    last = conn.execute(
        "SELECT * FROM attempts WHERE user_id=? AND task_id=? ORDER BY id DESC LIMIT 1",
        (g.user["id"], cur["id"]),
    ).fetchone()

    pdf_file = None
    if variant["pdf_name"]:
        fr = conn.execute("SELECT * FROM files WHERE variant_id=? AND name=?",
                          (vid, variant["pdf_name"])).fetchone()
        if fr:
            pdf_file = {"id": fr["id"], "name": fr["name"]}

    return render_template(
        "variant.html", active="variants", variant=variant, author=author, tasks=tasks, cur=cur,
        cur_idx=cur_idx, prev_t=prev_t, next_t=next_t, statuses=statuses,
        solved_n=solved_n, correct_n=correct_n, pdf_file=pdf_file,
        last_attempt=last, can_editor=can_edit(g.user, variant["created_by"]),
        source_labels=SOURCE_LABELS, fmt_date=fmt_date, strip_file_tokens=strip_file_tokens,
    )


# ------------------------------- Каталог ----------------------------------
@app.get("/catalog")
@login_required
def catalog_page():
    conn = g.db
    q = (request.args.get("q") or "").strip()[:100]
    module_id = request.args.get("module", type=int)
    mods = conn.execute(
        """SELECT m.*, (SELECT COUNT(*) FROM module_tasks mt WHERE mt.module_id=m.id) AS n_tasks
           FROM modules m ORDER BY m.id"""
    ).fetchall()
    status = my_status_map(conn, g.user["id"])
    mod_cards = []
    for m in mods:
        tids = [r["task_id"] for r in conn.execute(
            "SELECT task_id FROM module_tasks WHERE module_id=?", (m["id"],)).fetchall()]
        mod_cards.append({
            **dict(m),
            "done": sum(1 for t in tids if t in status),
            "good": sum(1 for t in tids if status.get(t) == "correct"),
        })
    tasks = build_task_rows(conn, g.user["id"], module_id=module_id, q=q or None)
    return render_template("catalog.html", active="catalog", modules=mod_cards,
                           tasks=tasks, q=q, module_filter=module_id)


@app.get("/modules/<int:mid>")
@login_required
def module_page(mid):
    conn = g.db
    module = conn.execute("SELECT * FROM modules WHERE id=?", (mid,)).fetchone()
    if not module:
        abort(404)
    tasks = build_task_rows(conn, g.user["id"], module_id=mid)
    total = len(tasks)
    done = sum(1 for t in tasks if t["status"])
    good = sum(1 for t in tasks if t["status"] == "correct")
    return render_template("module.html", active="catalog", module=module, tasks=tasks,
                           total=total, done=done, good=good,
                           can_editor=can_edit(g.user, module["created_by"]))


# ------------------------------- Тренажёр ---------------------------------
@app.get("/trainer")
@login_required
def trainer_page():
    conn = g.db
    module = None
    mid = request.args.get("module", type=int)
    if mid:
        module = conn.execute("SELECT * FROM modules WHERE id=?", (mid,)).fetchone()
        if not module:
            abort(404)
        pool_n = conn.execute("SELECT COUNT(*) c FROM module_tasks WHERE module_id=?", (mid,)).fetchone()["c"]
    else:
        pool_n = conn.execute("SELECT COUNT(*) c FROM tasks WHERE text != ''").fetchone()["c"]

    mods = conn.execute(
        """SELECT m.*, (SELECT COUNT(*) FROM module_tasks mt WHERE mt.module_id=m.id) AS n_tasks
           FROM modules m ORDER BY m.id"""
    ).fetchall()
    status = my_status_map(conn, g.user["id"])
    mod_cards = []
    for m in mods:
        tids = [r["task_id"] for r in conn.execute(
            "SELECT task_id FROM module_tasks WHERE module_id=?", (m["id"],)).fetchall()]
        mod_cards.append({
            **dict(m),
            "done": sum(1 for t in tids if t in status),
            "good": sum(1 for t in tids if status.get(t) == "correct"),
        })
    return render_template("trainer.html", active="trainer", trainer_module=module,
                           pool_n=pool_n, modules=mod_cards)


# ------------------------------- Статистика -------------------------------
@app.get("/stats")
@login_required
def stats_page():
    conn = g.db
    uid = g.user["id"]
    total = conn.execute("SELECT COUNT(*) c FROM attempts WHERE user_id=?", (uid,)).fetchone()["c"]
    correct = conn.execute("SELECT COUNT(*) c FROM attempts WHERE user_id=? AND is_correct=1", (uid,)).fetchone()["c"]
    solved_tasks = conn.execute(
        "SELECT COUNT(DISTINCT task_id) c FROM attempts WHERE user_id=? AND is_correct=1", (uid,)).fetchone()["c"]
    touched = conn.execute("SELECT COUNT(DISTINCT task_id) c FROM attempts WHERE user_id=?", (uid,)).fetchone()["c"]
    acc = round(100 * correct / total) if total else 0

    status = my_status_map(conn, uid)
    mod_rows = []
    for m in conn.execute("SELECT * FROM modules ORDER BY id").fetchall():
        tids = [r["task_id"] for r in conn.execute(
            "SELECT task_id FROM module_tasks WHERE module_id=?", (m["id"],)).fetchall()]
        mod_rows.append({
            "id": m["id"], "title": m["title"], "total": len(tids),
            "done": sum(1 for t in tids if t in status),
            "good": sum(1 for t in tids if status.get(t) == "correct"),
            "pct": round(100 * sum(1 for t in tids if status.get(t) == "correct") / len(tids)) if tids else 0,
        })
    var_rows = []
    for v in conn.execute("SELECT * FROM variants ORDER BY id DESC").fetchall():
        tids = [r["id"] for r in conn.execute("SELECT id FROM tasks WHERE variant_id=?", (v["id"],)).fetchall()]
        var_rows.append({
            "id": v["id"], "title": v["title"], "total": len(tids),
            "done": sum(1 for t in tids if t in status),
            "good": sum(1 for t in tids if status.get(t) == "correct"),
            "pct": round(100 * sum(1 for t in tids if status.get(t) == "correct") / len(tids)) if tids else 0,
        })
    recent = conn.execute(
        """SELECT a.*, t.text AS ttext, t.number AS tnumber, t.variant_id AS tvid, v.title AS vtitle
           FROM attempts a JOIN tasks t ON t.id=a.task_id LEFT JOIN variants v ON v.id=t.variant_id
           WHERE a.user_id=? ORDER BY a.id DESC LIMIT 15""",
        (uid,),
    ).fetchall()
    return render_template("stats.html", active="stats", total=total, correct=correct,
                           solved_tasks=solved_tasks, touched=touched, acc=acc,
                           mod_rows=mod_rows, var_rows=var_rows, recent=recent,
                           preview_text=preview_text, fmt_date=fmt_date)


# ------------------------------- Отдельное задание -------------------------
@app.get("/task/<int:tid>")
@login_required
def task_page(tid):
    conn = g.db
    task = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task:
        abort(404)
    if task["variant_id"]:
        return redirect(f"/variants/{task['variant_id']}?task={task['number'] or 1}")
    modules = conn.execute(
        "SELECT m.id, m.title FROM module_tasks mt JOIN modules m ON m.id=mt.module_id WHERE mt.task_id=?",
        (tid,),
    ).fetchall()
    # Похожие — из тех же модулей
    mids = [m["id"] for m in modules]
    similar = []
    if mids:
        ph = ",".join("?" * len(mids))
        similar = conn.execute(
            f"""SELECT DISTINCT t.id, t.text FROM tasks t
                JOIN module_tasks mt ON mt.task_id = t.id
                WHERE mt.module_id IN ({ph}) AND t.id != ? LIMIT 6""",
            mids + [tid],
        ).fetchall()
    last = conn.execute(
        "SELECT * FROM attempts WHERE user_id=? AND task_id=? ORDER BY id DESC LIMIT 1",
        (g.user["id"], tid),
    ).fetchone()
    return render_template(
        "task.html", active="catalog", task=task, html=task_html(task), modules=modules,
        similar=similar, last_attempt=last, can_editor=can_edit(g.user, task["created_by"]),
        preview_text=preview_text, fmt_date=fmt_date, strip_file_tokens=strip_file_tokens,
    )


# ------------------------------- Страница формата --------------------------
@app.get("/format")
@login_required
def format_page():
    return render_template("format.html", active="format")


@app.get("/example.zip")
@login_required
def example_zip():
    src = os.path.join(EXAMPLES_DIR, "demo-variant")
    if not os.path.isdir(src):
        abort(404)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(src):
            for fn in files:
                full = os.path.join(root, fn)
                rel = os.path.relpath(full, os.path.dirname(src))
                zf.write(full, rel)
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name="demo-variant.zip")


# --------------------------------------------------------------------------
# API: черновики и загрузка
# --------------------------------------------------------------------------
def _entries_from_request():
    files = request.files.getlist("files")
    if not files:
        raise ValueError("Файлы не получены.")
    paths = []
    try:
        paths = json.loads(request.form.get("paths") or "[]")
    except Exception:
        paths = []
    entries = []
    for i, f in enumerate(files):
        raw_name = paths[i] if i < len(paths) and isinstance(paths[i], str) and paths[i] else (f.filename or f"file{i}")
        entries.append((raw_name, f.read()))
    return entries


@app.post("/api/upload/parse")
@login_required
def api_upload_parse():
    try:
        entries = _entries_from_request()
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    total = sum(len(b) for _, b in entries)
    if total > 140 * 1024 * 1024:
        return jsonify(error="Суммарный размер файлов слишком велик (максимум ~140 МБ)."), 400

    kind = "folder"
    default_title = "Новый вариант"
    name0 = entries[0][0].lower()
    try:
        if len(entries) == 1 and name0.endswith(".zip"):
            kind = "zip"
            zname = os.path.basename(entries[0][0])
            default_title = os.path.splitext(zname)[0]
            try:
                zf = zipfile.ZipFile(io.BytesIO(entries[0][1]))
            except Exception:
                return jsonify(error="Не удалось открыть ZIP-архив."), 400
            entries = []
            for zi in zf.infolist():
                if zi.is_dir():
                    continue
                if zi.file_size > 60 * 1024 * 1024:
                    continue
                entries.append((zi.filename, zf.read(zi.filename)))

        elif len(entries) == 1 and name0.endswith(".pdf"):
            kind = "pdf"
            pname = safe_name(os.path.basename(entries[0][0]))
            text = extract_pdf_text(entries[0][1])
            tasks, warn = split_pdf_text(text)
            warnings = [warn] if warn else []
            warnings.append(
                "PDF сохранён и будет прикреплён к варианту. Ответы из PDF не извлекаются — "
                "впишите их в поля ниже, если они есть, иначе оставьте пустыми (включится режим самопроверки)."
            )
            data = {
                "kind": "pdf",
                "title": os.path.splitext(pname)[0] or "Вариант из PDF",
                "description": "",
                "tasks": tasks,
                "files": [{"key": "0", "attach_name": pname, "orig": pname,
                           "size": len(entries[0][1]), "is_image": False}],
                "warnings": warnings,
                "pdf": pname,
                "folder_hint": None,
            }
            did = save_draft(g.db, g.user["id"], data, {"0": entries[0][1]})
            return jsonify(draft={**data, "id": did, "editing": None})

        else:
            default_title = "Новый вариант"
            # имя папки из пути первого файла
            first_path = entries[0][0].replace("\\", "/")
            if "/" in first_path and all("/" in e[0].replace("\\", "/") for e in entries):
                root = first_path.split("/")[0]
                if all(e[0].replace("\\", "/").split("/")[0] == root for e in entries):
                    default_title = root or default_title

        # Общий разбор (папка и ZIP): список файлов -> задания
        if kind in ("folder", "zip"):
            data = parse_entries(entries, default_title=default_title, kind=kind)
            if data.get("folder_hint") and default_title == "Новый вариант":
                data["title"] = data["folder_hint"]

        raw_map = build_raw_map(data, entries)
        data["files"] = [{k: v for k, v in f.items() if k != "_bytes"} for f in data["files"]]
        did = save_draft(g.db, g.user["id"], data, raw_map)
        return jsonify(draft={**data, "id": did, "editing": None})
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@app.post("/api/upload/publish")
@login_required
def api_upload_publish():
    d = request.get_json(silent=True) or {}
    did = d.get("draft_id")
    row, data = load_draft(g.db, did or "")
    if not row:
        return jsonify(error="Черновик не найден или устарел — загрузите файлы ещё раз."), 400
    if not (row["user_id"] == g.user["id"] or g.user["is_admin"]):
        return jsonify(error="Нет доступа к этому черновику."), 403

    variant_id = d.get("variant_id")
    if variant_id:
        v = g.db.execute("SELECT * FROM variants WHERE id=?", (variant_id,)).fetchone()
        if not v:
            return jsonify(error="Редактируемый вариант не найден."), 404
        if not can_edit(g.user, v["created_by"]):
            return jsonify(error="Нет прав на редактирование этого варианта."), 403

    tasks = d.get("tasks") or data.get("tasks") or []
    clean_tasks = []
    for t in tasks:
        if not isinstance(t, dict):
            continue
        txt = str(t.get("text") or "").strip()
        if not txt:
            continue
        clean_tasks.append({"text": txt, "answer": (str(t.get("answer")).strip() if t.get("answer") is not None else None)})
    if not clean_tasks:
        return jsonify(error="Нужно хотя бы одно задание с текстом."), 400

    data["tasks"] = clean_tasks
    try:
        vid, task_ids = publish_variant(
            g.db, g.user["id"], did, data,
            title=(d.get("title") or data.get("title") or "").strip(),
            description=(d.get("description") or "").strip(),
            module_ids=d.get("module_ids") or [],
            variant_id=variant_id,
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    delete_draft(g.db, did)
    return jsonify(variant_id=vid, tasks=len(task_ids))


@app.get("/api/variants/<int:vid>/edit-draft")
@login_required
def api_variant_edit_draft(vid):
    conn = g.db
    v = conn.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone()
    if not v:
        return jsonify(error="Вариант не найден."), 404
    if not can_edit(g.user, v["created_by"]):
        return jsonify(error="Нет прав на редактирование."), 403
    task_rows = conn.execute("SELECT * FROM tasks WHERE variant_id=? ORDER BY number, id", (vid,)).fetchall()
    file_rows = conn.execute("SELECT * FROM files WHERE variant_id=?", (vid,)).fetchall()
    raw_map = {}
    files = []
    for i, fr in enumerate(file_rows):
        full = os.path.join(UP_DIR, fr["stored"])
        if not os.path.exists(full):
            continue
        with open(full, "rb") as fh:
            raw_map[str(i)] = fh.read()
        files.append({"key": str(i), "attach_name": fr["name"], "orig": "", "size": fr["size"],
                      "is_image": is_image(fr["name"])})
    names = set()
    for f in files:
        names.add(f["attach_name"])
        names.add(os.path.basename(f["attach_name"]))
    tasks = []
    for r in task_rows:
        refs = FILE_REF_RE.findall(r["text"])
        tasks.append({
            "number": r["number"], "text": r["text"], "answer": r["answer"],
            "refs": refs, "missing": sorted({x for x in refs if x not in names and os.path.basename(x) not in names}),
        })
    # текущие модули варианта — предвыбрать в мастере
    mod_ids = [r["mid"] for r in conn.execute(
        """SELECT DISTINCT mt.module_id AS mid FROM module_tasks mt
           JOIN tasks t ON t.id = mt.task_id WHERE t.variant_id=?""", (vid,)).fetchall()]
    data = {
        "kind": v["source"], "title": v["title"], "description": v["description"] or "",
        "tasks": tasks, "files": files, "warnings": [], "pdf": v["pdf_name"],
        "folder_hint": None,
    }
    did = save_draft(conn, g.user["id"], data, raw_map)
    return jsonify(draft={**data, "id": did, "editing": vid, "module_ids": mod_ids})


# --------------------------------------------------------------------------
# API: модули и отдельные задания
# --------------------------------------------------------------------------
@app.post("/api/modules")
@login_required
def api_create_module():
    d = request.get_json(silent=True) or {}
    title = (d.get("title") or "").strip()
    description = (d.get("description") or "").strip()
    if len(title) < 2:
        return jsonify(error="Укажите название модуля."), 400
    cur = g.db.execute("INSERT INTO modules (title, description, created_by, created_at) VALUES (?,?,?,?)",
                       (title, description, g.user["id"], now_str()))
    mid = cur.lastrowid
    added = 0
    for tid in d.get("task_ids") or []:
        try:
            tid = int(tid)
        except Exception:
            continue
        if g.db.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone():
            g.db.execute("INSERT OR IGNORE INTO module_tasks (module_id, task_id) VALUES (?,?)", (mid, tid))
            added += 1
    g.db.commit()
    return jsonify(module_id=mid, tasks=added)


@app.post("/api/tasks")
@login_required
def api_create_task():
    text = (request.form.get("text") or "").strip()
    answer = (request.form.get("answer") or "").strip() or None
    if len(text) < 5:
        return jsonify(error="Текст задания слишком короткий."), 400
    try:
        module_ids = json.loads(request.form.get("module_ids") or "[]")
    except Exception:
        module_ids = []

    uploaded = request.files.getlist("files")
    names = [safe_name(f.filename or "file") for f in uploaded]
    refs = FILE_REF_RE.findall(text)
    missing = sorted({r for r in refs if r not in names and os.path.basename(r) not in
                      [os.path.basename(x) for x in names]})

    cur = g.db.execute(
        "INSERT INTO tasks (variant_id, number, text, answer, created_by, created_at) VALUES (NULL, NULL, ?,?,?,?)",
        (text, answer, g.user["id"], now_str()),
    )
    tid = cur.lastrowid
    seen = set()
    for f, nm in zip(uploaded, names):
        base = nm
        if base in seen:
            stem, ext = os.path.splitext(base)
            k = 2
            while f"{stem} ({k}){ext}" in seen:
                k += 1
            base = f"{stem} ({k}){ext}"
        seen.add(base)
        store_file_bytes(g.db, base, f.read(), task_id=tid)
    for mid in module_ids:
        try:
            mid = int(mid)
        except Exception:
            continue
        if g.db.execute("SELECT 1 FROM modules WHERE id=?", (mid,)).fetchone():
            g.db.execute("INSERT OR IGNORE INTO module_tasks (module_id, task_id) VALUES (?,?)", (mid, tid))
    g.db.commit()
    return jsonify(task_id=tid, missing=missing)


# --------------------------------------------------------------------------
# API: проверка, самопроверка, тренажёр
# --------------------------------------------------------------------------
@app.post("/api/check")
@login_required
def api_check():
    d = request.get_json(silent=True) or {}
    try:
        tid = int(d.get("task_id"))
    except Exception:
        return jsonify(error="Не указано задание."), 400
    task = g.db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task:
        return jsonify(error="Задание не найдено."), 404
    user_answer = str(d.get("answer") or "")[:2000]
    expected = (task["answer"] or "").strip()
    if not expected:
        return jsonify(has_answer=False)
    correct = answer_matches(user_answer, expected)
    g.db.execute(
        "INSERT INTO attempts (user_id, task_id, answer, is_correct, self_checked, created_at) VALUES (?,?,?,?,0,?)",
        (g.user["id"], tid, user_answer, 1 if correct else 0, now_str()),
    )
    g.db.commit()
    return jsonify(has_answer=True, correct=bool(correct),
                   expected=None if correct else expected)


@app.post("/api/self-check")
@login_required
def api_self_check():
    d = request.get_json(silent=True) or {}
    try:
        tid = int(d.get("task_id"))
    except Exception:
        return jsonify(error="Не указано задание."), 400
    if not g.db.execute("SELECT 1 FROM tasks WHERE id=?", (tid,)).fetchone():
        return jsonify(error="Задание не найдено."), 404
    correct = bool(d.get("correct"))
    answer_text = str(d.get("answer") or "")[:2000]
    g.db.execute(
        "INSERT INTO attempts (user_id, task_id, answer, is_correct, self_checked, created_at) VALUES (?,?,?,?,1,?)",
        (g.user["id"], tid, answer_text, 1 if correct else 0, now_str()),
    )
    g.db.commit()
    return jsonify(ok=True)


@app.get("/api/reveal/<int:tid>")
@login_required
def api_reveal(tid):
    task = g.db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not task:
        return jsonify(error="Задание не найдено."), 404
    ans = (task["answer"] or "").strip()
    return jsonify(has_answer=bool(ans), answer=ans or None)


@app.get("/api/trainer/next")
@login_required
def api_trainer_next():
    conn = g.db
    uid = g.user["id"]
    mid = request.args.get("module", type=int)
    seen = []
    for x in (request.args.get("seen") or "").split(","):
        x = x.strip()
        if x.isdigit():
            seen.append(int(x))
    seen_set = set(seen)

    if mid:
        rows = conn.execute(
            """SELECT t.* FROM tasks t JOIN module_tasks mt ON mt.task_id = t.id
               WHERE mt.module_id=? AND TRIM(t.text) != ''""", (mid,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM tasks WHERE TRIM(text) != ''").fetchall()

    pool = [r for r in rows if r["id"] not in seen_set]
    if not pool:
        return jsonify(done=True, total=len(rows))

    # Приоритет: ещё не решавшиеся, затем решавшиеся давно
    att = {r["task_id"]: r for r in conn.execute(
        "SELECT task_id, COUNT(*) AS n, MAX(created_at) AS last FROM attempts WHERE user_id=? GROUP BY task_id",
        (uid,)).fetchall()}
    never = [t for t in pool if t["id"] not in att]
    if never:
        pick = random.choice(never)
    else:
        pool.sort(key=lambda t: (att[t["id"]]["n"], att[t["id"]]["last"] or ""))
        pick = random.choice(pool[: max(1, len(pool) // 3)])

    source = "Отдельное задание"
    if pick["variant_id"]:
        v = conn.execute("SELECT title FROM variants WHERE id=?", (pick["variant_id"],)).fetchone()
        if v:
            source = f"Вариант «{v['title']}» · задание {pick['number']}"

    return jsonify(done=False, left=len(pool) - 1, task={
        "id": pick["id"],
        "number": pick["number"],
        "html": task_html(pick),
        "has_answer": bool((pick["answer"] or "").strip()),
        "source": source,
        "text": strip_file_tokens(pick["text"]),
    })


@app.get("/api/tasks-list")
@login_required
def api_tasks_list():
    rows = g.db.execute(
        """SELECT t.id, t.number, t.text, t.variant_id, v.title AS vtitle
           FROM tasks t LEFT JOIN variants v ON v.id = t.variant_id
           ORDER BY t.variant_id, t.number, t.id"""
    ).fetchall()
    out = []
    for r in rows:
        if not (r["text"] or "").strip():
            continue
        label = (f"{r['vtitle']} · №{r['number']}" if r["variant_id"] else "Отдельное задание")
        out.append({"id": r["id"], "label": label, "preview": preview_text(r["text"], 70)})
    return jsonify(tasks=out)


# --------------------------------------------------------------------------
# API: удаление и сброс
# --------------------------------------------------------------------------
@app.post("/api/variants/<int:vid>/delete")
@login_required
def api_delete_variant(vid):
    conn = g.db
    v = conn.execute("SELECT * FROM variants WHERE id=?", (vid,)).fetchone()
    if not v:
        return jsonify(error="Вариант не найден."), 404
    if not can_edit(g.user, v["created_by"]):
        return jsonify(error="Нет прав."), 403
    conn.execute("DELETE FROM attempts WHERE task_id IN (SELECT id FROM tasks WHERE variant_id=?)", (vid,))
    conn.execute("DELETE FROM module_tasks WHERE task_id IN (SELECT id FROM tasks WHERE variant_id=?)", (vid,))
    for fr in conn.execute("SELECT stored FROM files WHERE variant_id=?", (vid,)).fetchall():
        try:
            os.remove(os.path.join(UP_DIR, fr["stored"]))
        except OSError:
            pass
    conn.execute("DELETE FROM files WHERE variant_id=?", (vid,))
    conn.execute("DELETE FROM tasks WHERE variant_id=?", (vid,))
    conn.execute("DELETE FROM variants WHERE id=?", (vid,))
    conn.commit()
    return jsonify(ok=True)


@app.post("/api/modules/<int:mid>/delete")
@login_required
def api_delete_module(mid):
    m = g.db.execute("SELECT * FROM modules WHERE id=?", (mid,)).fetchone()
    if not m:
        return jsonify(error="Модуль не найден."), 404
    if not can_edit(g.user, m["created_by"]):
        return jsonify(error="Нет прав."), 403
    g.db.execute("DELETE FROM module_tasks WHERE module_id=?", (mid,))
    g.db.execute("DELETE FROM modules WHERE id=?", (mid,))
    g.db.commit()
    return jsonify(ok=True)


@app.post("/api/tasks/<int:tid>/delete")
@login_required
def api_delete_task(tid):
    t = g.db.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
    if not t:
        return jsonify(error="Задание не найдено."), 404
    if t["variant_id"]:
        return jsonify(error="Задание входит в вариант — удалите или отредактируйте вариант целиком."), 400
    if not can_edit(g.user, t["created_by"]):
        return jsonify(error="Нет прав."), 403
    for fr in g.db.execute("SELECT stored FROM files WHERE task_id=?", (tid,)).fetchall():
        try:
            os.remove(os.path.join(UP_DIR, fr["stored"]))
        except OSError:
            pass
    g.db.execute("DELETE FROM files WHERE task_id=?", (tid,))
    g.db.execute("DELETE FROM module_tasks WHERE task_id=?", (tid,))
    g.db.execute("DELETE FROM attempts WHERE task_id=?", (tid,))
    g.db.execute("DELETE FROM tasks WHERE id=?", (tid,))
    g.db.commit()
    return jsonify(ok=True)


@app.post("/api/variants/<int:vid>/reset")
@login_required
def api_reset_variant(vid):
    g.db.execute(
        "DELETE FROM attempts WHERE user_id=? AND task_id IN (SELECT id FROM tasks WHERE variant_id=?)",
        (g.user["id"], vid),
    )
    g.db.commit()
    return jsonify(ok=True)


# --------------------------------------------------------------------------
# Файлы
# --------------------------------------------------------------------------
@app.get("/f/<int:fid>")
@login_required
def serve_file(fid):
    row = g.db.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
    if not row:
        abort(404)
    full = os.path.join(UP_DIR, row["stored"])
    if not os.path.exists(full):
        abort(404)
    inline = is_image(row["name"])
    return send_file(full, mimetype=row["mime"] or "application/octet-stream",
                     download_name=row["name"], as_attachment=not inline)


# --------------------------------------------------------------------------
# Ошибки
# --------------------------------------------------------------------------
@app.errorhandler(404)
def err_404(e):
    if request.path.startswith("/api/"):
        return jsonify(error="Не найдено"), 404
    return render_template("error.html", code=404, message="Страница не найдена."), 404


@app.errorhandler(413)
def err_413(e):
    if request.path.startswith("/api/"):
        return jsonify(error="Слишком большой объём файлов (лимит ~150 МБ)."), 413
    return "Слишком большой запрос", 413


# --------------------------------------------------------------------------
# Демонстрационные данные (создаются один раз)
# --------------------------------------------------------------------------
DEMO_SCORES = [45, 82, 67, 91, 58, 73, 84, 39, 76, 62, 95, 51, 70, 88, 64, 79, 42, 86, 60, 74]

DEMO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="640" height="300" viewBox="0 0 640 300" font-family="Arial, sans-serif">
  <rect width="640" height="300" fill="#ffffff"/>
  <text x="320" y="28" text-anchor="middle" font-size="16" fill="#1b2a4a">Полносвязная нейронная сеть</text>
  <g stroke="#8aa0c8" stroke-width="1.2" opacity="0.75">
    <line x1="120" y1="75" x2="300" y2="105"/><line x1="120" y1="75" x2="300" y2="160"/><line x1="120" y1="75" x2="300" y2="215"/>
    <line x1="120" y1="125" x2="300" y2="105"/><line x1="120" y1="125" x2="300" y2="160"/><line x1="120" y1="125" x2="300" y2="215"/>
    <line x1="120" y1="175" x2="300" y2="105"/><line x1="120" y1="175" x2="300" y2="160"/><line x1="120" y1="175" x2="300" y2="215"/>
    <line x1="120" y1="225" x2="300" y2="105"/><line x1="120" y1="225" x2="300" y2="160"/><line x1="120" y1="225" x2="300" y2="215"/>
    <line x1="300" y1="105" x2="480" y2="130"/><line x1="300" y1="105" x2="480" y2="190"/>
    <line x1="300" y1="160" x2="480" y2="130"/><line x1="300" y1="160" x2="480" y2="190"/>
    <line x1="300" y1="215" x2="480" y2="130"/><line x1="300" y1="215" x2="480" y2="190"/>
  </g>
  <g fill="#2b5bb8">
    <circle cx="120" cy="75" r="18"/><circle cx="120" cy="125" r="18"/><circle cx="120" cy="175" r="18"/><circle cx="120" cy="225" r="18"/>
  </g>
  <g fill="#d4373e">
    <circle cx="300" cy="105" r="18"/><circle cx="300" cy="160" r="18"/><circle cx="300" cy="215" r="18"/>
  </g>
  <g fill="#1e8e5a">
    <circle cx="480" cy="130" r="18"/><circle cx="480" cy="190" r="18"/>
  </g>
  <g font-size="14" fill="#1b2a4a" text-anchor="middle">
    <text x="120" y="268">Входной слой · 4</text>
    <text x="300" y="268">Скрытый слой · 3</text>
    <text x="480" y="268">Выходной слой · 2</text>
  </g>
</svg>
"""


def write_demo_examples():
    """Создаёт папки-примеры в examples/ (они же — документация формата)."""
    dv = os.path.join(EXAMPLES_DIR, "demo-variant")
    do = os.path.join(EXAMPLES_DIR, "demo-open")
    os.makedirs(os.path.join(dv, "files"), exist_ok=True)
    os.makedirs(do, exist_ok=True)

    csv_lines = ["id,review_length,score,label"]
    labels = ["positive", "negative"]
    for i, s in enumerate(DEMO_SCORES, start=1):
        csv_lines.append(f"{i},{20 + (i * 7) % 60},{s},{labels[i % 2]}")
    dataset = "\n".join(csv_lines) + "\n"
    with open(os.path.join(dv, "files", "dataset.csv"), "w", encoding="utf-8") as fh:
        fh.write(dataset)
    with open(os.path.join(dv, "files", "scheme.svg"), "w", encoding="utf-8") as fh:
        fh.write(DEMO_SVG)

    n_gt70 = sum(1 for s in DEMO_SCORES if s > 70)

    texts = {
        1: (
            "Модель бинарной классификации показала на тестовой выборке:\n"
            "TP = 40, FP = 10, FN = 20.\n\n"
            "Найдите точность (precision) модели в процентах. Ответ дайте целым числом."
        ),
        2: (
            "Выберите метод, который относится к обучению с учителем:\n"
            "1) Метод k-средних (k-means)\n"
            "2) Логистическая регрессия\n"
            "3) Метод главных компонент (PCA)\n"
            "4) DBSCAN\n\n"
            "В ответе укажите номер варианта."
        ),
        3: (
            "В файле ниже — результаты опроса: для каждого объекта указаны длина отзыва "
            "(review_length), оценка (score) и класс (label).\n\n"
            '{"file":"dataset.csv"}\n\n'
            "Сколько объектов датасета имеют значение признака score строго больше 70?"
        ),
        4: (
            "На рисунке — полносвязная нейронная сеть. Каждый нейрон скрытого и выходного слоя "
            "имеет собственное смещение (bias).\n\n"
            '{"file":"scheme.svg"}\n\n'
            "Сколько всего обучаемых параметров (весов и смещений) у этой сети?"
        ),
        5: (
            "Датасет содержит 1200 объектов. Его разделили на обучающую и тестовую выборки "
            "в отношении 3:1.\n\nСколько объектов попало в тестовую выборку?"
        ),
        6: (
            "Модель бинарной классификации показала: TP = 45, TN = 40, FP = 10, FN = 5.\n\n"
            "Найдите accuracy модели в процентах. (Можно записать и как число, и со знаком %.)"
        ),
    }
    answers = {
        "task-1": "80",
        "task-2": "2",
        "task-3": str(n_gt70),
        "task-4": "23",
        "task-5": "300",
        "task-6": "85; 85%",
    }
    for n, t in texts.items():
        with open(os.path.join(dv, f"task-{n}.txt"), "w", encoding="utf-8") as fh:
            fh.write(t.strip() + "\n")
    with open(os.path.join(dv, "answers.json"), "w", encoding="utf-8") as fh:
        json.dump(answers, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(dv, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump({
            "title": "Демовариант · базовый",
            "description": "Пример варианта, загруженного папкой: task-1.txt … task-6.txt, "
                           "answers.json и папка files/ с датасетом и схемой. "
                           "Используйте его как образец формата."
        }, fh, ensure_ascii=False, indent=2)

    open_texts = {
        1: ("Опишите, чем переобучение отличается от недообучения модели. "
            "Приведите по одному примеру ситуации, в которой возникает каждое из этих явлений."),
        2: ("Предложите набор признаков для классификации электронных писем на «спам» и «не спам». "
            "Объясните, почему выбранные признаки полезны."),
        3: ("Почему accuracy плохо подходит для оценки модели на сильно несбалансированных данных? "
            "Предложите метрику-альтернативу и объясните свой выбор."),
    }
    for n, t in open_texts.items():
        with open(os.path.join(do, f"task-{n}.txt"), "w", encoding="utf-8") as fh:
            fh.write(t.strip() + "\n")
    with open(os.path.join(do, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump({
            "title": "Демовариант · открытые задачи",
            "description": "Три открытых задания без файла ответов. Проверка — самостоятельная: "
                           "решите задачу и сверьте рассуждение с ИИ-сервисом."
        }, fh, ensure_ascii=False, indent=2)


def read_tree(root):
    entries = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, os.path.dirname(root)).replace(os.sep, "/")
            with open(full, "rb") as fh:
                entries.append((rel, fh.read()))
    return entries


def ensure_seed(conn):
    # Демонстрационные данные отключены
    return

def ensure_initialized():
    global _initialized
    if _initialized:
        return
    conn = db_connect()
    try:
        init_schema(conn)
        ensure_seed(conn)
    finally:
        conn.close()
    _initialized = True


@app.before_request
def _boot_check():
    ensure_initialized()


if __name__ == "__main__":
    ensure_initialized()
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=False)
