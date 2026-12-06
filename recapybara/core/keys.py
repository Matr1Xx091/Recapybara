"""Helpers for several API keys of one service (Gemini, Groq)."""
import hashlib


def key_id(key: str) -> str:
    """A short stable id of a key: usage files and events are per key, the key itself is never written there."""
    return hashlib.sha1(key.strip().encode()).hexdigest()[:10] if key and key.strip() else ""


def key_title(name: str, key: str, index: int = 0) -> str:
    """«Учёба · …a1b2» for lists."""
    name = name or f"Ключ {index + 1}"
    key = key.strip()
    return f"{name} · …{key[-4:]}" if len(key) > 8 else (f"{name} · без ключа" if not key else name)
