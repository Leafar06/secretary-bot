from urllib.parse import urlsplit
import math
import httpx
from storage import Settings

BASES = {
    "openrouter": "https://openrouter.ai/api/v1",
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "deepseek": "https://api.deepseek.com",
    "groq": "https://api.groq.com/openai/v1",
    "mistral": "https://api.mistral.ai/v1",
}


class Problem(Exception):
    pass


async def call(client, url, *, key=None, auth=None, data=None, timeout=20):
    headers = auth or ({"Authorization": f"Bearer {key}"} if key else {})
    try:
        response = await client.request("POST" if data is not None else "GET", url,
                                        headers=headers, json=data, timeout=timeout)
        if not response.is_success:
            raise Problem({
                401: "Проверьте ключ или токен.", 402: "Недостаточно средств на балансе.",
                403: "Доступ запрещён.", 404: "Проверьте токен или доступность модели.",
                409: "Этот бот уже запущен в другом месте или использует webhook.",
                429: "Слишком много запросов. Повторите позже."
            }.get(response.status_code, f"Ошибка сервиса ({response.status_code})."))
        result = response.json()
        if not isinstance(result, dict) or result.get("error") or result.get("ok") is False:
            raise Problem("Сервис отклонил запрос. Проверьте настройки.")
        return result
    except (httpx.HTTPError, ValueError, UnicodeError):
        raise Problem("Нет ответа от сервиса. Проверьте интернет и настройки.") from None



def connection(cfg: Settings):
    if cfg.provider == "custom":
        base = cfg.base_url.rstrip("/")
        try:
            url = urlsplit(base)
            if (url.scheme != "https" or not url.hostname or url.username is not None or url.password
                    or url.query or url.fragment or "\\" in base or any(c.isspace() for c in base)
                    or url.port == 0):
                raise ValueError()
        except ValueError:
            raise Problem("Введите базовый HTTPS-адрес API без ключа, параметров и логина.") from None
        return base, cfg.protocol
    return BASES[cfg.provider], "messages" if cfg.provider == "anthropic" else "chat"


def credentials(protocol, key):
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise Problem("Проверьте API-ключ.")
    if protocol == "messages":
        return {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {key}"}


def configure(current, cfg, patch):
    base, protocol = connection(cfg)
    if "key" not in patch and current.key and (cfg.provider != current.provider or
                                              connection(current) != (base, protocol)):
        raise Problem("При смене сервиса, адреса или формата введите новый ключ.")
    if cfg.key:
        credentials(protocol, cfg.key)
    return cfg


async def models(client, cfg):
    base, protocol = connection(cfg)
    auth = credentials(protocol, cfg.key) if cfg.provider != "openrouter" else {}
    result = await call(client, base + "/models", auth=auth)
    items = result.get("data")
    if not isinstance(items, list):
        raise Problem("Каталог недоступен. Укажите модель вручную.")
    return sorted(i["id"] for i in items if isinstance(i, dict) and isinstance(i.get("id"), str))


async def complete(client, cfg, messages, *, instruction):
    base, protocol = connection(cfg)
    auth = credentials(protocol, cfg.key)
    data = {"model": cfg.model}
    if protocol == "messages":
        path = "/messages"
        data.update(system=instruction, messages=messages, max_tokens=cfg.max_tokens)
    elif protocol == "responses":
        path = "/responses"
        data.update(instructions=instruction, input=messages, max_output_tokens=cfg.max_tokens, store=False)
    else:
        path = "/chat/completions"
        data["messages"] = [{"role": "system", "content": instruction}] + messages
        if cfg.provider == "openai":
            data["max_completion_tokens"] = cfg.max_tokens
        else:
            data.update(temperature=cfg.temperature, max_tokens=cfg.max_tokens)
    result = await call(client, base + path, auth=auth, data=data, timeout=45)
    try:
        if protocol == "messages":
            answer = "\n".join(b["text"] for b in result["content"] if b.get("type") == "text")
        elif protocol == "responses":
            answer = "\n".join(b["text"] for item in result["output"] if item.get("type") == "message"
                               for b in item["content"] if b.get("type") == "output_text")
        else:
            answer = result["choices"][0]["message"]["content"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError()
        usage = result.get("usage") or {}
        tokens = int(usage.get("total_tokens") or
                     int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0))
        cost = float(usage["cost"]) if usage.get("cost") is not None else None
        if cost is not None and (not math.isfinite(cost) or cost < 0):
            cost = None
        return answer.strip(), max(0, min(tokens, 2**63-1)), cost
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        raise Problem("Провайдер не вернул текст. Проверьте модель и формат API.") from None
