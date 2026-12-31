"""One call to Groq's chat API."""
import json
import urllib.error
import urllib.request

URL = "https://api.groq.com/openai/v1/chat/completions"


class OutOfQuota(Exception):
    """The free allowance is used up for `wait` seconds."""

    def __init__(self, wait):
        super().__init__(f"Groq allowance used up for {wait:.0f} seconds")
        self.wait = wait


class BadAnswer(Exception):
    """Groq refused the request or its answer was unusable."""


def nullable(kind):
    return {"type": [kind, "null"]}


def strict_object(properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def complete(api_key, model, system, user, max_tokens, schema=None):
    """Return the model's text, or the parsed JSON if a schema is given."""
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "reasoning_effort": "low",
        "max_completion_tokens": max_tokens,
    }
    if schema:
        body["response_format"] = {"type": "json_schema",
                                   "json_schema": {"name": "answer", "strict": True, "schema": schema}}
    request = urllib.request.Request(URL, json.dumps(body).encode(), {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": "inbox-scout",  # Python's default one can be blocked
    })
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:300]
        if error.code == 429:
            raise OutOfQuota(float(error.headers.get("retry-after", 3600))) from error
        if error.code in (400, 413, 422):
            raise BadAnswer(detail) from error
        raise RuntimeError(f"Groq error {error.code}: {detail}") from error
    try:
        text = answer["choices"][0]["message"]["content"]
        return json.loads(text) if schema else text
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise BadAnswer(f"unreadable answer: {error!r}") from error
