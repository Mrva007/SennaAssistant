from fastapi import FastAPI, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, HTMLResponse
from pathlib import Path
from core.database import init_db
from core.loader import load_modules
from core.runner import run_module_action
from core.llm_router import list_ollama_models
from core.agent import run_agent

BASE_DIR = Path(__file__).resolve().parent.parent
GUI_DIR = BASE_DIR / "gui"

app = FastAPI(title="SennaAssistant Core", version="0.2.0")
MODULES = {}

@app.on_event("startup")
def startup():
    global MODULES
    init_db()
    MODULES = load_modules()
    print(f"[SennaAssistant] Učitano modula: {list(MODULES.keys())}")

@app.get("/")
def serve_gui():
    return FileResponse(GUI_DIR / "index.html")

@app.get("/api/modules")
def get_modules():
    result = []
    for mod_id, mod in MODULES.items():
        result.append({
            "id": mod["id"],
            "name": mod["name"],
            "icon": mod.get("icon", "box"),
            "gui": mod.get("gui", {}),
            "actions": mod.get("actions", [])
        })
    return {"status": "ok", "modules": result}

@app.get("/api/modules/{module_id}/ui")
def get_module_ui(module_id: str):
    if module_id not in MODULES:
        raise HTTPException(status_code=404, detail="Modul nije pronađen")
    ui_file = Path(MODULES[module_id]["_path"]) / MODULES[module_id].get("gui", {}).get("entry_view", "ui.html")
    if not ui_file.exists():
        return HTMLResponse("<p>Ovaj modul nema grafički prikaz.</p>")
    return HTMLResponse(ui_file.read_text(encoding="utf-8"))

@app.post("/api/modules/{module_id}/{action_id}")
async def execute_action(module_id: str, action_id: str, payload: dict = {}):
    if module_id not in MODULES:
        raise HTTPException(status_code=404, detail="Modul nije pronađen")
    return await run_module_action(MODULES[module_id], action_id, payload)

@app.get("/api/agent/models")
async def get_agent_models():
    models = await list_ollama_models()
    return {"status": "ok", "models": models}

@app.post("/api/agent/chat")
async def agent_chat(payload: dict):
    message = payload.get("message", "").strip()
    model = payload.get("model", "").strip()
    history = payload.get("history", [])
    if not message or not model:
        raise HTTPException(status_code=400, detail="Nedostaje poruka ili naziv modela")
    try:
        return await run_agent(message, model, MODULES, history)
    except Exception as e:
        return {"status": "error", "message": f"Greška modela (provjeri da li model podržava alate): {str(e)}"}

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