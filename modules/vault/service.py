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
_WHISPER_DEVICE = None
_WHISPER_MODEL_LOCK = threading.Lock()
_WHISPER_DLL_HANDLES = []
_WHISPER_DLL_PATHS = set()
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


def prepare_cuda_dll_paths():
    """Register NVIDIA wheel DLL folders before importing CTranslate2 on Windows."""
    if os.name != "nt":
        return []

    import site
    import sys

    package_roots = set()
    for entry in getattr(site, "getsitepackages", lambda: [])():
        package_roots.add(Path(entry))
    package_roots.add(Path(sys.prefix) / "Lib" / "site-packages")
    try:
        user_site = site.getusersitepackages()
        if user_site:
            package_roots.add(Path(user_site))
    except (AttributeError, OSError):
        pass

    registered = []
    dll_packages = ("cublas", "cudnn", "cuda_runtime")
    existing_path = os.environ.get("PATH", "").split(os.pathsep)
    for package_root in package_roots:
        for package in dll_packages:
            dll_dir = package_root / "nvidia" / package / "bin"
            if not dll_dir.is_dir():
                continue
            dll_path = str(dll_dir.resolve())
            if dll_path not in existing_path:
                existing_path.insert(0, dll_path)
            registered.append(dll_path)
            if hasattr(os, "add_dll_directory") and dll_path not in _WHISPER_DLL_PATHS:
                try:
                    _WHISPER_DLL_HANDLES.append(os.add_dll_directory(dll_path))
                    _WHISPER_DLL_PATHS.add(dll_path)
                except OSError:
                    # Keep PATH as a fallback if the explicit DLL registration fails.
                    pass

    if registered:
        os.environ["PATH"] = os.pathsep.join(existing_path)
    return registered


def _get_whisper_model(force_cpu=False):
    global _WHISPER_MODEL, _WHISPER_DEVICE
    with _WHISPER_MODEL_LOCK:
        if _WHISPER_MODEL is not None and (not force_cpu or _WHISPER_DEVICE == "cpu"):
            return _WHISPER_MODEL
        if force_cpu:
            _WHISPER_MODEL = None
            _WHISPER_DEVICE = None

        prepare_cuda_dll_paths()
        try:
            from faster_whisper import WhisperModel
        except Exception as exc:
            raise RuntimeError("faster-whisper nije instaliran ili se ne može učitati. Provjerite requirements.txt i CUDA DLL zavisnosti.") from exc

        model_name = os.environ.get("SENNA_WHISPER_MODEL", "small").strip() or "small"
        if not force_cpu:
            try:
                import ctranslate2
                if ctranslate2.get_cuda_device_count() > 0:
                    try:
                        _WHISPER_MODEL = WhisperModel(model_name, device="cuda", compute_type="float16")
                        _WHISPER_DEVICE = "cuda"
                        return _WHISPER_MODEL
                    except Exception as exc:
                        print(f"[Vault] CUDA Whisper nije dostupan; prelazak na CPU: {exc}")
            except Exception as exc:
                print(f"[Vault] CUDA nije dostupna; prelazak na CPU: {exc}")

        try:
            _WHISPER_MODEL = WhisperModel(model_name, device="cpu", compute_type="int8")
            _WHISPER_DEVICE = "cpu"
        except Exception as exc:
            _WHISPER_MODEL = None
            _WHISPER_DEVICE = None
            raise RuntimeError(f"Whisper model '{model_name}' nije moguće pokrenuti ni na CPU: {exc}") from exc
    return _WHISPER_MODEL


def _transcribe_audio_array(audio_array):
    global _WHISPER_MODEL, _WHISPER_DEVICE

    def collect_segments(model):
        raw_segments, _info = model.transcribe(audio_array, beam_size=5, vad_filter=True)
        segments = []
        for segment in raw_segments:
            text = str(getattr(segment, "text", "") or "").strip()
            if not text:
                continue
            start = max(0.0, float(getattr(segment, "start", 0.0) or 0.0))
            end = max(start, float(getattr(segment, "end", start) or start))
            segments.append({"start": round(start, 2), "end": round(end, 2), "text": text})
        return {"text": " ".join(item["text"] for item in segments), "segments": segments}

    model = _get_whisper_model()
    try:
        return collect_segments(model)
    except Exception as exc:
        if _WHISPER_DEVICE != "cuda":
            raise
        print(f"[Vault] CUDA transkripcija nije uspjela; ponovni pokušaj na CPU: {exc}")
        import gc
        with _WHISPER_MODEL_LOCK:
            _WHISPER_MODEL = None
            _WHISPER_DEVICE = None
        gc.collect()
        cpu_model = _get_whisper_model(force_cpu=True)
        return collect_segments(cpu_model)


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


def transcribe_media_with_segments(path):
    audio_array = _decode_audio_to_numpy(path)
    return _transcribe_audio_array(audio_array)


def transcribe_media(path):
    return transcribe_media_with_segments(path)["text"]


def store_transcript(source_id, path, content, segments=None):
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
            """INSERT INTO vault_files(path,source_id,mtime,ext,transcript_segments) VALUES(?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET source_id=excluded.source_id,
               mtime=excluded.mtime,ext=excluded.ext,
               transcript_segments=excluded.transcript_segments""",
            (full_path, source_id, path.stat().st_mtime, path.suffix.lower(),
             json.dumps(segments or [], ensure_ascii=False) if path.suffix.lower() in MEDIA_EXTENSIONS else None),
        )
        conn.commit()
    finally:
        conn.close()
    return {"indexed": True, "error": None, "content": content, "segments": segments or []}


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
    segments = []
    if ext in MEDIA_EXTENSIONS:
        try:
            transcription = transcribe_media_with_segments(path)
            content = transcription["text"]
            segments = transcription["segments"]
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
        """INSERT INTO vault_files(path,source_id,mtime,ext,transcript_segments) VALUES(?,?,?,?,?)
           ON CONFLICT(path) DO UPDATE SET source_id=excluded.source_id,
           mtime=excluded.mtime,ext=excluded.ext,
           transcript_segments=excluded.transcript_segments""",
        (full_path, source_id, path.stat().st_mtime, ext,
         json.dumps(segments, ensure_ascii=False) if ext in MEDIA_EXTENSIONS else None),
    )
    return {"indexed": True, "error": error, "content": content, "segments": segments}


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
