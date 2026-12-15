# -*- coding: utf-8 -*-

# Kiro Gateway
# https://github.com/jwadow/kiro-gateway
# Copyright (C) 2025 Jwadow
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

"""
Parsers for AWS Event Stream format.

Contains classes and functions for:
- Parsing binary AWS SSE stream
- Extracting JSON events
- Processing tool calls
- Content deduplication
"""

import json
import re
import struct
import zlib
from typing import Any, Dict, List, Optional

from loguru import logger

from kiro.utils import generate_tool_call_id


def find_matching_brace(text: str, start_pos: int) -> int:
    """
    Finds the position of the closing brace considering nesting and strings.
    
    Uses bracket counting for correct parsing of nested JSON.
    Accounts for quoted strings and escape sequences.
    
    Args:
        text: Text to search
        start_pos: Position of opening brace '{'
    
    Returns:
        Position of closing brace or -1 if not found
    
    Example:
        >>> find_matching_brace('{"a": {"b": 1}}', 0)
        14
        >>> find_matching_brace('{"a": "{}"}', 0)
        10
    """
    if start_pos >= len(text) or text[start_pos] != '{':
        return -1
    
    brace_count = 0
    in_string = False
    escape_next = False
    
    for i in range(start_pos, len(text)):
        char = text[i]
        
        if escape_next:
            escape_next = False
            continue
        
        if char == '\\' and in_string:
            escape_next = True
            continue
        
        if char == '"' and not escape_next:
            in_string = not in_string
            continue
        
        if not in_string:
            if char == '{':
                brace_count += 1
            elif char == '}':
                brace_count -= 1
                if brace_count == 0:
                    return i
    
    return -1


def parse_bracket_tool_calls(response_text: str) -> List[Dict[str, Any]]:
    """
    Parses tool calls in [Called func_name with args: {...}] format.
    
    Some models return tool calls in text format instead of
    structured JSON. This function extracts them.
    
    Args:
        response_text: Model response text
    
    Returns:
        List of tool calls in OpenAI format
    
    Example:
        >>> text = "[Called get_weather with args: {\"city\": \"London\"}]"
        >>> calls = parse_bracket_tool_calls(text)
        >>> calls[0]["function"]["name"]
        'get_weather'
    """
    if not response_text or "[Called" not in response_text:
        return []
    
    tool_calls = []
    pattern = r'\[Called\s+(\w+)\s+with\s+args:\s*'
    
    for match in re.finditer(pattern, response_text, re.IGNORECASE):
        func_name = match.group(1)
        args_start = match.end()
        
        # Find JSON start
        json_start = response_text.find('{', args_start)
        if json_start == -1:
            continue
        
        # Find JSON end considering nesting
        json_end = find_matching_brace(response_text, json_start)
        if json_end == -1:
            continue
        
        json_str = response_text[json_start:json_end + 1]
        
        try:
            args = json.loads(json_str)
            tool_call_id = generate_tool_call_id()
            # index will be added later when forming the final response
            tool_calls.append({
                "id": tool_call_id,
                "type": "function",
                "function": {
                    "name": func_name,
                    "arguments": json.dumps(args)
                }
            })
        except json.JSONDecodeError:
            logger.warning(f"Failed to parse tool call arguments: {json_str[:100]}")
    
    return tool_calls


def deduplicate_tool_calls(tool_calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Removes duplicate tool calls.
    
    Deduplication occurs by two criteria:
    1. By id - if there are multiple tool calls with the same id, keep the one with
       more arguments (not empty "{}")
    2. By name+arguments - remove complete duplicates
    
    Args:
        tool_calls: List of tool calls
    
    Returns:
        List of unique tool calls
    """
    # First deduplicate by id - keep tool call with non-empty arguments
    by_id: Dict[str, Dict[str, Any]] = {}
    for tc in tool_calls:
        tc_id = tc.get("id", "")
        if not tc_id:
            # Without id - add as is (will be deduplicated by name+args)
            continue
        
        existing = by_id.get(tc_id)
        if existing is None:
            by_id[tc_id] = tc
        else:
            # Duplicate by id exists - keep the one with more arguments
            existing_args = existing.get("function", {}).get("arguments", "{}")
            current_args = tc.get("function", {}).get("arguments", "{}")
            
            # Prefer non-empty arguments
            if current_args != "{}" and (existing_args == "{}" or len(current_args) > len(existing_args)):
                logger.debug(f"Replacing tool call {tc_id} with better arguments: {len(existing_args)} -> {len(current_args)}")
                by_id[tc_id] = tc
    
    # Collect tool calls: first those with id, then without id
    result_with_id = list(by_id.values())
    result_without_id = [tc for tc in tool_calls if not tc.get("id")]
    
    # Now deduplicate by name+arguments for all
    seen = set()
    unique = []
    
    for tc in result_with_id + result_without_id:
        # Protection against None in function
        func = tc.get("function") or {}
        func_name = func.get("name") or ""
        func_args = func.get("arguments") or "{}"
        key = f"{func_name}-{func_args}"
        if key not in seen:
            seen.add(key)
            unique.append(tc)
    
    if len(tool_calls) != len(unique):
        logger.debug(f"Deduplicated tool calls: {len(tool_calls)} -> {len(unique)}")
    
    return unique


class AwsEventStreamParser:
    """
    Parser for AWS Event Stream format.
    
    AWS returns events in binary format with :message-type...event delimiters.
    This class extracts JSON events from the stream and converts them to a convenient format.
    
    Supported event types:
    - content: Text content of response
    - tool_start: Start of tool call (name, toolUseId)
    - tool_input: Continuation of input for tool call
    - tool_stop: End of tool call
    - usage: Credit consumption information
    - context_usage: Context usage percentage
    
    Attributes:
        buffer: Buffer for accumulating data
        last_content: Last processed content (for deduplication)
        current_tool_call: Current incomplete tool call
        tool_calls: List of completed tool calls
    
    Example:
        >>> parser = AwsEventStreamParser()
        >>> events = parser.feed(chunk)
        >>> for event in events:
        ...     if event["type"] == "content":
        ...         print(event["data"])
    """
    
    # Patterns for finding JSON events
    EVENT_PATTERNS = [
        ('{"content":', 'content'),
        ('{"reasoningText":', 'reasoning'),
        ('{"text":', 'reasoning'),
        ('{"name":', 'tool_start'),
        ('{"input":', 'tool_input'),
        ('{"stop":', 'tool_stop'),
        ('{"followupPrompt":', 'followup'),
        ('{"unit":', 'metering'),
        ('{"uncachedInputTokens":', 'token_usage'),
        ('{"cacheReadInputTokens":', 'token_usage'),
        ('{"cacheWriteInputTokens":', 'token_usage'),
        ('{"usage":', 'usage'),
        ('{"contextUsagePercentage":', 'context_usage'),
        ('{"stopReason":', 'stop_reason'),
        ('{"reason":', 'invalid_state'),
    ]
    
    def __init__(self):
        """Initializes the parser."""
        self.buffer = ""
        self._raw_buffer = bytearray()
        self._binary_mode: Optional[bool] = None
        self.last_content: Optional[str] = None  # For deduplicating repeating content
        self.current_tool_call: Optional[Dict[str, Any]] = None
        self.tool_calls: List[Dict[str, Any]] = []
    
    @staticmethod
    def _decode_eventstream_headers(header_bytes: bytes) -> Dict[str, Any]:
        headers: Dict[str, Any] = {}
        pos = 0
        end = len(header_bytes)
        while pos < end:
            name_len = header_bytes[pos]
            pos += 1
            if pos + name_len >= end:
                break
            name = header_bytes[pos:pos + name_len].decode("utf-8", "replace")
            pos += name_len
            val_type = header_bytes[pos]
            pos += 1
            if val_type == 0:
                val = True
            elif val_type == 1:
                val = False
            elif val_type == 2:
                if pos + 1 > end:
                    break
                val = header_bytes[pos]
                pos += 1
            elif val_type == 3:
                if pos + 2 > end:
                    break
                val = struct.unpack(">h", header_bytes[pos:pos + 2])[0]
                pos += 2
            elif val_type == 4:
                if pos + 4 > end:
                    break
                val = struct.unpack(">i", header_bytes[pos:pos + 4])[0]
                pos += 4
            elif val_type in (5, 8):
                if pos + 8 > end:
                    break
                val = struct.unpack(">q", header_bytes[pos:pos + 8])[0]
                pos += 8
            elif val_type == 6:
                if pos + 2 > end:
                    break
                vlen = struct.unpack(">H", header_bytes[pos:pos + 2])[0]
                pos += 2
                if pos + vlen > end:
                    break
                val = header_bytes[pos:pos + vlen]
                pos += vlen
            elif val_type == 7:
                if pos + 2 > end:
                    break
                vlen = struct.unpack(">H", header_bytes[pos:pos + 2])[0]
                pos += 2
                if pos + vlen > end:
                    break
                val = header_bytes[pos:pos + vlen].decode("utf-8", "replace")
                pos += vlen
            elif val_type == 9:
                if pos + 16 > end:
                    break
                val = header_bytes[pos:pos + 16].hex()
                pos += 16
            else:
                break
            headers[name] = val
        return headers

    def _dispatch_binary_frame(self, headers: Dict[str, Any], payload_bytes: bytes) -> List[Dict[str, Any]]:
        msg_type = str(headers.get(":message-type", "event"))
        exc_type = headers.get(":exception-type")
        event_type = str(headers.get(":event-type", ""))

        if msg_type == "exception" or exc_type:
            detail = payload_bytes.decode("utf-8", "replace")[:300]
            logger.warning(f"Kiro EventStream exception frame ({exc_type or msg_type}): {detail}")
            return []

        if not payload_bytes:
            return []

        try:
            data = json.loads(payload_bytes.decode("utf-8"))
        except Exception:
            logger.debug(f"Non-JSON EventStream payload for {event_type}: {payload_bytes[:120]!r}")
            return []

        if not isinstance(data, dict):
            return []

        out: List[Dict[str, Any]] = []

        if event_type == "assistantResponseEvent":
            ev = self._process_content_event(data)
            if ev:
                out.append(ev)
        elif event_type == "reasoningContentEvent":
            text = data.get("reasoningText") if "reasoningText" in data else data.get("text")
            if isinstance(text, str) and text:
                out.append({"type": "reasoning", "data": text})
            sig = data.get("signature")
            if isinstance(sig, str) and sig:
                out.append({"type": "thinking_signature", "data": sig})
            redacted = data.get("redactedContent")
            if isinstance(redacted, str) and redacted:
                out.append({"type": "redacted_thinking", "data": redacted})
        elif event_type == "toolUseEvent":
            has_name = bool(data.get("name"))
            same_active = (
                self.current_tool_call is not None
                and data.get("toolUseId")
                and data.get("toolUseId") == self.current_tool_call.get("id")
                and (not has_name or data.get("name") == self.current_tool_call["function"].get("name"))
            )
            if same_active:
                if "input" in data:
                    self._process_tool_input_event(data)
                if data.get("stop"):
                    self._process_tool_stop_event(data)
            elif has_name:
                self._process_tool_start_event(data)
            elif "input" in data:
                self._process_tool_input_event(data)
                if data.get("stop"):
                    self._process_tool_stop_event(data)
            elif data.get("stop"):
                self._process_tool_stop_event(data)
        elif event_type == "meteringEvent":
            if data.get("unit") == "credit" or (
                "usage" in data and "uncachedInputTokens" not in data and "cacheReadInputTokens" not in data
            ):
                out.append({"type": "metering", "data": data})
            else:
                out.append({"type": "usage", "data": data})
        elif event_type == "tokenUsageEvent":
            out.append({"type": "usage", "data": data})
        elif event_type == "contextUsageEvent":
            if "contextUsagePercentage" in data:
                out.append({"type": "context_usage", "data": data.get("contextUsagePercentage", 0)})
        elif event_type == "metadataEvent":
            if "stopReason" in data:
                ev = self._process_event(data, "stop_reason")
                if ev:
                    out.append(ev)
        elif event_type == "invalidStateEvent":
            self._process_event(data, "invalid_state")
        elif event_type in ("initial-response", "followupPromptEvent", "supplementaryWebLinksEvent", "citationEvent", "codeReferenceEvent", "messageMetadataEvent"):
            pass
        else:
            # Unknown event type: inspect fields conservatively
            if "contextUsagePercentage" in data:
                out.append({"type": "context_usage", "data": data.get("contextUsagePercentage", 0)})
            elif "uncachedInputTokens" in data or "cacheReadInputTokens" in data or "cacheWriteInputTokens" in data:
                out.append({"type": "usage", "data": data})
            elif data.get("unit") == "credit" and "usage" in data:
                out.append({"type": "metering", "data": data})
            elif "stopReason" in data:
                ev = self._process_event(data, "stop_reason")
                if ev:
                    out.append(ev)
            elif "content" in data and not data.get("followupPrompt"):
                ev = self._process_content_event(data)
                if ev:
                    out.append(ev)
        return out

    def _feed_text_fallback(self, raw_bytes: bytes) -> List[Dict[str, Any]]:
        try:
            self.buffer += raw_bytes.decode("utf-8", errors="ignore")
        except Exception:
            return []
        events: List[Dict[str, Any]] = []
        while True:
            earliest_pos = -1
            earliest_type = None
            for pattern, event_type in self.EVENT_PATTERNS:
                pos = self.buffer.find(pattern)
                if pos != -1 and (earliest_pos == -1 or pos < earliest_pos):
                    earliest_pos = pos
                    earliest_type = event_type
            if earliest_pos == -1:
                break
            json_end = find_matching_brace(self.buffer, earliest_pos)
            if json_end == -1:
                break
            json_str = self.buffer[earliest_pos:json_end + 1]
            self.buffer = self.buffer[json_end + 1:]
            try:
                data = json.loads(json_str)
                event = self._process_event(data, earliest_type)
                if event:
                    events.append(event)
            except json.JSONDecodeError:
                logger.warning(f"Failed to parse JSON: {json_str[:100]}")
        return events

    def feed(self, chunk: bytes) -> List[Dict[str, Any]]:
        """
        Adds chunk to buffer and returns parsed events using strict AWS EventStream
        binary framing (CRC32-verified prelude + :event-type headers), with automatic
        fallback to JSON scanning only for non-binary synthetic inputs.
        """
        if not chunk:
            return []

        if self._binary_mode is False:
            return self._feed_text_fallback(chunk)

        self._raw_buffer.extend(chunk)
        events: List[Dict[str, Any]] = []

        while len(self._raw_buffer) >= 12:
            total_len, headers_len, prelude_crc = struct.unpack(">III", self._raw_buffer[:12])
            calc_prelude_crc = zlib.crc32(self._raw_buffer[:8]) & 0xFFFFFFFF

            if (
                calc_prelude_crc != prelude_crc
                or total_len < 16
                or total_len > 16 * 1024 * 1024
                or headers_len > total_len - 16
            ):
                if self._binary_mode is None:
                    # Not a binary EventStream; switch to text fallback cleanly
                    self._binary_mode = False
                    leftover = bytes(self._raw_buffer)
                    self._raw_buffer.clear()
                    return self._feed_text_fallback(leftover)
                # Resync within binary stream if corrupted byte ever appeared
                del self._raw_buffer[0]
                continue

            self._binary_mode = True
            if len(self._raw_buffer) < total_len:
                # Wait for remaining bytes of this frame
                break

            frame = bytes(self._raw_buffer[:total_len])
            del self._raw_buffer[:total_len]

            expected_msg_crc = struct.unpack(">I", frame[-4:])[0]
            calc_msg_crc = zlib.crc32(frame[:-4]) & 0xFFFFFFFF
            if calc_msg_crc != expected_msg_crc:
                logger.warning("Kiro EventStream frame CRC mismatch; skipping frame")
                continue

            header_bytes = frame[12:12 + headers_len]
            payload_bytes = frame[12 + headers_len:-4]
            headers = self._decode_eventstream_headers(header_bytes)
            events.extend(self._dispatch_binary_frame(headers, payload_bytes))

        return events
    
    def _process_event(self, data: dict, event_type: str) -> Optional[Dict[str, Any]]:
        """
        Processes a parsed event.
        
        Args:
            data: Parsed JSON
            event_type: Event type
        
        Returns:
            Processed event or None
        """
        if event_type == 'content':
            return self._process_content_event(data)
        elif event_type == 'reasoning':
            text = data.get('reasoningText') if 'reasoningText' in data else data.get('text')
            if isinstance(text, str) and text:
                return {"type": "reasoning", "data": text}
            return None
        elif event_type == 'tool_start':
            return self._process_tool_start_event(data)
        elif event_type == 'tool_input':
            return self._process_tool_input_event(data)
        elif event_type == 'tool_stop':
            return self._process_tool_stop_event(data)
        elif event_type == 'metering':
            return {"type": "metering", "data": data}
        elif event_type == 'token_usage':
            return {"type": "usage", "data": data}
        elif event_type == 'usage':
            if isinstance(data, dict) and data.get('unit') == 'credit':
                return {"type": "metering", "data": data}
            return {"type": "usage", "data": data if isinstance(data, dict) else data.get('usage', 0)}
        elif event_type == 'context_usage':
            return {"type": "context_usage", "data": data.get('contextUsagePercentage', 0)}
        elif event_type == 'stop_reason':
            raw = str(data.get('stopReason', '')).strip().upper()
            mapping = {
                'CONTENT_FILTERED': 'content_filter',
                'GUARDRAIL': 'content_filter',
                'MAX_TOKENS': 'max_tokens',
                'LENGTH': 'max_tokens',
                'TOOL_USE': 'tool_use',
                'TOOL_CALL': 'tool_use',
                'TOOL_USE_REQUEST': 'tool_use',
                'END_TURN': 'end_turn',
                'STOP': 'end_turn',
            }
            mapped = mapping.get(raw)
            if mapped:
                if mapped == 'content_filter':
                    logger.warning(f"Kiro upstream returned metadataEvent.stopReason={raw}; preserving content_filter")
                return {"type": "stop_reason", "data": mapped}
            return None
        elif event_type == 'invalid_state':
            reason = data.get('reason')
            msg = data.get('message', '')
            if reason:
                logger.warning(f"Kiro upstream invalidStateEvent: reason={reason}, message={msg}")
            return None
        
        return None
    
    def _process_content_event(self, data: dict) -> Optional[Dict[str, Any]]:
        """Processes content event."""
        content = data.get('content', '')
        
        # Skip followupPrompt
        if data.get('followupPrompt'):
            return None
        
        # Deduplicate repeating content
        if content == self.last_content:
            return None
        
        self.last_content = content
        
        return {"type": "content", "data": content}
    
    def _process_tool_start_event(self, data: dict) -> Optional[Dict[str, Any]]:
        """Processes tool call start."""
        # Finalize previous tool call if exists
        if self.current_tool_call:
            self._finalize_tool_call()
        
        # input can be string or object
        input_data = data.get('input', '')
        if isinstance(input_data, dict):
            if input_data:
                # Non-empty dict: serialize it
                input_str = json.dumps(input_data)
            else:
                # Empty dict {}: fragments will follow, use empty string
                input_str = ''
        else:
            input_str = str(input_data) if input_data else ''
        
        self.current_tool_call = {
            "id": data.get('toolUseId', generate_tool_call_id()),
            "type": "function",
            "function": {
                "name": data.get('name', ''),
                "arguments": input_str
            }
        }
        
        if data.get('stop'):
            self._finalize_tool_call()
        
        return None
    
    def _process_tool_input_event(self, data: dict) -> Optional[Dict[str, Any]]:
        """Processes input continuation for tool call."""
        if self.current_tool_call:
            # input can be string or object
            input_data = data.get('input', '')
            if isinstance(input_data, dict):
                if input_data:
                    input_str = json.dumps(input_data)
                else:
                    input_str = ''
            else:
                input_str = str(input_data) if input_data else ''
            self.current_tool_call['function']['arguments'] += input_str
        return None
    
    def _process_tool_stop_event(self, data: dict) -> Optional[Dict[str, Any]]:
        """Processes tool call end."""
        if self.current_tool_call and data.get('stop'):
            self._finalize_tool_call()
        return None
    
    def _finalize_tool_call(self) -> None:
        """Finalizes current tool call and adds to list."""
        if not self.current_tool_call:
            return
        
        # Try to parse and normalize arguments as JSON
        args = self.current_tool_call['function']['arguments']
        tool_name = self.current_tool_call['function'].get('name', 'unknown')
        
        logger.debug(f"Finalizing tool call '{tool_name}' with raw arguments: {repr(args)[:200]}")
        
        if isinstance(args, str):
            if args.strip():
                try:
                    parsed = json.loads(args)
                    # Ensure result is a JSON string
                    self.current_tool_call['function']['arguments'] = json.dumps(parsed)
                    logger.debug(f"Tool '{tool_name}' arguments parsed successfully: {list(parsed.keys()) if isinstance(parsed, dict) else type(parsed)}")
                except json.JSONDecodeError as e:
                    # Analyze the failure to provide better diagnostics
                    truncation_info = self._diagnose_json_truncation(args)
                    
                    if truncation_info["is_truncated"]:
                        # Mark for recovery system
                        self.current_tool_call['_truncation_detected'] = True
                        self.current_tool_call['_truncation_info'] = truncation_info
                        
                        # Check if recovery is enabled
                        from kiro.config import TRUNCATION_RECOVERY
                        tool_id = self.current_tool_call.get('id', 'unknown')
                        
                        # Clear error message: this is Kiro API's fault, not ours
                        logger.error(
                            f"Tool call truncated by Kiro API: "
                            f"tool='{tool_name}', id={tool_id}, size={truncation_info['size_bytes']} bytes, "
                            f"reason={truncation_info['reason']}. "
                            f"This is a Kiro API limitation. "
                            f"{'Model will be notified automatically about truncation.' if TRUNCATION_RECOVERY else 'Set TRUNCATION_RECOVERY=true in .env to auto-notify model about truncation.'}"
                        )
                    else:
                        # Regular JSON parse error
                        logger.warning(f"Failed to parse tool '{tool_name}' arguments: {e}. Raw: {args[:200]}")
                    
                    self.current_tool_call['function']['arguments'] = "{}"
            else:
                # Empty string - use empty object
                # This is normal behavior for duplicate tool calls from Kiro
                logger.debug(f"Tool '{tool_name}' has empty arguments string (will be deduplicated)")
                self.current_tool_call['function']['arguments'] = "{}"
        elif isinstance(args, dict):
            # If already an object - serialize to string
            self.current_tool_call['function']['arguments'] = json.dumps(args)
            logger.debug(f"Tool '{tool_name}' arguments already dict with keys: {list(args.keys())}")
        else:
            # Unknown type - empty object
            logger.warning(f"Tool '{tool_name}' has unexpected arguments type: {type(args)}")
            self.current_tool_call['function']['arguments'] = "{}"
        
        self.tool_calls.append(self.current_tool_call)
        self.current_tool_call = None
    
    def _diagnose_json_truncation(self, json_str: str) -> Dict[str, Any]:
        """
        Analyzes a malformed JSON string to determine if it was truncated.
        
        This helps distinguish between upstream issues (Kiro API cutting off
        large tool call arguments) and actual malformed JSON from the model.
        
        Args:
            json_str: The raw JSON string that failed to parse
        
        Returns:
            Dictionary with diagnostic information:
            - is_truncated: True if the JSON appears to be cut off
            - reason: Human-readable explanation of why it's truncated
            - size_bytes: Size of the received data
        """
        size_bytes = len(json_str.encode('utf-8'))
        stripped = json_str.strip()
        
        # Check for obvious truncation signs
        if not stripped:
            return {"is_truncated": False, "reason": "empty string", "size_bytes": size_bytes}
        
        # Count braces and brackets (simplified, doesn't account for strings perfectly)
        open_braces = stripped.count('{')
        close_braces = stripped.count('}')
        open_brackets = stripped.count('[')
        close_brackets = stripped.count(']')
        
        # Check if JSON starts with { but doesn't end with }
        if stripped.startswith('{') and not stripped.endswith('}'):
            missing = open_braces - close_braces
            return {
                "is_truncated": True,
                "reason": f"missing {missing} closing brace(s)",
                "size_bytes": size_bytes
            }
        
        # Check if JSON starts with [ but doesn't end with ]
        if stripped.startswith('[') and not stripped.endswith(']'):
            missing = open_brackets - close_brackets
            return {
                "is_truncated": True,
                "reason": f"missing {missing} closing bracket(s)",
                "size_bytes": size_bytes
            }
        
        # Check for unbalanced braces/brackets
        if open_braces != close_braces:
            diff = open_braces - close_braces
            return {
                "is_truncated": True,
                "reason": f"unbalanced braces ({open_braces} open, {close_braces} close)",
                "size_bytes": size_bytes
            }
        
        if open_brackets != close_brackets:
            diff = open_brackets - close_brackets
            return {
                "is_truncated": True,
                "reason": f"unbalanced brackets ({open_brackets} open, {close_brackets} close)",
                "size_bytes": size_bytes
            }
        
        # Check for unclosed string (ends with backslash or inside quotes)
        # This is a heuristic - count unescaped quotes
        quote_count = 0
        i = 0
        while i < len(stripped):
            if stripped[i] == '\\' and i + 1 < len(stripped):
                i += 2  # Skip escaped character
                continue
            if stripped[i] == '"':
                quote_count += 1
            i += 1
        
        if quote_count % 2 != 0:
            return {
                "is_truncated": True,
                "reason": "unclosed string literal",
                "size_bytes": size_bytes
            }
        
        # Doesn't look truncated, probably just malformed
        return {"is_truncated": False, "reason": "malformed JSON", "size_bytes": size_bytes}
    
    def get_tool_calls(self) -> List[Dict[str, Any]]:
        """
        Returns all collected tool calls.
        
        Finalizes current tool call if not finished.
        Removes duplicates.
        
        Returns:
            List of unique tool calls
        """
        if self.current_tool_call:
            self._finalize_tool_call()
        return deduplicate_tool_calls(self.tool_calls)
    
    def reset(self) -> None:
        """Resets parser state."""
        self.buffer = ""
        self.last_content = None
        self.current_tool_call = None
        self.tool_calls = []