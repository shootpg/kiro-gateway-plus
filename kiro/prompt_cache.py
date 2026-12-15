# -*- coding: utf-8 -*-
"""
Kiro Prompt Caching helpers:
1. Stable conversationId derivation across multi-turn sessions.
2. Bedrock 5-minute TTL byte-stable prefix cache tracker for accurate Anthropic
   cache_read_input_tokens / cache_creation_input_tokens reporting when Kiro's
   runtime endpoint omits tokenUsageEvent and only emits meteringEvent/contextUsageEvent.
"""

import hashlib
import json
import re
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from loguru import logger

_CONV_NAMESPACE = uuid.UUID("7f3b8c92-4d1e-5a6b-9c2f-8e1a3b5d7f90")
_SESSION_ID_RE = re.compile(r"session[_:=]([0-9a-fA-F-]{8,64})")

# AWS Bedrock Claude ephemeral prompt cache TTL is 5 minutes (sliding on hit)
PROMPT_CACHE_TTL_SECONDS: float = 300.0
MIN_CACHEABLE_TOKENS: int = 1024
MAX_CACHE_ENTRIES: int = 2048


def _extract_text_preview(content: Any, max_chars: int = 1024) -> str:
    """Extract deterministic text prefix from message/system content."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content[:max_chars]
    if isinstance(content, list):
        parts: List[str] = []
        total = 0
        for item in content:
            txt = ""
            if isinstance(item, dict):
                if item.get("type") == "text":
                    txt = str(item.get("text", ""))
                elif "text" in item:
                    txt = str(item.get("text", ""))
            elif hasattr(item, "text"):
                txt = str(getattr(item, "text", ""))
            elif isinstance(item, str):
                txt = item
            if txt:
                parts.append(txt)
                total += len(txt)
                if total >= max_chars:
                    break
        return "\n".join(parts)[:max_chars]
    return str(content)[:max_chars]


def derive_stable_conversation_id(
    messages: Optional[List[Any]] = None,
    system: Any = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Derive a deterministic, valid UUID conversationId that stays identical across
    all turns of the same conversation (unlike hashing messages[-1] or uuid4()).

    Priority:
    1. Explicit session/conversation identifier inside metadata (e.g. Claude Code's
       metadata.user_id = "user_..._account_..._session_<uuid>").
    2. Deterministic UUIDv5 from (system prompt prefix + first user message prefix).
    3. Random UUIDv4 fallback if no stable signal is available.
    """
    if isinstance(metadata, dict):
        for key in ("conversation_id", "session_id"):
            val = metadata.get(key)
            if isinstance(val, str) and val.strip():
                return str(uuid.uuid5(_CONV_NAMESPACE, f"meta:{key}:{val.strip()}"))

        user_id = metadata.get("user_id")
        if isinstance(user_id, str) and user_id.strip():
            uid = user_id.strip()
            # Claude Code sometimes embeds JSON or "_session_<uuid>" in metadata.user_id
            if uid.startswith("{"):
                try:
                    parsed = json.loads(uid)
                    if isinstance(parsed, dict):
                        sid = parsed.get("session_id") or parsed.get("conversation_id")
                        if isinstance(sid, str) and sid.strip():
                            return str(uuid.uuid5(_CONV_NAMESPACE, f"uid_json:{sid.strip()}"))
                except Exception:
                    pass
            m = _SESSION_ID_RE.search(uid)
            if m:
                return str(uuid.uuid5(_CONV_NAMESPACE, f"uid_session:{m.group(1)}"))

    sys_preview = _extract_text_preview(system, 1024)
    first_user_preview = ""
    if messages:
        for msg in messages:
            role = msg.get("role") if isinstance(msg, dict) else getattr(msg, "role", None)
            content = msg.get("content") if isinstance(msg, dict) else getattr(msg, "content", None)
            if role == "user":
                first_user_preview = _extract_text_preview(content, 1024)
                if first_user_preview:
                    break

    if sys_preview or first_user_preview:
        seed = f"sys:{sys_preview}\nfirst_user:{first_user_preview}"
        return str(uuid.uuid5(_CONV_NAMESPACE, seed))

    return str(uuid.uuid4())


def _canonical_json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _canonicalize_message_entry(entry: Dict[str, Any]) -> Tuple[bytes, bool]:
    """
    Serialize one Kiro history/currentMessage entry identically whether it appears
    in currentMessage (Turn N) or history (Turn N+1), ignoring transient fields
    like cachePoint and tools (which are hashed separately as the tools prefix).

    Returns:
        (canonical_bytes, has_cache_point)
    """
    if "userInputMessage" in entry:
        uim = entry["userInputMessage"]
        has_cp = bool(uim.get("cachePoint"))
        ctx = uim.get("userInputMessageContext") or {}
        tool_results = ctx.get("toolResults")
        images = uim.get("images")
        img_digests = None
        if images:
            img_digests = [
                hashlib.sha256(_canonical_json(im)).hexdigest()[:16]
                for im in images
            ]
        docs = uim.get("documents")
        doc_digests = None
        if docs:
            doc_digests = [
                hashlib.sha256(_canonical_json(d)).hexdigest()[:16]
                for d in docs
            ]
        norm = {
            "r": "u",
            "c": uim.get("content", ""),
            "tr": tool_results if tool_results else None,
            "im": img_digests,
            "doc": doc_digests,
        }
        return _canonical_json(norm), has_cp

    if "assistantResponseMessage" in entry:
        arm = entry["assistantResponseMessage"]
        norm = {
            "r": "a",
            "c": arm.get("content", ""),
            "tu": arm.get("toolUses") or None,
        }
        return _canonical_json(norm), False

    return _canonical_json(entry), False


def _extract_prefix_checkpoints(kiro_payload: Dict[str, Any]) -> Tuple[List[Tuple[str, int]], int]:
    """
    Build byte-stable cumulative SHA-256 checkpoints directly from the Kiro payload.

    Because AWS Bedrock flattens [tools, *history, currentMessage] into a single
    prompt prefix, Turn 1's currentMessage becomes Turn 2's history[0] with the
    EXACT same canonical bytes and SHA-256 hash.

    Returns:
        (checkpoints, total_bytes) where each checkpoint is (sha256_hex, cumulative_bytes).
    """
    conv_state = kiro_payload.get("conversationState") or {}
    history = conv_state.get("history") or []
    current_msg = conv_state.get("currentMessage") or {}

    # Extract tools from currentMessage.userInputMessage.userInputMessageContext.tools
    cur_uim = current_msg.get("userInputMessage") or {}
    cur_ctx = cur_uim.get("userInputMessageContext") or {}
    raw_tools = cur_ctx.get("tools") or []

    # Strip cachePoint markers from tools for content hashing, note if tools have cachePoint
    tool_specs = [t for t in raw_tools if isinstance(t, dict) and "toolSpecification" in t]
    tools_has_cp = any(isinstance(t, dict) and "cachePoint" in t for t in raw_tools)

    hasher = hashlib.sha256()
    cum_bytes = 0
    checkpoints: List[Tuple[str, int]] = []

    if tool_specs:
        t_bytes = _canonical_json(tool_specs)
        hasher.update(b"T:")
        hasher.update(t_bytes)
        cum_bytes += len(t_bytes)
        if tools_has_cp or len(t_bytes) >= 3600:
            checkpoints.append((hasher.hexdigest(), cum_bytes))

    # Flatten history + currentMessage
    all_entries: List[Tuple[Dict[str, Any], bool]] = [(h, True) for h in history]
    if current_msg:
        all_entries.append((current_msg, False))

    last_history_idx = len(history) - 1

    for idx, (entry, is_history) in enumerate(all_entries):
        m_bytes, has_cp = _canonicalize_message_entry(entry)
        hasher.update(b"|M:")
        hasher.update(m_bytes)
        cum_bytes += len(m_bytes)

        # Eligible checkpoint:
        # - Any entry explicitly marked with cachePoint (in history or currentMessage)
        # - The end of history (history[-1]) since AWS Kiro auto-caches history prefixes
        if has_cp or (is_history and idx == last_history_idx):
            checkpoints.append((hasher.hexdigest(), cum_bytes))

    return checkpoints, cum_bytes


class PrefixCacheTracker:
    """
    Tracks byte-stable Kiro prompt prefix hashes with AWS Bedrock's 5-minute TTL.

    - Strictly respects real upstream tokenUsageEvent if AWS provides it.
    - Otherwise mirrors Bedrock's exact 5-minute prefix cache state so Anthropic
      clients (Claude Code, CC Switch) receive accurate cache_read_input_tokens
      and cache_creation_input_tokens instead of hardcoded zeros.
    """

    def __init__(self, ttl_seconds: float = PROMPT_CACHE_TTL_SECONDS):
        self.ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        # key: (account_id, model_id, prefix_sha256) -> expire_monotonic_ts
        self._entries: Dict[Tuple[str, str, str], float] = {}

    def _evict_expired(self, now: float) -> None:
        if len(self._entries) > MAX_CACHE_ENTRIES:
            expired = [k for k, exp in self._entries.items() if exp <= now]
            for k in expired:
                del self._entries[k]
            if len(self._entries) > MAX_CACHE_ENTRIES:
                # Drop oldest entries
                oldest = sorted(self._entries.items(), key=lambda kv: kv[1])[: len(self._entries) - MAX_CACHE_ENTRIES // 2]
                for k, _ in oldest:
                    del self._entries[k]

    def _compute_split(
        self,
        account_id: str,
        model_id: str,
        kiro_payload: Optional[Dict[str, Any]],
        total_input_tokens: int,
        commit: bool,
    ) -> Dict[str, int]:
        if total_input_tokens <= 0:
            return {
                "input_tokens": 0,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            }

        if not kiro_payload or total_input_tokens < MIN_CACHEABLE_TOKENS:
            return {
                "input_tokens": total_input_tokens,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            }

        checkpoints, total_bytes = _extract_prefix_checkpoints(kiro_payload)
        if not checkpoints or total_bytes <= 0:
            return {
                "input_tokens": total_input_tokens,
                "cache_creation_input_tokens": 0,
                "cache_read_input_tokens": 0,
            }

        now = time.monotonic()
        hit_bytes = 0
        matched_keys: List[Tuple[str, str, str]] = []
        new_keys: List[Tuple[str, str, str]] = []
        write_end_bytes = 0

        with self._lock:
            self._evict_expired(now)
            for digest, c_bytes in checkpoints:
                key = (account_id, model_id, digest)
                exp = self._entries.get(key)
                if exp is not None and exp > now:
                    if c_bytes > hit_bytes:
                        hit_bytes = c_bytes
                    matched_keys.append(key)
                else:
                    if c_bytes > write_end_bytes:
                        write_end_bytes = c_bytes
                    new_keys.append(key)

            if commit:
                new_exp = now + self.ttl_seconds
                for key in matched_keys:
                    self._entries[key] = new_exp
                for key in new_keys:
                    self._entries[key] = new_exp

        # Convert matched/created byte ratios into token counts summing to total_input_tokens
        cache_read = 0
        if hit_bytes > 0:
            cache_read = int(round(total_input_tokens * (hit_bytes / total_bytes)))
            if cache_read < MIN_CACHEABLE_TOKENS and hit_bytes < total_bytes:
                cache_read = 0
            cache_read = min(cache_read, total_input_tokens)

        cache_create = 0
        if write_end_bytes > hit_bytes:
            new_bytes = write_end_bytes - hit_bytes
            cache_create = int(round(total_input_tokens * (new_bytes / total_bytes)))
            if cache_read + cache_create < MIN_CACHEABLE_TOKENS:
                cache_create = 0
            cache_create = min(cache_create, max(0, total_input_tokens - cache_read))

        uncached = total_input_tokens - cache_read - cache_create

        # Keep at least 1 uncached input token when there are trailing uncached bytes
        if uncached == 0 and total_input_tokens > 0 and max(hit_bytes, write_end_bytes) < total_bytes:
            if cache_create > 0:
                cache_create -= 1
                uncached = 1
            elif cache_read > 0:
                cache_read -= 1
                uncached = 1

        return {
            "input_tokens": max(0, uncached),
            "cache_creation_input_tokens": max(0, cache_create),
            "cache_read_input_tokens": max(0, cache_read),
        }

    def preview(
        self,
        account_id: str,
        model_id: str,
        kiro_payload: Optional[Dict[str, Any]],
        total_input_tokens: int,
    ) -> Dict[str, int]:
        """Read-only estimate for SSE message_start before stream completion."""
        return self._compute_split(account_id, model_id, kiro_payload, total_input_tokens, commit=False)

    def commit(
        self,
        account_id: str,
        model_id: str,
        kiro_payload: Optional[Dict[str, Any]],
        total_input_tokens: int,
        upstream_usage: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, int]:
        """
        Finalize cache split on successful completion and update 5-min TTL entries.
        Real upstream tokenUsageEvent fields ALWAYS take priority when present.
        """
        if isinstance(upstream_usage, dict):
            u_read = upstream_usage.get("cache_read_input_tokens")
            u_create = upstream_usage.get("cache_creation_input_tokens")
            u_in = upstream_usage.get("uncached_input_tokens")
            if isinstance(u_read, int) or isinstance(u_create, int):
                cr = int(u_read or 0)
                cc = int(u_create or 0)
                if isinstance(u_in, int) and u_in >= 0:
                    inp = u_in
                else:
                    inp = max(0, total_input_tokens - cr - cc)
                # Still refresh local cache entries for consistency
                self._compute_split(account_id, model_id, kiro_payload, total_input_tokens, commit=True)
                return {
                    "input_tokens": inp,
                    "cache_creation_input_tokens": cc,
                    "cache_read_input_tokens": cr,
                }

        return self._compute_split(account_id, model_id, kiro_payload, total_input_tokens, commit=True)


prefix_cache_tracker = PrefixCacheTracker()
