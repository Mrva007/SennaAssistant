import json
from core.llm_router import chat_completion
from core.runner import run_module_action

def build_agent_tools(modules: dict) -> tuple[list, dict]:
    """Pretvara manifest.json akcije (expose_to_agent: true) u Ollama/OpenAI alate."""
    tools = []
    tool_map = {}

    for mod_id, mod in modules.items():
        for action in mod.get("actions", []):
            if not action.get("expose_to_agent", False):
                continue

            func_name = f"{mod_id}__{action['action_id']}"
            properties = {}
            required = []

            for p_name, p_cfg in action.get("parameters", {}).items():
                prop = {
                    "type": p_cfg.get("type", "string"),
                    "description": p_cfg.get("description", "")
                }
                if "enum" in p_cfg:
                    prop["enum"] = p_cfg["enum"]
                properties[p_name] = prop
                if p_cfg.get("required", False):
                    required.append(p_name)

            tools.append({
                "type": "function",
                "function": {
                    "name": func_name,
                    "description": action.get("description", ""),
                    "parameters": {
                        "type": "object",
                        "properties": properties,
                        "required": required
                    }
                }
            })
            tool_map[func_name] = (mod, action["action_id"])

    return tools, tool_map

async def run_agent(user_message: str, model: str, modules: dict, history: list | None = None, user_info: dict | None = None) -> dict:
    tools, tool_map = build_agent_tools(modules)

    messages = [
        {
            "role": "system",
            "content": (
                "Ti si SennaAssistant, brzi lokalni AI asistent. "
                "Odgovaraj kratko, jasno i na jeziku korisnika. "
                "Kada ti zatrebaju podaci iz sistema ili modula, koristi dostupne alate (tools)."
            )
        }
    ]
    if history:
        messages.extend(history[-10:])  # Čuva zadnjih 10 poruka radi brzine
    messages.append({"role": "user", "content": user_message})

    used_tools = []

    # Petlja do max 4 koraka da se model nikad ne zaglavi
    for _ in range(4):
        response = await chat_completion(model=model, messages=messages, tools=tools if tools else None)
        msg = response.get("message", {})
        messages.append(msg)

        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            return {
                "status": "ok",
                "reply": msg.get("content", ""),
                "used_tools": used_tools
            }

        for tc in tool_calls:
            fn = tc.get("function", {})
            fn_name = fn.get("name")
            fn_args = fn.get("arguments", {})
            if isinstance(fn_args, str):
                fn_args = json.loads(fn_args)

            if fn_name in tool_map:
                mod, action_id = tool_map[fn_name]
                result = await run_module_action(mod, action_id, fn_args, user_info=user_info)
                used_tools.append(fn_name)
                tool_output = json.dumps(result, ensure_ascii=False)
            else:
                tool_output = json.dumps({"status": "error", "message": f"Nepoznat alat: {fn_name}"})

            messages.append({
                "role": "tool",
                "content": tool_output
            })

    return {"status": "ok", "reply": "Završio sam izvršavanje alata.", "used_tools": used_tools}