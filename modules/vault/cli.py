import json
import os
import sys

import numpy as np
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.vault import service


def current_user():
    try:
        value = json.loads(os.environ.get("SENNA_USER_INFO", "{}"))
        return {
            "username": str(value.get("username", "")),
            "role": str(value.get("role", "user")),
        }
    except (ValueError, TypeError):
        return {"username": "", "role": "user"}


def accessible_sources():
    return service.user_sources(current_user())


def output(value):
    print(json.dumps(value, ensure_ascii=False))


def command_reindex():
    cleanup_expired_trash()
    sources = accessible_sources()
    results = service.reindex_all(sources)
    output({"status": "ok", "results": results})


def command_search(query):
    results = service.search_sources(query, accessible_sources())
    output({"status": "ok", "results": results})


def command_read(file_path):
    for source in accessible_sources():
        try:
            path = service.safe_path(source, file_path)
            if not path.is_file():
                continue
            if path.suffix.lower() in (".md", ".txt"):
                content = path.read_text(encoding="utf-8", errors="replace")
            else:
                content = service.indexed_content(str(path))
                if content is None:
                    content = service.extract_text(path)
            output({"status": "ok", "path": str(path), "content": content})
            return
        except (ValueError, OSError):
            continue
    output({"status": "error", "message": "Fajl nije dostupan u dozvoljenim Vault izvorima"})
    raise SystemExit(1)


def decode_audio_to_numpy(file_path: str) -> np.ndarray:
    """Decode the first audio stream to mono 16 kHz float32 (compatible with PyAV 19+)."""
    try:
        import av
    except ImportError as exc:
        raise RuntimeError("PyAV (paket av) nije instaliran; instalirajte zavisnosti pa pokušajte ponovo.") from exc
    chunks = []
    try:
        with av.open(str(file_path)) as container:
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
    audio = np.concatenate(chunks).astype(np.float32, copy=False)
    if audio.ndim != 1 or audio.size == 0:
        raise ValueError("Audio stream nije moguće pretvoriti u mono signal.")
    return audio


def command_transcribe(file_path):
    for source in accessible_sources():
        try:
            path = service.safe_path(source, file_path)
        except (ValueError, OSError):
            continue
        if not path.is_file() or path.suffix.lower() not in service.MEDIA_EXTENSIONS:
            continue
        try:
            audio_array = decode_audio_to_numpy(str(path))
            model = service._get_whisper_model()
            segments, _info = model.transcribe(audio_array, beam_size=5, vad_filter=True)
            transcript = []
            for segment in segments:
                text = str(getattr(segment, "text", "") or "").strip()
                if not text:
                    continue
                seconds = max(0, int(float(getattr(segment, "start", 0) or 0)))
                transcript.append(f"[{seconds // 60:02d}:{seconds % 60:02d}] {text}")
            content = "\n".join(transcript) if transcript else "[Transkripcija završena: govor nije detektovan.]"
            service.store_transcript(source["id"], path, content)
            output({"status": "ok", "path": str(path), "message": "Transkripcija završena", "content": content})
            return True
        except Exception as exc:
            output({"status": "error", "path": str(path), "message": str(exc) if isinstance(exc, (ValueError, RuntimeError)) else f"Transkripcija nije uspjela: {exc}"})
            return False
    output({"status": "error", "message": "Audio/video fajl nije dostupan u dozvoljenim Vault izvorima"})
    return False



def cleanup_expired_trash():
    """Remove expired Vault trash entries and their stored paths."""
    import shutil
    conn = service.connect()
    rows = conn.execute("SELECT id,source_id,trash_rel_path FROM vault_trash WHERE expires_at <= CURRENT_TIMESTAMP").fetchall()
    removed = 0
    for row in rows:
        source = service.source_by_id(row["source_id"])
        if source:
            root = Path(source["path"]).expanduser().resolve()
            trash_root = root / ".trash"
            relative = Path(str(row["trash_rel_path"]))
            candidate = root / relative
            try:
                if relative.is_absolute() or ".." in relative.parts or len(relative.parts) != 2 or relative.parts[0] != ".trash":
                    raise ValueError("Invalid trash path")
                if trash_root.is_symlink():
                    raise ValueError("Trash root cannot be a symlink")
                candidate.resolve().relative_to(trash_root.resolve())
                if candidate.is_symlink():
                    candidate.unlink()
                elif candidate.exists():
                    shutil.rmtree(candidate) if candidate.is_dir() else candidate.unlink()
            except (OSError, ValueError):
                pass
        conn.execute("DELETE FROM vault_trash WHERE id=?", (row["id"],))
        removed += 1
    conn.commit()
    conn.close()
    return {"removed": removed}



def command_templates():
    templates = []
    for source in accessible_sources():
        folder = Path(source["path"]).expanduser().resolve() / "_templates"
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.md")):
            templates.append({
                "source": source["name"],
                "name": path.stem,
                "path": str(path),
                "content": path.read_text(encoding="utf-8", errors="replace"),
            })
    output({"status": "ok", "templates": templates})


def command_create(title, content, subfolder=""):
    sources = accessible_sources()
    if not sources:
        output({"status": "error", "message": "Nema dostupnog Vault izvora"})
        raise SystemExit(1)
    source = sources[0]
    try:
        if source["id"] == service.first_source_id():
            service.ensure_templates(source)
        path = service.create_note(title, content, source, subfolder)
        output({"status": "ok", "path": path})
    except (ValueError, OSError, FileExistsError) as exc:
        output({"status": "error", "message": str(exc)})
        raise SystemExit(1)


def main(argv):
    if not argv:
        output({"status": "error", "message": "Nedostaje Vault komanda"})
        return 2
    action = argv[0]
    try:
        if action == "reindex":
            command_reindex()
        elif action == "search" and len(argv) >= 2:
            command_search(argv[1])
        elif action == "read" and len(argv) >= 2:
            command_read(argv[1])
        elif action == "transcribe" and len(argv) >= 2:
            if not command_transcribe(argv[1]):
                return 1
        elif action == "templates":
            command_templates()
        elif action == "create" and len(argv) >= 3:
            subfolder = argv[3] if len(argv) >= 4 else ""
            command_create(argv[1], argv[2], subfolder)
        else:
            output({"status": "error", "message": "Nepoznata ili nepotpuna Vault komanda"})
            return 2
    except Exception as exc:
        output({"status": "error", "message": str(exc)})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
