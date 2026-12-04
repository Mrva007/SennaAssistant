import httpx

OLLAMA_URL = "http://localhost:11434"

async def list_ollama_models() -> list[str]:
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get(f"{OLLAMA_URL}/api/tags")
            r.raise_for_status()
            return [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return []

async def chat_completion(model: str, messages: list, tools: list | None = None) -> dict:
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "keep_alive": "5m"
    }
    if tools:
        payload["tools"] = tools

    async with httpx.AsyncClient(timeout=180.0) as client:
        r = await client.post(f"{OLLAMA_URL}/api/chat", json=payload)
        if r.status_code != 200:
            raise RuntimeError(f"Ollama HTTP {r.status_code}: {r.text}")
        return r.json()