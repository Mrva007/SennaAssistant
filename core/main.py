import asyncio
import json
import mimetypes
import re
import shutil
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from email import policy
from email.parser import BytesParser

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse

from core.database import init_db, get_db
from core.loader import load_modules
from core.runner import run_module_action
from core.llm_router import list_ollama_models
from core.agent import run_agent
from modules.vault import service as vault_service
from core.auth import (
    hash_password, verify_password, create_session,
    require_user, require_active_user, require_admin,
)

BASE_DIR = Path(__file__).resolve().parent.parent
GUI_DIR = BASE_DIR / "gui"
I18N_DIR = GUI_DIR / "i18n"
app = FastAPI(title="SennaAssistant Core", version="0.2.6")
MODULES = {}
COOKIE = "senna_session"
COOKIE_AGE = 30 * 24 * 60 * 60


@app.on_event("startup")
def startup():
    global MODULES
    init_db()
    MODULES = load_modules()
    from modules.vault.cli import cleanup_expired_trash
    cleanup_expired_trash()
    default_source_id = vault_service.first_source_id()
    if default_source_id is not None:
        default_source = vault_service.source_by_id(default_source_id)
        if default_source:
            try:
                vault_service.ensure_templates(default_source)
            except OSError as exc:
                print("[SennaAssistant] Vault šabloni trenutno nisu dostupni:", exc)
    print("[SennaAssistant] Učitano modula:", list(MODULES))


def allowed_ids(user):
    if user.get("role") == "admin":
        return set(MODULES)
    try:
        return {
            x for x in json.loads(user.get("allowed_modules") or "[]")
            if isinstance(x, str)
        }
    except (ValueError, TypeError):
        return set()


def module_list(user):
    permitted = allowed_ids(user)
    result = []
    for mid, mod in MODULES.items():
        if mid not in permitted:
            continue
        if mod.get("admin_only") and user.get("role") != "admin":
            continue
        result.append({
            "id": mod["id"],
            "name": mod.get("name", mid),
            "name_key": mod.get("name_key"),
            "icon": mod.get("icon", "box"),
            "gui": mod.get("gui", {}),
            "actions": mod.get("actions", []),
            "admin_only": bool(mod.get("admin_only", False)),
        })
    return sorted(
        result,
        key=lambda item: (item["gui"].get("menu_order", 99), item["name"].lower()),
    )


def check_module(mid, user):
    if mid not in MODULES:
        raise HTTPException(status_code=404, detail="Modul nije pronađen")
    module = MODULES[mid]
    if module.get("admin_only") and user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin required")
    if mid not in allowed_ids(user):
        raise HTTPException(status_code=403, detail="Module access denied")




def extract_device_info(request: Request) -> str:
    agent = request.headers.get("user-agent", "").lower()
    if "android" in agent:
        platform = "Android"
    elif "iphone" in agent or "ipad" in agent or "ipod" in agent:
        platform = "iOS"
    elif "windows" in agent:
        platform = "Windows"
    elif "mac os" in agent or "macintosh" in agent:
        platform = "macOS"
    elif "linux" in agent:
        platform = "Linux"
    else:
        platform = "Unknown device"

    if "edg/" in agent:
        browser = "Edge"
    elif "opr/" in agent or "opera" in agent:
        browser = "Opera"
    elif "firefox/" in agent:
        browser = "Firefox"
    elif "chrome/" in agent or "crios/" in agent:
        browser = "Chrome"
    elif "safari/" in agent:
        browser = "Safari"
    else:
        browser = "Browser"

    host = request.client.host if request.client else "unknown"
    return f"{platform} / {browser} ({host})"


def get_user_vault_sources(user: dict) -> list:
    return vault_service.user_sources(user)


def require_vault_access(user: dict) -> list:
    check_module("vault", user)
    return get_user_vault_sources(user)


def _vault_source_for_path(path_value: str, sources: list) -> tuple:
    for source in sources:
        try:
            resolved = vault_service.safe_path(source, path_value)
            if resolved.is_file():
                return source, resolved
        except (ValueError, OSError):
            continue
    raise HTTPException(404, "Fajl nije pronađen u dozvoljenim Vault izvorima")


def _vault_relative_folder(value):
    raw = str(value or "").strip().replace("\\", "/")
    if not raw:
        return ""
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise HTTPException(400, "Putanja foldera mora biti relativna")
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise HTTPException(400, "Putanja foldera nije ispravna")
    if any(part.startswith(".") or any(ord(char) < 32 for char in part) or any(char in '<>:"|?*' for char in part) for part in parts):
        raise HTTPException(400, "Naziv foldera sadrži nedozvoljene znakove")
    return "/".join(parts)


def _vault_folder_target(source, relative):
    root = Path(source["path"]).expanduser().resolve()
    current = root
    for part in relative.split("/"):
        current = current / part
        if current.is_symlink():
            raise HTTPException(400, "Putanja foldera ne smije prolaziti kroz simbolički link")
    target = vault_service.safe_path(source, relative)
    target.relative_to(root)
    return root, target


def _vault_user_list(values):
    if not isinstance(values, list) or any(not isinstance(value, str) for value in values):
        raise HTTPException(400, "allowed_users mora biti lista korisničkih imena")
    conn = get_db()
    if values:
        placeholders = ",".join("?" for _ in values)
        found = conn.execute(
            f"SELECT username FROM users WHERE username IN ({placeholders})", values
        ).fetchall()
        if len(found) != len(set(values)):
            conn.close()
            raise HTTPException(400, "Jedan ili više korisnika ne postoje")
    conn.close()
    return json.dumps(sorted(set(values)), ensure_ascii=False)


def clean_user(row):
    data = dict(row)
    data.pop("password_hash", None)
    data["must_change_password"] = bool(data.get("must_change_password", 0))
    return data


@app.on_event("startup")
def _ensure_data_dir():
    (BASE_DIR / "data").mkdir(exist_ok=True)


@app.get("/")
def serve_gui():
    return FileResponse(GUI_DIR / "index.html")


@app.post("/api/auth/login")
def login(payload: dict, response: Response):
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM users WHERE username=?",
        (str(payload.get("username", "")).strip(),),
    ).fetchone()
    conn.close()

    if not row or not verify_password(
        str(payload.get("password", "")), row["password_hash"]
    ):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    response.set_cookie(
        COOKIE, create_session(row["id"]), max_age=COOKIE_AGE,
        httponly=True, samesite="lax", path="/",
    )
    return {"status": "ok", "user": clean_user(row)}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    token = request.cookies.get(COOKIE)
    if token:
        conn = get_db()
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        conn.commit()
        conn.close()
    response.delete_cookie(COOKIE, path="/", httponly=True, samesite="lax")
    return {"status": "ok"}


@app.get("/api/i18n/languages")
def languages():
    result = []
    for path in sorted(I18N_DIR.glob("*.json")) if I18N_DIR.exists() else []:
        try:
            meta = json.loads(path.read_text(encoding="utf-8")).get("_meta", {})
            if meta.get("code") and meta.get("name"):
                result.append({"code": meta["code"], "name": meta["name"]})
        except (OSError, ValueError):
            pass
    return {"status": "ok", "languages": result}


@app.get("/api/auth/me")
def auth_me(user: dict = Depends(require_user)):
    return {"status": "ok", "user": user}


@app.patch("/api/auth/preferences")
def preferences(payload: dict, user: dict = Depends(require_user)):
    updates = {}

    if "theme" in payload:
        if payload["theme"] not in ("dark", "light"):
            raise HTTPException(400, "Invalid theme")
        updates["theme"] = payload["theme"]

    if "lang" in payload:
        lang = str(payload["lang"])
        if Path(lang).name != lang or not (I18N_DIR / (lang + ".json")).is_file():
            raise HTTPException(400, "Unsupported language")
        updates["lang"] = lang

    if "username" in payload:
        name = str(payload["username"]).strip()
        if len(name) < 2:
            raise HTTPException(400, "Username must contain at least 2 characters")
        updates["username"] = name

    if "password" in payload:
        new_password = str(payload.get("password", ""))
        old_password = str(payload.get("old_password", ""))
        if not new_password:
            raise HTTPException(400, "New password cannot be empty")
        if len(new_password) < 4:
            raise HTTPException(400, "New password must contain at least 4 characters")
        if new_password == old_password:
            raise HTTPException(400, "New password must be different from the current password")

        conn = get_db()
        row = conn.execute(
            "SELECT password_hash FROM users WHERE id=?", (user["id"],)
        ).fetchone()
        conn.close()
        if not row or not verify_password(old_password, row["password_hash"]):
            raise HTTPException(400, "Current password is incorrect")

        updates["password_hash"] = hash_password(new_password)
        updates["must_change_password"] = 0

    if not updates:
        return {"status": "ok", "user": user}

    conn = get_db()
    try:
        assignments = ", ".join(column + "=?" for column in updates)
        conn.execute(
            "UPDATE users SET " + assignments + " WHERE id=?",
            (*updates.values(), user["id"]),
        )
        conn.commit()
        row = conn.execute(
            """SELECT id,username,role,theme,lang,allowed_modules,
                      must_change_password,created_at
               FROM users WHERE id=?""",
            (user["id"],),
        ).fetchone()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(409, "Username already exists")
    conn.close()
    return {"status": "ok", "user": clean_user(row)}


@app.get("/api/modules")
def get_modules(user: dict = Depends(require_active_user)):
    return {"status": "ok", "modules": module_list(user)}


@app.get("/api/modules/{module_id}/ui")
def get_module_ui(module_id: str, user: dict = Depends(require_active_user)):
    check_module(module_id, user)
    path = (
        Path(MODULES[module_id]["_path"])
        / MODULES[module_id].get("gui", {}).get("entry_view", "ui.html")
    )
    return (
        HTMLResponse(path.read_text(encoding="utf-8"))
        if path.exists()
        else HTMLResponse("<p>Ovaj modul nema grafički prikaz.</p>")
    )


@app.post("/api/modules/{module_id}/{action_id}")
async def execute_action(
    module_id: str, action_id: str, request: Request, payload: dict = {},
    user: dict = Depends(require_active_user),
):
    check_module(module_id, user)
    return await run_module_action(
        MODULES[module_id], action_id, payload,
        user_info={
            "username": user["username"], "role": user["role"],
            "device": extract_device_info(request),
        },
    )


@app.get("/api/agent/models")
async def agent_models(user: dict = Depends(require_active_user)):
    return {"status": "ok", "models": await list_ollama_models()}


@app.post("/api/agent/chat")
async def agent_chat(payload: dict, request: Request, user: dict = Depends(require_active_user)):
    message = payload.get("message", "").strip()
    model = payload.get("model", "").strip()
    if not message or not model:
        raise HTTPException(400, "Nedostaje poruka ili naziv modela")
    visible = {
        key: value for key, value in MODULES.items()
        if key in allowed_ids(user)
        and (not value.get("admin_only") or user.get("role") == "admin")
    }
    try:
        return await run_agent(
            message, model, visible, payload.get("history", []),
            user_info={
                "username": f"{user['username']} (agent)",
                "role": user["role"],
                "device": extract_device_info(request),
            },
        )
    except Exception as exc:
        return {
            "status": "error",
            "message": "Greška modela (provjeri da li model podržava alate): " + str(exc),
        }


@app.get("/api/admin/users")
def admin_users(user: dict = Depends(require_admin)):
    conn = get_db()
    rows = conn.execute(
        """SELECT id,username,role,theme,lang,allowed_modules,
                  must_change_password,created_at
           FROM users ORDER BY username COLLATE NOCASE"""
    ).fetchall()
    conn.close()
    users = []
    for row in rows:
        item = dict(row)
        item["must_change_password"] = bool(item.get("must_change_password", 0))
        users.append(item)
    return {"status": "ok", "users": users}


@app.post("/api/admin/users")
def admin_create(payload: dict, user: dict = Depends(require_admin)):
    name = str(payload.get("username", "")).strip()
    password = str(payload.get("password", ""))
    role = payload.get("role", "user")
    allowed = payload.get("allowed_modules", ["ai_agent"])

    if len(name) < 2 or len(password) < 4:
        raise HTTPException(400, "Username 2+ characters; password 4+ characters")
    if role not in ("admin", "user") or not isinstance(allowed, list):
        raise HTTPException(400, "Invalid role or module list")
    if any(
        not isinstance(module_id, str)
        or module_id not in MODULES
        or MODULES[module_id].get("admin_only")
        for module_id in allowed
    ):
        raise HTTPException(400, "Invalid or admin-only module")

    conn = get_db()
    try:
        conn.execute(
            """INSERT INTO users
               (username,password_hash,role,allowed_modules,must_change_password)
               VALUES(?,?,?,?,1)""",
            (name, hash_password(password), role, json.dumps(allowed)),
        )
        conn.commit()
        user_id = conn.execute(
            "SELECT id FROM users WHERE username=?", (name,)
        ).fetchone()["id"]
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(409, "Username already exists")
    conn.close()
    return {"status": "ok", "id": user_id}


@app.patch("/api/admin/users/{user_id}")
def admin_update(user_id: int, payload: dict, user: dict = Depends(require_admin)):
    changes = {}

    if "role" in payload:
        if payload["role"] not in ("admin", "user"):
            raise HTTPException(400, "Invalid role")
        changes["role"] = payload["role"]

    if "allowed_modules" in payload:
        values = payload["allowed_modules"]
        if not isinstance(values, list) or any(
            not isinstance(module_id, str)
            or module_id not in MODULES
            or MODULES[module_id].get("admin_only")
            for module_id in values
        ):
            raise HTTPException(400, "Invalid or admin-only module list")
        changes["allowed_modules"] = json.dumps(values)

    if "password" in payload:
        password = str(payload["password"])
        if len(password) < 4:
            raise HTTPException(400, "Password must contain at least 4 characters")
        changes["password_hash"] = hash_password(password)
        changes["must_change_password"] = 1

    conn = get_db()
    if not conn.execute("SELECT id FROM users WHERE id=?", (user_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "User not found")

    if changes:
        assignments = ", ".join(column + "=?" for column in changes)
        conn.execute(
            "UPDATE users SET " + assignments + " WHERE id=?",
            (*changes.values(), user_id),
        )
        if "password_hash" in changes:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()
    conn.close()
    return {"status": "ok"}


@app.delete("/api/admin/users/{user_id}")
def admin_delete(user_id: int, user: dict = Depends(require_admin)):
    if user_id == user["id"]:
        raise HTTPException(400, "You cannot delete your own account")
    conn = get_db()
    conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
    cur = conn.execute("DELETE FROM users WHERE id=?", (user_id,))
    conn.commit()
    conn.close()
    if not cur.rowcount:
        raise HTTPException(404, "User not found")
    return {"status": "ok"}



@app.get("/api/admin/logs")
def admin_logs(limit: int = 100, user: dict = Depends(require_admin)):
    limit = max(1, min(limit, 1000))
    conn = get_db()
    rows = conn.execute(
        """SELECT id,module,action,status,output,username,device,created_at
           FROM logs ORDER BY id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    conn.close()
    return {"status": "ok", "logs": [dict(row) for row in rows]}


@app.delete("/api/admin/logs")
def admin_clear_logs(user: dict = Depends(require_admin)):
    conn = get_db()
    conn.execute("DELETE FROM logs")
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.get("/api/admin/system-modules")
def admin_system_modules(user: dict = Depends(require_admin)):
    modules = []
    for module_id, module in MODULES.items():
        modules.append({
            "id": module.get("id", module_id),
            "name": module.get("name", module_id),
            "version": module.get("version", ""),
            "enabled": bool(module.get("enabled", False)),
            "admin_only": bool(module.get("admin_only", False)),
            "actions_count": len(module.get("actions", [])),
        })
    modules.sort(key=lambda item: item["id"].lower())
    return {"status": "ok", "modules": modules}




@app.get("/api/vault/sources")
def vault_sources(user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    if user.get("role") == "admin":
        return {"status": "ok", "sources": sources}
    return {
        "status": "ok",
        "sources": [
            {"id": item["id"], "name": item["name"], "path": item["path"]}
            for item in sources
        ],
    }


@app.post("/api/vault/sources")
def vault_add_source(payload: dict, user: dict = Depends(require_admin)):
    name = str(payload.get("name", "")).strip()
    path_value = str(payload.get("path", "")).strip()
    mode = payload.get("access_mode", "all")
    if not name or not path_value or mode not in ("all", "restricted"):
        raise HTTPException(400, "Naziv, putanja i ispravan access_mode su obavezni")
    allowed = _vault_user_list(payload.get("allowed_users", []))
    path = Path(path_value).expanduser().resolve()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(400, f"Nije moguće pristupiti folderu: {exc}")
    conn = get_db()
    try:
        cur = conn.execute(
            "INSERT INTO vault_sources(name,path,access_mode,allowed_users) VALUES(?,?,?,?)",
            (name, str(path), mode, allowed),
        )
        conn.commit()
        source_id = cur.lastrowid
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(409, "Ovaj folder je već registrovan")
    conn.close()
    source = vault_service.source_by_id(source_id)
    if source_id == vault_service.first_source_id():
        vault_service.ensure_templates(source)
    result = vault_service.reindex_source(source_id)
    return {"status": "ok", "id": source_id, "index": result}


@app.patch("/api/vault/sources/{source_id}")
def vault_update_source(source_id: int, payload: dict, user: dict = Depends(require_admin)):
    changes = {}
    if "name" in payload:
        name = str(payload["name"]).strip()
        if not name:
            raise HTTPException(400, "Naziv izvora ne može biti prazan")
        changes["name"] = name
    if "access_mode" in payload:
        if payload["access_mode"] not in ("all", "restricted"):
            raise HTTPException(400, "Neispravan access_mode")
        changes["access_mode"] = payload["access_mode"]
    if "allowed_users" in payload:
        changes["allowed_users"] = _vault_user_list(payload["allowed_users"])
    conn = get_db()
    if not conn.execute("SELECT id FROM vault_sources WHERE id=?", (source_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "Vault izvor nije pronađen")
    if changes:
        assignments = ", ".join(key + "=?" for key in changes)
        conn.execute(
            "UPDATE vault_sources SET " + assignments + " WHERE id=?",
            (*changes.values(), source_id),
        )
        conn.commit()
    conn.close()
    return {"status": "ok"}


@app.delete("/api/vault/sources/{source_id}")
def vault_delete_source(source_id: int, user: dict = Depends(require_admin)):
    conn = get_db()
    if not conn.execute("SELECT id FROM vault_sources WHERE id=?", (source_id,)).fetchone():
        conn.close()
        raise HTTPException(404, "Vault izvor nije pronađen")
    conn.execute("DELETE FROM vault_files WHERE source_id=?", (source_id,))
    conn.execute("DELETE FROM vault_fts WHERE CAST(source_id AS INTEGER)=?", (source_id,))
    conn.execute("DELETE FROM vault_sources WHERE id=?", (source_id,))
    conn.commit()
    conn.close()
    return {"status": "ok", "disk_files_deleted": False}


@app.post("/api/vault/reindex")
def vault_reindex(user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    try:
        results = vault_service.reindex_all(sources)
        return {"status": "ok", "results": results}
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/vault/files")
def vault_files(source_id: int | None = None, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    if source_id is not None:
        sources = [source for source in sources if source["id"] == source_id]
        if not sources:
            raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    result, folders = [], []
    for source in sources:
        for item in vault_service.list_files(source):
            item["source_id"] = source["id"]
            item["source_name"] = source["name"]
            result.append(item)
        visible = vault_service.list_folders(source)
        folders.extend(visible if source_id is not None else [{"source_id": source["id"], "path": item} for item in visible])
    return {"status": "ok", "files": result, "folders": folders}


@app.post("/api/vault/folders")
def vault_create_folder(payload: dict, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    try:
        source_id = int(payload.get("source_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "source_id nije ispravan")
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    folder_path = _vault_relative_folder(payload.get("folder_path", ""))
    if not folder_path:
        raise HTTPException(400, "Naziv podfoldera je obavezan")
    try:
        target = vault_service.safe_path(source, folder_path)
        target.mkdir(parents=True, exist_ok=True)
        return {"status": "ok", "folders": vault_service.list_folders(source)}
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/vault/folders/rename")
def vault_rename_folder(payload: dict, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    try:
        source_id = int(payload.get("source_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "source_id nije ispravan")
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    folder_path = _vault_relative_folder(payload.get("folder_path", ""))
    new_name = _vault_relative_folder(payload.get("new_name", ""))
    if not folder_path or not new_name or "/" in new_name:
        raise HTTPException(400, "Korijen nije moguće preimenovati; novi naziv mora biti jedna komponenta")
    if folder_path == "_templates" or folder_path.startswith("_templates/") or new_name == "_templates":
        raise HTTPException(403, "Sistemski folder se ne može preimenovati")
    try:
        root, target = _vault_folder_target(source, folder_path)
        if not target.is_dir():
            raise HTTPException(404, "Folder nije pronađen")
        renamed = target.with_name(new_name)
        if renamed.exists():
            raise HTTPException(409, "Folder sa tim nazivom već postoji")
        target.rename(renamed)
        reindex_result = vault_service.reindex_source(source_id)
        return {"status": "ok", "folder_path": renamed.relative_to(root).as_posix(), "reindex": reindex_result}
    except HTTPException:
        raise
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/vault/folders")
def vault_delete_folder(source_id: int, folder_path: str, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    relative = _vault_relative_folder(folder_path)
    if not relative:
        raise HTTPException(400, "Korijen Vault izvora nije moguće obrisati")
    if relative == "_templates" or relative.startswith("_templates/") or relative == ".trash" or relative.startswith(".trash/"):
        raise HTTPException(403, "Sistemski folder nije moguće obrisati")
    try:
        _root, target = _vault_folder_target(source, relative)
        if not target.is_dir():
            raise HTTPException(404, "Folder nije pronađen")
        result = _vault_trash_item(source, target, "folder", user.get("username", "unknown"))
        return {"status": "ok", "folders": vault_service.list_folders(source), **result}
    except HTTPException:
        raise
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/vault/move")
def vault_move_item(payload: dict, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    try:
        source_id = int(payload.get("source_id"))
    except (TypeError, ValueError):
        raise HTTPException(400, "source_id nije ispravan")
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    item_type = str(payload.get("item_type", "")).strip().lower()
    if item_type not in ("file", "folder"):
        raise HTTPException(400, "item_type mora biti file ili folder")
    raw_path = str(payload.get("path", "")).strip()
    if not raw_path:
        raise HTTPException(400, "Putanja stavke je obavezna")
    raw_target = str(payload.get("target_folder", "") or "").strip().replace("\\", "/")
    target_relative = "" if raw_target in ("", "/") else _vault_relative_folder(raw_target)
    if target_relative == "_templates" or target_relative.startswith("_templates/"):
        raise HTTPException(403, "Sistemski folder _templates nije dozvoljeno odredište")
    try:
        root, destination_dir = _vault_folder_target(source, target_relative)
        if not destination_dir.is_dir():
            raise HTTPException(404, "Odredišni folder nije pronađen")
        if item_type == "folder":
            relative = _vault_relative_folder(raw_path)
            if not relative:
                raise HTTPException(400, "Korijen Vault izvora nije moguće premještati")
            if relative == "_templates" or relative.startswith("_templates/"):
                raise HTTPException(403, "Sistemski folder _templates nije moguće premještati")
            _root, target = _vault_folder_target(source, relative)
            if not target.is_dir():
                raise HTTPException(404, "Folder nije pronađen")
            if target_relative == relative or target_relative.startswith(relative + "/"):
                raise HTTPException(400, "Folder nije moguće premjestiti u samog sebe ili njegov podfolder")
            destination = destination_dir / target.name
            if destination.exists():
                raise HTTPException(409, "Stavka sa istim nazivom već postoji u odredišnom folderu")
            shutil.move(str(target), str(destination))
        else:
            candidate = Path(raw_path).expanduser()
            if not candidate.is_absolute():
                if any(part in ("..", ".") for part in candidate.parts):
                    raise HTTPException(400, "Putanja fajla nije ispravna")
                candidate = root / candidate
            try:
                lexical_relative = candidate.relative_to(root)
            except ValueError:
                raise HTTPException(400, "Fajl mora biti unutar korijena Vault izvora")
            if any(part in ("..", ".") for part in lexical_relative.parts):
                raise HTTPException(400, "Putanja fajla nije ispravna")
            current = root
            for part in lexical_relative.parts:
                current = current / part
                if current.is_symlink():
                    raise HTTPException(400, "Putanja fajla ne smije prolaziti kroz simbolički link")
            target = candidate.resolve(strict=True)
            target.relative_to(root)
            if not target.is_file():
                raise HTTPException(404, "Fajl nije pronađen")
            relative = target.relative_to(root).as_posix()
            if relative == "_templates" or relative.startswith("_templates/"):
                raise HTTPException(403, "Sistemski fajlovi _templates se ne mogu premještati")
            destination = destination_dir / target.name
            if destination == target:
                return {"status": "ok", "path": str(target), "relative_path": relative}
            if destination.exists():
                raise HTTPException(409, "Fajl sa istim nazivom već postoji u odredišnom folderu")
            shutil.move(str(target), str(destination))
        reindex_result = vault_service.reindex_source(source_id)
        moved = destination.resolve()
        return {"status": "ok", "path": str(moved), "relative_path": moved.relative_to(root).as_posix(), "reindex": reindex_result}
    except HTTPException:
        raise
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/vault/properties")
def vault_item_properties(source_id: int, item_type: str, path: str, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    item_type = str(item_type).strip().lower()
    if item_type not in ("file", "folder"):
        raise HTTPException(400, "item_type mora biti file ili folder")
    raw_path = str(path or "").strip()
    if not raw_path:
        raise HTTPException(400, "Putanja stavke je obavezna")
    try:
        root = Path(source["path"]).expanduser().resolve()
        if item_type == "folder":
            relative = _vault_relative_folder(raw_path)
            if not relative:
                raise HTTPException(400, "Svojstva korijena izvora nisu dostupna iz stabla")
            _root, target = _vault_folder_target(source, relative)
        else:
            candidate = Path(raw_path).expanduser()
            if not candidate.is_absolute():
                if any(part in ("..", ".") for part in candidate.parts):
                    raise HTTPException(400, "Putanja fajla nije ispravna")
                candidate = root / candidate
            try:
                lexical_relative = candidate.relative_to(root)
            except ValueError:
                raise HTTPException(400, "Fajl mora biti unutar korijena Vault izvora")
            if any(part in ("..", ".") for part in lexical_relative.parts):
                raise HTTPException(400, "Putanja fajla nije ispravna")
            current = root
            for part in lexical_relative.parts:
                current = current / part
                if current.is_symlink():
                    raise HTTPException(400, "Putanja fajla ne smije prolaziti kroz simbolički link")
            target = candidate.resolve(strict=True)
            target.relative_to(root)
        if not target.exists() or (item_type == "file" and not target.is_file()) or (item_type == "folder" and not target.is_dir()):
            raise HTTPException(404, "Stavka nije pronađena")
        stat = target.stat()
        result = {
            "status": "ok", "name": target.name,
            "relative_path": target.relative_to(root).as_posix(),
            "full_path": str(target), "item_type": item_type,
            "extension": target.suffix.lower() if item_type == "file" else "",
            "size_bytes": stat.st_size if item_type == "file" else 0,
            "modified_at": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(),
        }
        if item_type == "folder":
            file_count = folder_count = total_size = 0
            for child in target.rglob("*"):
                if child.is_symlink():
                    continue
                try:
                    child.resolve().relative_to(root)
                    if child.is_file():
                        file_count += 1
                        total_size += child.stat().st_size
                    elif child.is_dir():
                        folder_count += 1
                except (OSError, ValueError):
                    continue
            result.update({"file_count": file_count, "folder_count": folder_count, "size_bytes": total_size})
        return result
    except HTTPException:
        raise
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))



@app.get("/api/vault/trash")
def vault_list_trash(source_id: int, user: dict = Depends(require_active_user)):
    from modules.vault.cli import cleanup_expired_trash
    cleanup_expired_trash()
    sources = require_vault_access(user)
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    conn = get_db()
    rows = conn.execute(
        """SELECT id,source_id,item_type,name,original_rel_path,trash_rel_path,deleted_by,deleted_at,expires_at,
                  MAX(0, CAST((julianday(expires_at)-julianday('now')) AS INTEGER)) AS remaining_days
           FROM vault_trash WHERE source_id=? ORDER BY deleted_at DESC""", (source_id,)
    ).fetchall()
    conn.close()
    result = []
    for row in rows:
        item = dict(row)
        try:
            _root, _trash, target = _vault_trash_path(source, item["trash_rel_path"])
            if target.exists() and not target.is_symlink():
                if target.is_file():
                    item["size_bytes"] = target.stat().st_size
                else:
                    count = size = 0
                    for child in target.rglob("*"):
                        if child.is_symlink(): continue
                        try:
                            child.resolve().relative_to(target.resolve())
                            if child.is_file(): count += 1; size += child.stat().st_size
                        except (OSError, ValueError): continue
                    item["size_bytes"], item["file_count"] = size, count
        except (OSError, HTTPException):
            item["size_bytes"] = 0
        result.append(item)
    return {"status": "ok", "items": result, "count": len(result)}


@app.post("/api/vault/trash/restore")
def vault_restore_trash(payload: dict, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    try: trash_id = int(payload.get("trash_id"))
    except (TypeError, ValueError): raise HTTPException(400, "trash_id nije ispravan")
    mode = str(payload.get("mode", "original")).strip().lower()
    if mode not in ("original", "create_original", "custom"):
        raise HTTPException(400, "Nepoznat način vraćanja")
    conn = get_db()
    row = conn.execute("SELECT * FROM vault_trash WHERE id=?", (trash_id,)).fetchone()
    conn.close()
    if not row: raise HTTPException(404, "Stavka nije pronađena u Kanti")
    entry = dict(row)
    source = next((item for item in sources if item["id"] == entry["source_id"]), None)
    if not source: raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    root, _trash_root, trashed = _vault_trash_path(source, entry["trash_rel_path"])
    if not trashed.exists() or trashed.is_symlink(): raise HTTPException(404, "Sadržaj Kante nije pronađen")
    original = Path(entry["original_rel_path"])
    if original.is_absolute() or ".." in original.parts: raise HTTPException(400, "Originalna putanja nije ispravna")
    original_parent = original.parent.as_posix()
    if original_parent == ".": original_parent = ""
    if mode == "original":
        if original_parent:
            try:
                _root, destination_dir = _vault_folder_target(source, _vault_relative_folder(original_parent))
            except HTTPException as exc:
                if exc.status_code == 404:
                    return {"status": "ok", "needs_choice": True, "missing_parent": original_parent}
                raise
            if not destination_dir.is_dir():
                return {"status": "ok", "needs_choice": True, "missing_parent": original_parent}
        else: destination_dir = root
    elif mode == "create_original":
        if original_parent:
            safe_parent = _vault_relative_folder(original_parent)
            current = root
            for part in safe_parent.split("/"):
                current = current / part
                if current.is_symlink(): raise HTTPException(400, "Originalna putanja ne smije prolaziti kroz simbolički link")
            destination_dir = root / safe_parent
            destination_dir.mkdir(parents=True, exist_ok=True)
            destination_dir = destination_dir.resolve()
            destination_dir.relative_to(root)
        else: destination_dir = root
    else:
        raw_target = str(payload.get("target_folder", "") or "").strip().replace("\\", "/")
        target_relative = "" if raw_target in ("", "/") else _vault_relative_folder(raw_target)
        if target_relative == "_templates" or target_relative.startswith("_templates/") or target_relative == ".trash" or target_relative.startswith(".trash/"):
            raise HTTPException(403, "Sistemski folder nije dozvoljena lokacija za vraćanje")
        _root, destination_dir = _vault_folder_target(source, target_relative)
        if not destination_dir.is_dir(): raise HTTPException(404, "Odredišni folder nije pronađen")
    destination = destination_dir / entry["name"]
    if destination.exists(): raise HTTPException(409, "Na odredištu već postoji stavka istog naziva")
    try:
        shutil.move(str(trashed), str(destination))
        conn = get_db()
        try:
            conn.execute("DELETE FROM vault_trash WHERE id=?", (trash_id,)); conn.commit()
        except Exception:
            conn.rollback()
            if destination.exists() and not trashed.exists(): shutil.move(str(destination), str(trashed))
            raise
        finally: conn.close()
        reindex = vault_service.reindex_source(entry["source_id"])
        return {"status": "ok", "path": str(destination.resolve()), "relative_path": destination.resolve().relative_to(root).as_posix(), "reindex": reindex}
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"Vraćanje nije uspjelo: {exc}")


@app.delete("/api/vault/trash/{trash_id}")
def vault_delete_trash_item(trash_id: int, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    conn = get_db()
    row = conn.execute("SELECT * FROM vault_trash WHERE id=?", (trash_id,)).fetchone()
    if not row:
        conn.close(); raise HTTPException(404, "Stavka nije pronađena u Kanti")
    entry = dict(row)
    source = next((item for item in sources if item["id"] == entry["source_id"]), None)
    if not source:
        conn.close(); raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    try:
        _root, _trash_root, target = _vault_trash_path(source, entry["trash_rel_path"])
        if target.exists() and not target.is_symlink():
            shutil.rmtree(target) if target.is_dir() else target.unlink()
        conn.execute("DELETE FROM vault_trash WHERE id=?", (trash_id,)); conn.commit()
        return {"status": "ok", "trash_id": trash_id}
    except HTTPException:
        conn.rollback()
        raise
    except (OSError, ValueError) as exc:
        conn.rollback(); raise HTTPException(400, f"Trajno brisanje nije uspjelo: {exc}")
    finally:
        conn.close()




@app.get("/api/vault/search")
def vault_search(q: str, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    return {"status": "ok", "results": vault_service.search_sources(q, sources)}


@app.get("/api/vault/file")
def vault_read_file(path: str, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source, target = _vault_source_for_path(path, sources)
    try:
        if target.suffix.lower() in (".md", ".txt"):
            content = target.read_text(encoding="utf-8", errors="replace")
        elif target.suffix.lower() in vault_service.MEDIA_EXTENSIONS:
            content = vault_service.indexed_content(str(target))
            if content is None:
                content = "[Transkript još nije dostupan. Pokrenite transkripciju.]"
        else:
            content = vault_service.indexed_content(str(target))
            if content is None:
                content = vault_service.extract_text(target)
        transcript_segments = []
        if target.suffix.lower() in vault_service.MEDIA_EXTENSIONS:
            conn = get_db()
            try:
                row = conn.execute("SELECT transcript_segments FROM vault_files WHERE path=?", (str(target.resolve()),)).fetchone()
            finally:
                conn.close()
            if row and row["transcript_segments"]:
                try:
                    parsed = json.loads(row["transcript_segments"])
                    transcript_segments = parsed if isinstance(parsed, list) else []
                except (TypeError, ValueError):
                    transcript_segments = []
        return {
            "status": "ok", "path": str(target), "source_id": source["id"],
            "name": target.name, "ext": target.suffix.lower(), "content": content,
            "transcript_segments": transcript_segments,
            "editable": target.suffix.lower() in (".md", ".txt"),
        }
    except (OSError, ValueError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/vault/media")
def vault_media(path: str, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source, target = _vault_source_for_path(path, sources)
    if target.suffix.lower() not in vault_service.MEDIA_EXTENSIONS:
        raise HTTPException(400, "Podržani su samo audio/video fajlovi")
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media_type)


@app.post("/api/vault/transcribe")
async def vault_transcribe(payload: dict, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    path_value = str(payload.get("path", "")).strip()
    if not path_value:
        raise HTTPException(400, "Putanja fajla je obavezna")
    source, target = _vault_source_for_path(path_value, sources)
    if target.suffix.lower() not in vault_service.MEDIA_EXTENSIONS:
        raise HTTPException(400, "Transkripcija je podržana samo za audio/video fajlove")
    try:
        result = await asyncio.to_thread(vault_service.transcribe_file, source["id"], target)
        if not result or result.get("error") or not result.get("indexed"):
            error = (result or {}).get("error") or (result or {}).get("message") or "Transkripcija nije završena."
            return {"status": "error", "message": str(error), "content": (result or {}).get("content", "")}
        return {"status": "ok", "message": "Transkripcija je završena", "content": result.get("content", ""), "text": result.get("content", ""), "segments": result.get("segments", [])}
    except Exception as exc:
        error = str(exc) or exc.__class__.__name__
        print(f"[Vault] API transkripcija nije uspjela za '{target}': {error}")
        return {"status": "error", "message": f"Transkripcija nije uspjela: {error}", "content": ""}


@app.post("/api/vault/file")
def vault_save_file(payload: dict, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source_id = payload.get("source_id")
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    filename = str(payload.get("path", "")).strip()
    if not filename or Path(filename).suffix.lower() not in (".md", ".txt"):
        raise HTTPException(400, "Moguće je čuvati samo .md i .txt fajlove")
    try:
        target = vault_service.safe_path(source, filename)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(payload.get("content", "")), encoding="utf-8")
        conn = get_db()
        vault_service.index_one(conn, source["id"], target)
        conn.commit()
        conn.close()
        return {"status": "ok", "path": str(target)}
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/vault/upload")
async def vault_upload(request: Request, source_id: int, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type.lower():
        raise HTTPException(400, "Očekivan je multipart/form-data upload")
    body = await request.body()
    if len(body) > 50 * 1024 * 1024:
        raise HTTPException(413, "Fajl je veći od 50 MB")
    try:
        raw = (b"Content-Type: " + content_type.encode("utf-8") + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
        message = BytesParser(policy=policy.default).parsebytes(raw)
        uploaded, subfolder_value = None, ""
        for part in message.iter_parts():
            if part.get_content_disposition() != "form-data":
                continue
            field_name = part.get_param("name", header="content-disposition")
            if field_name == "subfolder":
                subfolder_value = (part.get_payload(decode=True) or b"").decode("utf-8", errors="replace").strip()
            elif field_name == "file":
                uploaded = (part.get_filename(), part.get_payload(decode=True) or b"")
        if not uploaded or not uploaded[0]:
            raise HTTPException(400, "Nije pronađen upload fajl")
        filename = Path(uploaded[0].replace("\\", "/")).name
        if Path(filename).suffix.lower() not in vault_service.SUPPORTED:
            raise HTTPException(400, "Nepodržan format fajla")
        subfolder = _vault_relative_folder(subfolder_value)
        relative_target = f"{subfolder}/{filename}" if subfolder else filename
        target = vault_service.safe_path(source, relative_target)
        if target.exists():
            stem, suffix = target.stem, target.suffix
            counter = 1
            while target.exists():
                relative_target = f"{subfolder}/{stem}_{counter}{suffix}" if subfolder else f"{stem}_{counter}{suffix}"
                target = vault_service.safe_path(source, relative_target)
                counter += 1
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(uploaded[1])
        index_result = await asyncio.to_thread(vault_service.index_path, source["id"], target)
        response = {"status": "ok", "path": str(target), "name": target.name}
        if index_result.get("error"):
            response["transcription_error"] = index_result["error"]
        return response
    except HTTPException:
        raise
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@app.get("/api/vault/templates")
def vault_templates(source_id: int, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source = next((item for item in sources if item["id"] == source_id), None)
    if not source:
        raise HTTPException(403, "Nemate pristup ovom Vault izvoru")
    root = Path(source["path"]).expanduser().resolve()
    template_dir = root / "_templates"
    templates = []
    if template_dir.is_dir():
        template_root = template_dir.resolve()
        try:
            template_root.relative_to(root)
        except ValueError:
            raise HTTPException(400, "Vault šabloni moraju biti unutar izvora")
        for path in sorted(template_root.glob("*.md"), key=lambda item: item.name.lower()):
            try:
                resolved = path.resolve()
                resolved.relative_to(template_root)
                if resolved.is_file():
                    templates.append({"name": resolved.stem, "content": resolved.read_text(encoding="utf-8", errors="replace")})
            except (OSError, ValueError):
                continue
    return {"status": "ok", "templates": templates}



def _vault_trash_path(source, trash_rel_path):
    root = Path(source["path"]).expanduser().resolve()
    relative = Path(str(trash_rel_path))
    if relative.is_absolute() or ".." in relative.parts:
        raise HTTPException(400, "Putanja Kante nije ispravna")
    trash_root = root / ".trash"
    if trash_root.is_symlink():
        raise HTTPException(400, "Kanta za smeće ne smije biti simbolički link")
    candidate = root / relative
    if len(relative.parts) != 2 or relative.parts[0] != ".trash":
        raise HTTPException(400, "Putanja Kante nije ispravna")
    if candidate.is_symlink():
        raise HTTPException(400, "Stavka Kante ne smije biti simbolički link")
    try:
        candidate.resolve().relative_to(trash_root.resolve())
    except ValueError:
        raise HTTPException(400, "Putanja nije unutar Kante za smeće")
    return root, trash_root, candidate


def _vault_trash_item(source, target, item_type, username):
    import time
    from datetime import timedelta
    root = Path(source["path"]).expanduser().resolve()
    if target.is_symlink():
        raise HTTPException(400, "Simbolički link nije dozvoljeno premještati u Kantu")
    relative = target.resolve().relative_to(root).as_posix()
    if relative == ".trash" or relative.startswith(".trash/") or relative == "_templates" or relative.startswith("_templates/"):
        raise HTTPException(403, "Sistemske stavke nije moguće brisati")
    trash_root = root / ".trash"
    trash_root.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", target.name).rstrip(". ") or "item"
    trash_name = f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{uuid.uuid4().hex[:8]}_{safe_name}"
    destination = trash_root / trash_name
    conn = get_db()
    try:
        shutil.move(str(target), str(destination))
        # SQLite CURRENT_TIMESTAMP uses "YYYY-MM-DD HH:MM:SS"; keep the same sortable UTC format.
        expires_at = (datetime.utcnow() + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S")
        cursor = conn.execute(
            """INSERT INTO vault_trash
               (source_id,item_type,name,original_rel_path,trash_rel_path,deleted_by,expires_at)
               VALUES(?,?,?,?,?,?,?)""",
            (source["id"], item_type, target.name, relative, (Path(".trash") / trash_name).as_posix(), username or "unknown", expires_at),
        )
        if item_type == "file":
            conn.execute("DELETE FROM vault_files WHERE path=? AND source_id=?", (str(target), source["id"]))
            conn.execute("DELETE FROM vault_fts WHERE path=? AND source_id=?", (str(target), source["id"]))
        else:
            for row in conn.execute("SELECT path FROM vault_files WHERE source_id=?", (source["id"],)).fetchall():
                try:
                    Path(row["path"]).relative_to(target)
                except ValueError:
                    continue
                conn.execute("DELETE FROM vault_files WHERE path=? AND source_id=?", (row["path"], source["id"]))
                conn.execute("DELETE FROM vault_fts WHERE path=? AND source_id=?", (row["path"], source["id"]))
        conn.commit()
        return {"trash_id": cursor.lastrowid, "name": target.name, "expires_at": expires_at}
    except Exception:
        conn.rollback()
        if destination.exists() and not target.exists():
            try: shutil.move(str(destination), str(target))
            except OSError: pass
        raise
    finally:
        conn.close()




@app.delete("/api/vault/file")
def vault_delete_file(path: str, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    source, target = _vault_source_for_path(path, sources)
    root = Path(source["path"]).expanduser().resolve()
    if target == root or not target.is_file():
        raise HTTPException(400, "Nije dozvoljeno premještanje korijena Vault izvora ili direktorija u Kantu")
    result = _vault_trash_item(source, target, "file", user.get("username", "unknown"))
    return {"status": "ok", "path": str(target), **result}


@app.post("/api/vault/rename")
def vault_rename_file(payload: dict, user: dict = Depends(require_active_user)):
    sources = require_vault_access(user)
    path_value = str(payload.get("path", "")).strip()
    new_name = str(payload.get("new_name", "")).strip()
    if not path_value or not new_name:
        raise HTTPException(400, "Putanja i novi naziv su obavezni")
    source, target = _vault_source_for_path(path_value, sources)
    if not target.is_file():
        raise HTTPException(400, "Moguće je preimenovati samo fajl")
    if any(char in new_name for char in '<>:"/\\\\|?*') or any(ord(char) < 32 for char in new_name):
        raise HTTPException(400, "Novi naziv sadrži nedozvoljene znakove")
    if new_name.endswith((".", " ")) or len(new_name) > 180 or new_name in (".", ".."):
        raise HTTPException(400, "Novi naziv nije ispravan")
    suffix = target.suffix
    supplied_suffix = Path(new_name).suffix
    if supplied_suffix and supplied_suffix.lower() != suffix.lower():
        raise HTTPException(400, "Ekstenzija fajla mora ostati ista")
    destination = target.with_name(new_name if supplied_suffix else new_name + suffix)
    if destination == target:
        return {"status": "ok", "path": str(target), "name": target.name}
    if destination.exists():
        raise HTTPException(409, "Fajl s tim nazivom već postoji")
    try:
        destination.resolve().relative_to(Path(source["path"]).expanduser().resolve())
    except ValueError:
        raise HTTPException(400, "Nova putanja nije unutar Vault izvora")
    try:
        target.rename(destination)
        conn = get_db()
        try:
            conn.execute("UPDATE vault_files SET path=? WHERE path=? AND source_id=?", (str(destination), str(target), source["id"]))
            conn.execute("UPDATE vault_fts SET path=?, title=? WHERE path=?", (str(destination), destination.stem, str(target)))
            conn.commit()
        except Exception:
            conn.rollback()
            try:
                destination.rename(target)
            except OSError:
                pass
            raise
        finally:
            conn.close()
    except OSError as exc:
        raise HTTPException(400, f"Preimenovanje nije uspjelo: {exc}")
    return {"status": "ok", "path": str(destination), "name": destination.name}


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    await ws.send_json({"type": "connected", "message": "SennaAssistant Core aktivan"})
    try:
        while True:
            data = await ws.receive_json()
            await ws.send_json({"type": "echo", "received": data})
    except WebSocketDisconnect:
        pass


app.mount("/gui", StaticFiles(directory=GUI_DIR), name="gui")
