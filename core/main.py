import json
import sqlite3
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Depends, Request, Response
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse

from core.database import init_db, get_db
from core.loader import load_modules
from core.runner import run_module_action
from core.llm_router import list_ollama_models
from core.agent import run_agent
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
    module_id: str, action_id: str, payload: dict = {},
    user: dict = Depends(require_active_user),
):
    check_module(module_id, user)
    return await run_module_action(MODULES[module_id], action_id, payload)


@app.get("/api/agent/models")
async def agent_models(user: dict = Depends(require_active_user)):
    return {"status": "ok", "models": await list_ollama_models()}


@app.post("/api/agent/chat")
async def agent_chat(payload: dict, user: dict = Depends(require_active_user)):
    message = payload.get("message", "").strip()
    model = payload.get("model", "").strip()
    if not message or not model:
        raise HTTPException(400, "Nedostaje poruka ili naziv modela")
    visible = {key: value for key, value in MODULES.items() if key in allowed_ids(user)}
    try:
        return await run_agent(message, model, visible, payload.get("history", []))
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
        """SELECT id,module,action,status,output,created_at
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
