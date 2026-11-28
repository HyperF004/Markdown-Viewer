"""Provider-agnostic chat client for the Markdown Viewer translator.

Supports four wire formats:

* ``openai``    – OpenAI-compatible ``/chat/completions`` (OpenAI, DeepSeek,
                  Moonshot, Zhipu, SiliconFlow, Ollama's /v1, any proxy ...)
* ``anthropic`` – Claude Messages API
* ``gemini``    – Google Generative Language API
* ``ollama``    – local Ollama (OpenAI-compatible endpoint, no key required)

Everything returns plain text; callers never see provider-specific JSON.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass


class ApiError(RuntimeError):
    """HTTP-level failure with the status code kept for retry decisions."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Provider:
    key: str
    label: str
    kind: str
    default_base: str
    models: tuple
    note: str = ""
    supports_thinking: bool = False
    needs_key: bool = True


PROVIDERS = (
    Provider(
        key="deepseek",
        label="DeepSeek",
        kind="openai",
        default_base="https://api.deepseek.com",
        models=("deepseek-chat", "deepseek-reasoner"),
        note="支持 thinking 开关",
        supports_thinking=True,
    ),
    Provider(
        key="openai",
        label="OpenAI",
        kind="openai",
        default_base="https://api.openai.com/v1",
        models=("gpt-4o-mini", "gpt-4o", "gpt-4.1", "gpt-4.1-mini", "o4-mini"),
    ),
    Provider(
        key="anthropic",
        label="Anthropic Claude",
        kind="anthropic",
        default_base="https://api.anthropic.com",
        models=("claude-sonnet-4-5", "claude-opus-4-1", "claude-haiku-4-5"),
    ),
    Provider(
        key="gemini",
        label="Google Gemini",
        kind="gemini",
        default_base="https://generativelanguage.googleapis.com",
        models=("gemini-2.5-flash", "gemini-2.5-pro"),
    ),
    Provider(
        key="ollama",
        label="Ollama（本地）",
        kind="ollama",
        default_base="http://127.0.0.1:11434",
        models=("qwen3:8b", "llama3.1:8b", "gemma3:12b"),
        note="本地运行，无需 API Key",
        needs_key=False,
    ),
    Provider(
        key="custom",
        label="自定义（OpenAI 兼容）",
        kind="openai",
        default_base="https://your-endpoint/v1",
        models=("",),
        note="任何兼容 /chat/completions 的服务",
        supports_thinking=True,
    ),
)

PROVIDER_MAP = {provider.key: provider for provider in PROVIDERS}
DEFAULT_PROVIDER = "deepseek"


def provider_of(key):
    return PROVIDER_MAP.get(key) or PROVIDER_MAP[DEFAULT_PROVIDER]


def system_proxy():
    """Read the WinINet proxy (the one the Settings app writes)."""
    try:
        import winreg

        path = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
            if not enabled:
                return ""
            server, _ = winreg.QueryValueEx(key, "ProxyServer")
        if not server:
            return ""
        if "=" in server:  # e.g. http=127.0.0.1:7890;https=127.0.0.1:7890
            parts = dict(item.split("=", 1) for item in server.split(";") if "=" in item)
            server = parts.get("https") or parts.get("http") or ""
        if server and "://" not in server:
            server = "http://" + server
        return server
    except (OSError, ImportError, ValueError):
        return ""


def build_opener(proxy_mode="system", proxy_url=""):
    handlers = []
    target = ""
    if proxy_mode == "custom":
        target = (proxy_url or "").strip()
    elif proxy_mode == "system":
        target = system_proxy()
    if proxy_mode == "direct" or not target:
        handlers.append(urllib.request.ProxyHandler({}))
    else:
        handlers.append(urllib.request.ProxyHandler({"http": target, "https": target}))
    return urllib.request.build_opener(*handlers)


def _post(opener, url, payload, headers, timeout):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(detail)
            message = (
                data.get("error", {}).get("message")
                or data.get("message")
                or data.get("error")
                or detail
            )
        except ValueError:
            message = detail
        raise ApiError(exc.code, str(message)[:400]) from exc
    except urllib.error.URLError as exc:
        raise ApiError(0, f"网络错误：{exc.reason}") from exc
    except TimeoutError as exc:
        raise ApiError(0, "请求超时") from exc


def _split_system(messages):
    system = "\n".join(m["content"] for m in messages if m.get("role") == "system")
    chat = [m for m in messages if m.get("role") != "system"]
    return system, chat


def chat(provider_key, api_key, model, messages, temperature=0.3, thinking=True,
         base_url="", proxy_mode="system", proxy_url="", timeout=60):
    """Send one chat request and return the assistant text."""
    provider = provider_of(provider_key)
    base = (base_url or provider.default_base).rstrip("/")
    opener = build_opener(proxy_mode, proxy_url)

    if provider.kind == "anthropic":
        system, chat_messages = _split_system(messages)
        payload = {
            "model": model,
            "max_tokens": 8192,
            "temperature": temperature,
            "messages": chat_messages,
        }
        if system:
            payload["system"] = system
        data = _post(
            opener,
            f"{base}/v1/messages",
            payload,
            {"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            timeout,
        )
        blocks = data.get("content") or []
        return "".join(block.get("text", "") for block in blocks if block.get("type") == "text").strip()

    if provider.kind == "gemini":
        system, chat_messages = _split_system(messages)
        payload = {
            "contents": [
                {"role": "model" if m.get("role") == "assistant" else "user",
                 "parts": [{"text": m.get("content", "")}]}
                for m in chat_messages
            ],
            "generationConfig": {"temperature": temperature},
        }
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        url = f"{base}/v1beta/models/{model}:generateContent?key={urllib.parse.quote(api_key)}"
        data = _post(opener, url, payload, {}, timeout)
        candidates = data.get("candidates") or []
        if not candidates:
            raise ApiError(0, "模型没有返回内容")
        parts = candidates[0].get("content", {}).get("parts", [])
        return "".join(part.get("text", "") for part in parts).strip()

    # openai and ollama share the OpenAI wire format
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    if provider.supports_thinking:
        payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
    headers = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = _post(opener, f"{base}/chat/completions", payload, headers, timeout)
    choices = data.get("choices") or []
    if not choices:
        raise ApiError(0, "模型没有返回内容")
    message = choices[0].get("message") or {}
    return (message.get("content") or "").strip()


def ping(provider_key, api_key, model, base_url="", proxy_mode="system", proxy_url=""):
    """Cheap connectivity probe used by the settings dialog."""
    return chat(
        provider_key,
        api_key,
        model,
        [{"role": "user", "content": "ping"}],
        temperature=0,
        thinking=False,
        base_url=base_url,
        proxy_mode=proxy_mode,
        proxy_url=proxy_url,
        timeout=25,
    )
