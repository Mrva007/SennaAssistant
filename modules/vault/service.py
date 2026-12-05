import json
import re
import sqlite3
import os
import threading
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
DB_PATH = BASE_DIR / "data" / "core.db"
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".webm"}
MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
SUPPORTED = {".md", ".txt", ".pdf", ".docx", ".xlsx"} | MEDIA_EXTENSIONS
_WHISPER_MODEL = None
_WHISPER_MODEL_LOCK = threading.Lock()
IGNORED_DIRS = {".obsidian", ".git", ".trash"}


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def row_dict(row):
    return dict(row) if row else None


def user_sources(user):
    conn = connect()
    rows = conn.execute("SELECT * FROM vault_sources ORDER BY id").fetchall()
    conn.close()
    result = []
    for row in rows:
        source = dict(row)
        try:
            allowed = json.loads(source.get("allowed_users") or "[]")
        except (ValueError, TypeError):
            allowed = []
        if (
            user.get("role") == "admin"
            or source["access_mode"] == "all"
            or user.get("username") in allowed
        ):
            source["allowed_users"] = allowed
            result.append(source)
    return result


def source_by_id(source_id):
    conn = connect()
    row = conn.execute("SELECT * FROM vault_sources WHERE id=?", (source_id,)).fetchone()
    conn.close()
    return row_dict(row)


def safe_path(source, requested):
    root = Path(source["path"]).expanduser().resolve()
    candidate = Path(str(requested)).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise ValueError("Putanja nije unutar dozvoljenog Vault izvora")
    return resolved


def extract_text(path):
    ext = path.suffix.lower()
    if ext in {".md", ".txt"}:
        return path.read_text(encoding="utf-8", errors="replace")
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        return "\n\n".join(page.extract_text() or "" for page in reader.pages)
    if ext == ".docx":
        from docx import Document
        doc = Document(str(path))
        parts = [paragraph.text for paragraph in doc.paragraphs if paragraph.text]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(parts)
    if ext == ".xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(str(path), read_only=True, data_only=True)
        parts = []
        try:
            for sheet in workbook.worksheets:
                parts.append("## " + sheet.title)
                for row in sheet.iter_rows(values_only=True):
                    values = [str(value) for value in row if value is not None]
                    if values:
                        parts.append(" | ".join(values))
        finally:
            workbook.close()
        return "\n".join(parts)
    raise ValueError("Nepodržan format fajla")


def _get_whisper_model():
    global _WHISPER_MODEL
    if _WHISPER_MODEL is not None:
        return _WHISPER_MODEL
    with _WHISPER_MODEL_LOCK:
        if _WHISPER_MODEL is not None:
            return _WHISPER_MODEL
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise RuntimeError("faster-whisper nije instaliran ili se ne može učitati. Instalirajte requirements.txt pa ponovite transkripciju.") from exc
        device, compute_type = "cpu", "int8"
        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                device, compute_type = "cuda", "float16"
        except Exception:
            pass
        model_name = os.environ.get("SENNA_WHISPER_MODEL", "small").strip() or "small"
        try:
            _WHISPER_MODEL = WhisperModel(model_name, device=device, compute_type=compute_type)
        except Exception as exc:
            raise RuntimeError(f"Whisper model '{model_name}' nije moguće pokrenuti na {device}: {exc}") from exc
    return _WHISPER_MODEL


def _decode_audio_to_numpy(path):
    try:
        import av
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("PyAV i NumPy moraju biti instalirani za audio dekodiranje.") from exc
    chunks = []
    try:
        with av.open(str(path)) as container:
            stream = next((item for item in container.streams if item.type == "audio"), None)
            if stream is None:
                raise ValueError("Fajl ne sadrži audio stream.")
            resampler = av.AudioResampler(format="fltp", layout="mono", rate=16000)
            for frame in container.decode(stream):
                frames = resampler.resample(frame)
                if frames is None:
                    continue
                if not isinstance(frames, (list, tuple)):
                    frames = [frames]
                chunks.extend(np.asarray(item.to_ndarray(), dtype=np.float32).reshape(-1) for item in frames)
            try:
                frames = resampler.resample(None)
                if frames is not None:
                    if not isinstance(frames, (list, tuple)):
                        frames = [frames]
                    chunks.extend(np.asarray(item.to_ndarray(), dtype=np.float32).reshape(-1) for item in frames)
            except (TypeError, AttributeError):
                pass
    except ValueError:
        raise
    except Exception as exc:
        raise RuntimeError(f"Audio dekodiranje nije uspjelo: {exc}") from exc
    if not chunks:
        raise ValueError("U fajlu nije pronađen dekodabilan audio sadržaj.")
    return np.concatenate(chunks).astype(np.float32, copy=False)


def transcribe_media(path):
    audio_array = _decode_audio_to_numpy(path)
    model = _get_whisper_model()
    segments, _info = model.transcribe(audio_array, beam_size=5, vad_filter=True)
    transcript = []
    for segment in segments:
        text = str(getattr(segment, "text", "") or "").strip()
        if not text:
            continue
        seconds = max(0, int(float(getattr(segment, "start", 0) or 0)))
        transcript.append(f"[{seconds // 60:02d}:{seconds % 60:02d}] {text}")
    return "\n".join(transcript) if transcript else "[Transkripcija završena: govor nije detektovan.]"


def store_transcript(source_id, path, content):
    path = Path(path).resolve()
    if not path.is_file() or path.suffix.lower() not in MEDIA_EXTENSIONS:
        raise ValueError("Neispravan media fajl")
    conn = connect()
    try:
        full_path = str(path)
        conn.execute("DELETE FROM vault_fts WHERE path=?", (full_path,))
        conn.execute("INSERT INTO vault_fts(path,source_id,title,content) VALUES(?,?,?,?)",
                     (full_path, source_id, path.stem, content))
        conn.execute(
            """INSERT INTO vault_files(path,source_id,mtime,ext) VALUES(?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET source_id=excluded.source_id,
               mtime=excluded.mtime,ext=excluded.ext""",
            (full_path, source_id, path.stat().st_mtime, path.suffix.lower()),
        )
        conn.commit()
    finally:
        conn.close()
    return {"indexed": True, "error": None, "content": content}


def index_path(source_id, path):
    conn = connect()
    try:
        result = index_one(conn, source_id, Path(path))
        conn.commit()
        return result or {"indexed": False, "error": "Fajl nije indeksiran"}
    finally:
        conn.close()


def transcribe_file(source_id, path):
    path = Path(path).resolve()
    if path.suffix.lower() not in MEDIA_EXTENSIONS:
        raise ValueError("Transkripcija je podržana samo za audio/video fajlove")
    if not path.is_file():
        raise FileNotFoundError("Media fajl nije pronađen")
    return index_path(source_id, path)

def index_one(conn, source_id, path):
    ext = path.suffix.lower()
    if ext not in SUPPORTED or not path.is_file():
        return False
    error = None
    if ext in MEDIA_EXTENSIONS:
        try:
            content = transcribe_media(path)
        except Exception as exc:
            error = str(exc)
            content = f"[Transkripcija nije uspjela] {error}"
            print(f"[Vault] Transkripcija nije uspjela za '{path}': {error}")
    else:
        content = extract_text(path)
    full_path = str(path.resolve())
    conn.execute("DELETE FROM vault_fts WHERE path=?", (full_path,))
    conn.execute("INSERT INTO vault_fts(path,source_id,title,content) VALUES(?,?,?,?)", (full_path, source_id, path.stem, content))
    conn.execute(
        """INSERT INTO vault_files(path,source_id,mtime,ext) VALUES(?,?,?,?)
           ON CONFLICT(path) DO UPDATE SET source_id=excluded.source_id,
           mtime=excluded.mtime,ext=excluded.ext""",
        (full_path, source_id, path.stat().st_mtime, ext),
    )
    return {"indexed": True, "error": error, "content": content}


def ensure_templates(source):
    root = Path(source["path"]).expanduser().resolve()
    template_dir = root / "_templates"
    template_dir.mkdir(parents=True, exist_ok=True)
    templates = {
        "default.md": """---
naslov: "{{naslov}}"
datum: "{{datum}}"
autor: "{{autor}}"
kategorija: "{{kategorija}}"
tagovi: []
---

# Sažetak

## Bilješke

## Izvori
""",
        "istrazivanje.md": """---
naslov: "{{naslov}}"
datum: "{{datum}}"
autor: "{{autor}}"
kategorija: "istraživanje"
tagovi: []
---

# Cilj istraživanja

## Ključni nalazi

## Tehnički detalji / Koraci

## Zaključak i izvori
""",
    }
    for name, body in templates.items():
        target = template_dir / name
        if not target.exists():
            target.write_text(body, encoding="utf-8")


def reindex_source(source_id):
    source = source_by_id(source_id)
    if not source:
        raise ValueError("Vault izvor nije pronađen")
    root = Path(source["path"]).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    conn = connect()
    indexed = 0
    errors = []
    seen = set()
    try:
        for path in root.rglob("*"):
            if any(part in IGNORED_DIRS for part in path.parts):
                continue
            if any(part.startswith(".") for part in path.relative_to(root).parts[:-1]):
                continue
            if path.is_file() and path.suffix.lower() in SUPPORTED:
                resolved = path.resolve()
                try:
                    resolved.relative_to(root)
                except ValueError:
                    continue
                full_path = str(resolved)
                seen.add(full_path)
                old = conn.execute(
                    "SELECT mtime FROM vault_files WHERE path=? AND source_id=?",
                    (full_path, source_id),
                ).fetchone()
                mtime = path.stat().st_mtime
                if old and old["mtime"] == mtime:
                    continue
                try:
                    result = index_one(conn, source_id, path)
                    if result:
                        indexed += 1
                        if result.get("error"):
                            errors.append({"path": str(path), "error": result["error"]})
                except Exception as exc:
                    errors.append({"path": str(path), "error": str(exc)})
        old_rows = conn.execute(
            "SELECT path FROM vault_files WHERE source_id=?", (source_id,)
        ).fetchall()
        for row in old_rows:
            if row["path"] not in seen:
                conn.execute("DELETE FROM vault_files WHERE path=?", (row["path"],))
                conn.execute("DELETE FROM vault_fts WHERE path=?", (row["path"],))
        conn.commit()
    finally:
        conn.close()
    return {"source_id": source_id, "indexed": indexed, "errors": errors}


def reindex_all(sources):
    results = []
    for source in sources:
        if source.get("id") == first_source_id():
            ensure_templates(source)
        results.append(reindex_source(source["id"]))
    return results


def first_source_id():
    conn = connect()
    row = conn.execute("SELECT id FROM vault_sources ORDER BY id LIMIT 1").fetchone()
    conn.close()
    return row["id"] if row else None


def list_folders(source):
    """Return all visible relative folders, including empty folders."""
    root = Path(source["path"]).expanduser().resolve()
    if not root.is_dir():
        return []
    folders, pending = [], [root]
    while pending:
        current = pending.pop()
        try:
            children = sorted(current.iterdir(), key=lambda item: item.name.lower())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or child.is_symlink() or child.name.startswith(".") or child.name in IGNORED_DIRS:
                continue
            try:
                resolved = child.resolve()
                resolved.relative_to(root)
            except (OSError, ValueError):
                continue
            folders.append(resolved.relative_to(root).as_posix())
            pending.append(resolved)
    return sorted(folders, key=str.lower)


def list_files(source):
    root = Path(source["path"]).expanduser().resolve()
    conn = connect()
    rows = conn.execute(
        "SELECT path,mtime,ext FROM vault_files WHERE source_id=? ORDER BY path COLLATE NOCASE",
        (source["id"],),
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        path = Path(row["path"])
        try:
            path.resolve().relative_to(root)
            stat = path.stat()
        except (ValueError, OSError):
            continue
        result.append({
            "path": str(path),
            "relative_path": str(path.relative_to(root)),
            "name": path.name,
            "ext": row["ext"],
            "size": stat.st_size,
            "mtime": row["mtime"],
        })
    return result


def search_sources(query, sources, limit=100):
    ids = [int(source["id"]) for source in sources]
    if not ids or not str(query).strip():
        return []
    terms = [term for term in re.findall(r"[\w-]+", str(query), flags=re.UNICODE) if term]
    if not terms:
        return []
    match = " AND ".join('"' + term.replace('"', '""') + '"*' for term in terms)
    placeholders = ",".join("?" for _ in ids)
    conn = connect()
    try:
        rows = conn.execute(
            f"""SELECT f.path,f.source_id,f.title,
                       snippet(vault_fts,3,'','', ' … ',18) AS excerpt
                FROM vault_fts f
                WHERE vault_fts MATCH ? AND CAST(f.source_id AS INTEGER) IN ({placeholders})
                ORDER BY rank LIMIT ?""",
            (match, *ids, max(1, min(int(limit), 500))),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        conn.close()
    return [dict(row) for row in rows]


def indexed_content(path):
    conn = connect()
    row = conn.execute("SELECT content FROM vault_fts WHERE path=?", (str(path),)).fetchone()
    conn.close()
    return row["content"] if row else None


def create_note(title, content, source, subfolder=""):
    root = Path(source["path"]).expanduser().resolve()
    folder = safe_path(source, subfolder or ".")
    folder.mkdir(parents=True, exist_ok=True)
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(title)).strip().strip(".")
    clean = re.sub(r"\s+", " ", clean)[:120]
    if not clean:
        raise ValueError("Naziv bilješke nije ispravan")
    target = safe_path(source, folder / (clean if clean.lower().endswith(".md") else clean + ".md"))
    if target.exists():
        raise FileExistsError("Fajl s tim nazivom već postoji")
    target.write_text(str(content), encoding="utf-8")
    conn = connect()
    try:
        index_one(conn, source["id"], target)
        conn.commit()
    finally:
        conn.close()
    return str(target)
