import asyncio
import json
import subprocess
import sys
from pathlib import Path
from core.database import get_db

def _exec_sync(cmd: list, cwd: str):
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd
    )

async def run_module_action(module: dict, action_id: str, params: dict) -> dict:
    actions = {a["action_id"]: a for a in module.get("actions", [])}
    if action_id not in actions:
        return {"status": "error", "message": f"Nepoznata akcija: {action_id}"}

    action = actions[action_id]
    cli_cfg = module.get("cli", {})
    script_path = Path(module["_path"]) / cli_cfg.get("script", "cli.py")

    args = []
    for token in action.get("cli_args_template", []):
        if token.startswith("{") and token.endswith("}"):
            param_name = token[1:-1]
            val = params.get(param_name, action.get("parameters", {}).get(param_name, {}).get("default", ""))
            args.append(str(val))
        else:
            args.append(token)

    executable = sys.executable if cli_cfg.get("executable") == "python" else cli_cfg.get("executable", sys.executable)
    cmd = [executable, str(script_path)] + args

    proc = await asyncio.to_thread(_exec_sync, cmd, module["_path"])
    out_str = proc.stdout.decode("utf-8", errors="replace").strip()
    err_str = proc.stderr.decode("utf-8", errors="replace").strip()

    status = "ok" if proc.returncode == 0 else "error"

    conn = get_db()
    conn.execute(
        "INSERT INTO logs (module, action, status, output) VALUES (?, ?, ?, ?)",
        (module["id"], action_id, status, out_str if status == "ok" else err_str)
    )
    conn.commit()
    conn.close()

    if status == "error":
        return {"status": "error", "message": err_str or "Greška pri izvršavanju CLI alata"}

    try:
        return {"status": "ok", "data": json.loads(out_str)}
    except json.JSONDecodeError:
        return {"status": "ok", "data": out_str}