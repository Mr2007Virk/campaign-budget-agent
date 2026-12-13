"""Gemini over plain HTTPS (no SDK). Cached on disk, throttled, and every call's tokens are counted."""
import base64, hashlib, json, mimetypes, os, time, urllib.error, urllib.request
from pathlib import Path

URL = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"

class Gemini:
    def __init__(self, cache_dir, model=None, pause=None):
        self.key = os.environ.get("GEMINI_API_KEY", "")
        self.model = model or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        self.pause = float(pause or os.environ.get("GEMINI_PAUSE_S", 6))
        self.cache = Path(cache_dir); self.cache.mkdir(parents=True, exist_ok=True)
        self.failures = 0

    def json(self, task, prompt, media=None):
        """Returns parsed JSON or None. Never raises: the caller has a rule-based fallback."""
        h = hashlib.sha256((self.model + prompt + str(media)).encode()).hexdigest()[:24]
        f = self.cache / f"{task}-{h}.json"
        if f.exists():
            return json.loads(f.read_text())["data"]
        if not self.key or self.failures >= 5:
            return None
        parts = [{"text": prompt}]
        if media:
            parts.append({"inline_data": {"mime_type": mimetypes.guess_type(str(media))[0],
                                          "data": base64.b64encode(Path(media).read_bytes()).decode()}})
        body = json.dumps({"contents": [{"parts": parts}],
                           "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}).encode()
        for attempt in range(4):
            time.sleep(self.pause)
            try:
                req = urllib.request.Request(URL.format(self.model), body,
                                             {"Content-Type": "application/json", "x-goog-api-key": self.key})
                res = json.load(urllib.request.urlopen(req, timeout=120))
                data = json.loads(res["candidates"][0]["content"]["parts"][-1]["text"])
                u = res.get("usageMetadata", {})
                f.write_text(json.dumps({"data": data, "task": task, "model": self.model,
                    "input_tokens": u.get("promptTokenCount", 0),
                    "output_tokens": u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)}))
                self.failures = 0
                return data
            except urllib.error.HTTPError as e:
                print(f"  model HTTP {e.code} on {task}")
                if e.code not in (429, 500, 503):
                    break
                time.sleep(20 * (attempt + 1))
            except Exception as e:
                print(f"  model error on {task}: {type(e).__name__}")
        self.failures += 1
        return None

    def usage(self):
        total = {}
        for f in self.cache.glob("*.json"):
            r = json.loads(f.read_text())
            m = total.setdefault(r["model"], {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            m["calls"] += 1; m["input_tokens"] += r["input_tokens"]; m["output_tokens"] += r["output_tokens"]
        return total
