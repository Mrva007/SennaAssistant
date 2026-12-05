import asyncio
import contextvars
import json
import os
import subprocess
import sys
from pathlib import Path
from core.database import get_db

_USER_INFO = contextvars.ContextVar("senna_runner_user_info", default=None)

def _exec_sync(cmd: list, cwd: str):
    env = os.environ.copy()
    env.pop("SENNA_USER_INFO", None)
    user_info = _USER_INFO.get()
    if user_info:
        env["SENNA_USER_INFO"] = json.dumps(user_info, ensure_ascii=False)
    return subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=env
    )

async def run_module_action(module: dict, action_id: str, params: dict, user_info: dict | None = None) -> dict:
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

    context_token = _USER_INFO.set(user_info)
    try:
        proc = await asyncio.to_thread(_exec_sync, cmd, module["_path"])
    finally:
        _USER_INFO.reset(context_token)
    out_str = proc.stdout.decode("utf-8", errors="replace").strip()
    err_str = proc.stderr.decode("utf-8", errors="replace").strip()

    status = "ok" if proc.returncode == 0 else "error"

    conn = get_db()
    conn.execute(
        """INSERT INTO logs (module, action, status, output, username, device)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (
            module["id"], action_id, status,
            out_str if status == "ok" else err_str,
            (user_info or {}).get("username", "system"),
            (user_info or {}).get("device", "local"),
        )
    )
    conn.commit()
    conn.close()

    if status == "error":
        return {"status": "error", "message": err_str or "Greška pri izvršavanju CLI alata"}

    try:
        return {"status": "ok", "data": json.loads(out_str)}
    except json.JSONDecodeError:
        return {"status": "ok", "data": out_str}