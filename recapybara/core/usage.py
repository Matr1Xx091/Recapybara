"""Token spending of the session (answers, formula formatting, materials) and the subscription limits."""
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from recapybara.audio.groq_stt import parse_duration

# Groq speech-to-text limits (console.groq.com/docs/rate-limits): audio seconds per hour / day, requests per day.
GROQ_ASH = 7200
GROQ_ASD = 28800
GROQ_RPD = 2000


class GroqUsage:
    """Groq spending: billed audio seconds over the last hour/day (kept in a file across restarts),
    the request counter Groq reports in its headers, and the current pause after a limit hit."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.events: list[list[float]] = []   # [time, billed seconds, real audio seconds]
        self.session_requests = 0
        self.session_audio = 0.0
        self.remaining_requests: int | None = None
        self.limit_requests: int | None = None
        self.requests_reset_at = 0.0
        self.limited_until = 0.0
        self.key_problem = ""
        self.updated_at = 0.0
        self._load()

    def _load(self) -> None:
        if not self.path:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.events = [e for e in data.get("events", []) if isinstance(e, list) and len(e) == 3]
            self.limited_until = float(data.get("limited_until", 0.0))
            for k in ("remaining_requests", "limit_requests"):
                if isinstance(data.get(k), int):
                    setattr(self, k, data[k])
            self.requests_reset_at = float(data.get("requests_reset_at", 0.0))
        except (OSError, ValueError, TypeError):
            pass
        self._prune()

    def save(self) -> None:
        if not self.path:
            return
        self._prune()
        data = {"events": self.events, "limited_until": self.limited_until,
                "remaining_requests": self.remaining_requests, "limit_requests": self.limit_requests,
                "requests_reset_at": self.requests_reset_at}
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def _prune(self) -> None:
        cutoff = time.time() - 86400
        self.events = [e for e in self.events if e[0] >= cutoff]

    def record(self, ev: dict) -> None:
        now = time.time()
        self.updated_at = now
        kind = ev.get("kind")
        if kind == "ok":
            self.events.append([now, float(ev["billed"]), float(ev["audio"])])
            self.session_requests += 1
            self.session_audio += float(ev["audio"])
            self.key_problem = ""
            if self.limited_until and self.limited_until <= now:
                self.limited_until = 0.0
            h = ev.get("headers") or {}
            try:
                if "x-ratelimit-remaining-requests" in h:
                    self.remaining_requests = int(h["x-ratelimit-remaining-requests"])
                if "x-ratelimit-limit-requests" in h:
                    self.limit_requests = int(h["x-ratelimit-limit-requests"])
            except ValueError:
                pass
            reset = parse_duration(h.get("x-ratelimit-reset-requests", ""))
            if reset:
                self.requests_reset_at = now + reset
        elif kind == "limit":
            self.limited_until = float(ev["until"])
        elif kind == "auth":
            self.key_problem = ev.get("message", "")
        self.save()

    def billed(self, seconds: int) -> float:
        cutoff = time.time() - seconds
        return sum(e[1] for e in self.events if e[0] >= cutoff)

    def hour(self) -> float:
        return min(1.0, self.billed(3600) / GROQ_ASH)

    def day(self) -> float:
        return min(1.0, self.billed(86400) / GROQ_ASD)

    def requests(self) -> float | None:
        if self.remaining_requests is None or not self.limit_requests:
            return None
        if self.requests_reset_at and self.requests_reset_at < time.time():
            return 0.0
        return min(1.0, max(0.0, 1 - self.remaining_requests / self.limit_requests))

    def limited(self) -> bool:
        return self.limited_until > time.time()

    def worst(self) -> float:
        """The most used limit 0..1 (1 while Groq is paused)."""
        if self.limited():
            return 1.0
        return max(self.hour(), self.day(), self.requests() or 0.0)

    def used_anything(self) -> bool:
        return bool(self.events) or self.limited() or bool(self.key_problem)

    def window_reset(self, seconds: int, budget: float) -> float:
        """When enough of the window frees up to drop below the budget again (0 if not over it)."""
        cutoff = time.time() - seconds
        events = [e for e in self.events if e[0] >= cutoff]
        total = sum(e[1] for e in events)
        for t, b, _a in events:
            if total < budget:
                break
            total -= b
            if total < budget:
                return t + seconds
        return 0.0


def pacific_day_start(now: float | None = None) -> float:
    """Unix time of the last midnight in US Pacific time (Gemini daily quotas reset then). DST by the US rule."""
    from datetime import datetime, timedelta, timezone
    now = time.time() if now is None else now
    utc = datetime.fromtimestamp(now, timezone.utc)

    def nth_sunday(year, month, n):
        d = datetime(year, month, 1, tzinfo=timezone.utc)
        d += timedelta(days=(6 - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)

    y = utc.year
    dst_start = nth_sunday(y, 3, 2) + timedelta(hours=10)   # 2:00 PST = 10:00 UTC
    dst_end = nth_sunday(y, 11, 1) + timedelta(hours=9)     # 2:00 PDT = 9:00 UTC
    offset = timedelta(hours=-7 if dst_start <= utc < dst_end else -8)
    local = utc + offset
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight - offset).timestamp()


# Free-tier limits of the text models as Google AI Studio shows them (aistudio.google.com/rate-limit, 06.12.2026):
# requests per minute, tokens per minute, requests per day. An empty row = 0/0/0, not available on the free tier.
# Keys are normalized ids (see free_key). Google changes these: a 429 with other numbers means the table is stale.
GEMINI_FREE_LIMITS = {
    "gemini-4-hydrogen": {"minute": 5, "tokens": 250_000, "day": 20},
    "gemini-3.8-flash": {"minute": 5, "tokens": 250_000, "day": 20},
    "gemini-3.6-flash": {"minute": 5, "tokens": 250_000, "day": 20},
    "gemini-3-flash": {"minute": 5, "tokens": 250_000, "day": 20},
    "gemini-3.5-flash-lite": {"minute": 15, "tokens": 250_000, "day": 500},
    "gemini-3.1-flash-lite": {"minute": 15, "tokens": 250_000, "day": 500},
    "gemini-2.5-flash-lite": {"minute": 10, "tokens": 250_000, "day": 20},
    "gemma-4-26b": {"minute": 30, "tokens": 16_000, "day": 14_400},
    "gemma-4-31b": {"minute": 30, "tokens": 16_000, "day": 14_400},
    "gemini-4-neon": {}, "gemini-4-carbon": {}, "gemini-4-argon": {}, "gemini-3.1-pro": {},
    "gemini-2-flash": {}, "gemini-2-flash-lite": {}, "gemini-nano-banana-2.1": {},
    "gemini-3.5-transcribe": {},  # Live API only
}
# what the -latest aliases point to before the program has seen an answer from them
GEMINI_ALIAS_GUESS = {"gemini-flash-latest": "gemini-3.8-flash", "gemini-flash-lite-latest": "gemini-3.5-flash-lite",
                      "gemini-pro-latest": "gemini-3.1-pro"}
GEMINI_LIMITS_DATE = "06.12.2026"


def free_key(model: str) -> str:
    """gemini-3-flash-preview -> gemini-3-flash, gemini-2.5-flash-lite -> itself: the row of the free table."""
    m = model.lower().removeprefix("models/")
    m = re.sub(r"-(preview|exp|experimental)(-[\w-]*)?$", "", m)
    m = re.sub(r"-(it|\d{3})$", "", m)
    return m


def free_status(model: str, alias: dict | None = None) -> str:
    """«ok» (has a free limit), «zero» (not on the free tier) or «unknown» (not in the table)."""
    m = (alias or {}).get(model) or GEMINI_ALIAS_GUESS.get(model) or model
    row = GEMINI_FREE_LIMITS.get(free_key(m))
    if row is None:
        return "unknown"
    return "ok" if row.get("minute") else "zero"


def split_free(models: list, alias: dict | None = None) -> tuple[list, list, list]:
    """[[id, name]] -> (with a free limit, without one, not in the table)."""
    ok, zero, unknown = [], [], []
    for m in models:
        {"ok": ok, "zero": zero, "unknown": unknown}[free_status(m[0], alias)].append(m)
    return ok, zero, unknown


class GeminiUsage:
    """Gemini free-tier spending per model: requests today (reset at midnight Pacific), requests and tokens in the
    last minute. Google does not report the limits in normal answers; a limit hit (429) tells the real number,
    which is remembered per model. Kept in a file across restarts."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self.events: list[list] = []          # [time, model, tokens]
        self.limits: dict[str, dict] = {}      # model -> {"day": n, "minute": n, "tokens": n}
        self.limited_until: dict[str, float] = {}
        self.key_problem = ""
        self.session_requests = 0
        self.detected_tier = ""                # free | paid: revealed by the quota name in a 429
        self.custom: dict[str, dict] = {}      # model -> {"day", "minute"} the user copied from AI Studio
        self.tier = "auto"                     # the plan chosen in the settings
        self.alias: dict[str, str] = {}        # gemini-flash-latest -> gemini-3.8-flash (the version that answered)
        self._load()

    def plan(self) -> str:
        """free | tier1 | tier2 | tier3 | paid: the chosen plan, or in «Авто» what the errors revealed."""
        if self.tier != "auto":
            return self.tier
        return self.detected_tier or "free"

    def resolve(self, model: str) -> str:
        """Quotas belong to the real model: an alias like gemini-flash-latest counts as the version behind it."""
        return self.alias.get(model) or GEMINI_ALIAS_GUESS.get(model) or model

    def stale_limits(self) -> list[str]:
        """Models whose limit learned from Google differs from the built-in free table: the data is out of date."""
        if self.plan() != "free":
            return []
        out = []
        for model, learned in self.limits.items():
            row = GEMINI_FREE_LIMITS.get(free_key(model))
            if row is None:
                continue
            if any(row.get(k, 0) != v for k, v in learned.items() if k in ("minute", "day", "tokens")):
                out.append(model)
        return out

    def lim(self, model: str) -> dict:
        """Limits of the model: built-in free-tier numbers, then the ones learned from Google, then the user's."""
        model = self.resolve(model)
        out = dict(GEMINI_FREE_LIMITS.get(free_key(model), {})) if self.plan() == "free" else {}
        out.update(self.limits.get(model, {}))
        out.update({k: v for k, v in self.custom.get(model, {}).items() if v})
        return out

    def peak(self, model: str, window: int = 3600) -> tuple[int, int]:
        """The busiest minute of the last hour: (requests, tokens), like AI Studio's «peak usage»."""
        model = self.resolve(model)
        cutoff = time.time() - window
        ev = sorted((e for e in self.events if e[1] == model and e[0] >= cutoff), key=lambda e: e[0])
        best_n = best_t = 0
        j = 0
        tokens = 0
        for i, e in enumerate(ev):
            tokens += e[2]
            while ev[j][0] < e[0] - 60:
                tokens -= ev[j][2]
                j += 1
            best_n = max(best_n, i - j + 1)
            best_t = max(best_t, tokens)
        return best_n, best_t

    def models_today(self) -> list[str]:
        start = pacific_day_start()
        seen: list[str] = []
        for t, m, _ in self.events:
            if t >= start and m not in seen:
                seen.append(m)
        return seen

    def _load(self) -> None:
        if not self.path:
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.events = [e for e in data.get("events", []) if isinstance(e, list) and len(e) == 3]
            self.limits = {k: v for k, v in (data.get("limits") or {}).items() if isinstance(v, dict)}
            self.limited_until = {k: float(v) for k, v in (data.get("limited_until") or {}).items()}
            self.detected_tier = str(data.get("detected_tier") or "")
            self.alias = {str(k): str(v) for k, v in (data.get("alias") or {}).items()}
        except (OSError, ValueError, TypeError):
            pass
        self._prune()

    def _prune(self) -> None:
        cutoff = min(pacific_day_start(), time.time() - 86400)
        self.events = [e for e in self.events if e[0] >= cutoff]

    def save(self) -> None:
        if not self.path:
            return
        self._prune()
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"events": self.events, "limits": self.limits,
                                       "limited_until": self.limited_until, "detected_tier": self.detected_tier,
                                       "alias": self.alias}),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def record(self, ev: dict) -> None:
        model = str(ev.get("model") or "")
        version = str(ev.get("version") or "")
        if version and version != model:
            self.alias[model] = version
        model = self.resolve(model)
        kind = ev.get("kind")
        if kind == "ok":
            self.events.append([time.time(), model, int(ev.get("tokens") or 0)])
            self.session_requests += 1
            self.key_problem = ""
        elif kind == "limit":
            self.limited_until[model] = float(ev.get("until") or 0)
            n, window = int(ev.get("limit") or 0), str(ev.get("metric") or "minute")
            if n and window in ("day", "minute", "tokens"):
                self.limits.setdefault(model, {})[window] = n
            if ev.get("tier"):
                self.detected_tier = str(ev["tier"])
        elif kind == "auth":
            self.key_problem = str(ev.get("message") or "")
        self.save()

    def today(self, model: str) -> int:
        model = self.resolve(model)
        start = pacific_day_start()
        return sum(1 for t, m, _ in self.events if m == model and t >= start)

    def today_all(self) -> int:
        start = pacific_day_start()
        return sum(1 for t, _m, _ in self.events if t >= start)

    def minute(self, model: str) -> tuple[int, int]:
        model = self.resolve(model)
        cutoff = time.time() - 60
        ev = [e for e in self.events if e[1] == model and e[0] >= cutoff]
        return len(ev), sum(e[2] for e in ev)

    def limited(self, model: str) -> bool:
        return self.limited_until.get(self.resolve(model), 0) > time.time()

    def limited_till(self, model: str) -> float:
        return self.limited_until.get(self.resolve(model), 0.0)

    def day_share(self, model: str) -> float | None:
        n = self.lim(model).get("day")
        return min(1.0, self.today(model) / n) if n else None

    def next_reset(self) -> float:
        return pacific_day_start() + 86400

    def used_anything(self) -> bool:
        return bool(self.events) or bool(self.key_problem)


@dataclass
class Bucket:
    turns: int = 0
    tokens: int = 0  # new input + cache writes + output: what really costs subscription limit
    cache_read: int = 0  # re-read cached context (materials, earlier dialog): much cheaper
    output: int = 0
    cost: float = 0.0  # API-price equivalent, USD (informational: the subscription is a flat fee)

    def add(self, u: dict) -> None:
        self.turns += 1
        self.tokens += u["input"] + u["cache_write"] + u["output"]
        self.cache_read += u["cache_read"]
        self.output += u["output"]
        self.cost += u.get("cost", 0.0)


@dataclass
class UsageStats:
    answers: Bucket = field(default_factory=Bucket)
    materials: Bucket = field(default_factory=Bucket)
    formulas: Bucket = field(default_factory=Bucket)
    limits: dict = field(default_factory=dict)  # five_hour / seven_day: {utilization 0..1, resetsAt, status}
    limits_at: float = 0.0

    def add(self, source: str, kind: str, u: dict) -> None:
        if source == "formulas":
            self.formulas.add(u)
        elif kind == "warmup":
            self.materials.add(u)
        else:
            self.answers.add(u)

    def set_limits(self, info: dict) -> None:
        windows = info.get("unifiedWindows") or {}
        if not windows and info.get("rateLimitType"):  # older CLI: only the window that limits right now
            windows = {info["rateLimitType"]: {"utilization": info.get("utilization"),
                                                "resetsAt": info.get("resetsAt"), "status": info.get("status")}}
        if windows:
            self.limits = windows
            self.limits_at = time.time()

    def total_tokens(self) -> int:
        return self.answers.tokens + self.materials.tokens + self.formulas.tokens

    def total_cost(self) -> float:
        return self.answers.cost + self.materials.cost + self.formulas.cost

    def five_hour(self) -> float | None:
        return utilization(self.limits.get("five_hour"))


def utilization(window: dict | None) -> float | None:
    """0..1; tolerates percent values just in case the CLI switches to 0..100."""
    if not window or window.get("utilization") is None:
        return None
    v = float(window["utilization"])
    return v / 100 if v > 1.0 else v


def format_tokens(n: int) -> str:
    if n < 1000:
        return str(n)
    if n < 100_000:
        return f"{n / 1000:.1f}".replace(".", ",").replace(",0", "") + " тыс."
    if n < 1_000_000:
        return f"{round(n / 1000)} тыс."
    return f"{n / 1_000_000:.2f}".replace(".", ",") + " млн"
