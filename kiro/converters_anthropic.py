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
Converters for transforming Anthropic Messages API format to Kiro format.

This module is an adapter layer that converts Anthropic-specific formats
to the unified format used by converters_core.py.
"""

from typing import Any, Dict, List, Optional

from loguru import logger

from kiro.config import HIDDEN_MODELS
from kiro.model_resolver import get_model_id_for_kiro
from kiro.models_anthropic import (
    AnthropicMessagesRequest,
    AnthropicMessage,
    AnthropicTool,
)
from kiro.converters_core import (
    UnifiedMessage,
    UnifiedTool,
    ThinkingConfig,
    build_kiro_payload,
    extract_text_content,
    extract_images_from_content,
)


def convert_anthropic_content_to_text(content: Any) -> str:
    """
    Extracts text content from Anthropic message content.

    Anthropic content can be:
    - String: "Hello, world!"
    - List of content blocks: [{"type": "text", "text": "Hello"}]

    Args:
        content: Anthropic message content

    Returns:
        Extracted text content
    """
    if isinstance(content, str):
        return content

    if isinstance(content, list):
        text_parts = []
        for block in content:
            btype = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
            if btype == "text":
                val = block.get("text", "") if isinstance(block, dict) else getattr(block, "text", "")
                if val:
                    text_parts.append(val)
            elif btype == "document":
                src = block.get("source") if isinstance(block, dict) else getattr(block, "source", None)
                title = block.get("title") if isinstance(block, dict) else getattr(block, "title", None)
                if isinstance(src, dict):
                    stype = src.get("type")
                    if stype == "text" and isinstance(src.get("data"), str):
                        prefix = f"[Document: {title}]\n" if title else ""
                        text_parts.append(prefix + src["data"])
                    elif stype == "content":
                        extracted = convert_anthropic_content_to_text(src.get("content"))
                        if extracted:
                            text_parts.append(extracted)
                    elif stype == "base64" and _map_document_media_type(src.get("media_type"), title):
                        # Handled natively via Kiro UserInputMessage.documents
                        pass
                    else:
                        label = title or src.get("media_type") or "attachment"
                        text_parts.append(f"[Attached document: {label}]")
            elif btype == "web_search_tool_result":
                wcontent = block.get("content") if isinstance(block, dict) else getattr(block, "content", None)
                if isinstance(wcontent, list):
                    snippets = []
                    for item in wcontent:
                        if isinstance(item, dict) and item.get("type") == "web_search_result":
                            t = item.get("title", "")
                            u = item.get("url", "")
                            c = item.get("encrypted_content", "") or item.get("snippet", "")
                            snippets.append(f"- {t} ({u}): {c}")
                    if snippets:
                        text_parts.append("\n[Web search results]\n" + "\n".join(snippets) + "\n")
        return "".join(text_parts)

    return str(content) if content else ""


def extract_system_prompt(system: Any) -> str:
    """
    Extracts system prompt text from Anthropic system field.

    Anthropic API supports system in two formats:
    1. String: "You are helpful"
    2. List of content blocks: [{"type": "text", "text": "...", "cache_control": {...}}]

    The second format is used for prompt caching with cache_control.
    We extract only the text, ignoring cache_control (not supported by Kiro).

    Args:
        system: System prompt in string or list format

    Returns:
        Extracted system prompt as string
    """
    if system is None:
        return ""

    if isinstance(system, str):
        return system

    if isinstance(system, list):
        text_parts = []
        for block in system:
            if isinstance(block, dict):
                # Handle {"type": "text", "text": "...", "cache_control": {...}}
                if block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
            elif hasattr(block, "type") and block.type == "text":
                # Handle Pydantic model
                text_parts.append(getattr(block, "text", ""))
        return "\n".join(text_parts)

    return str(system)


_DOC_MEDIA_TYPE_MAP = {
    "application/pdf": "pdf",
    "text/csv": "csv",
    "text/markdown": "md",
    "text/x-markdown": "md",
    "text/plain": "txt",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "doc",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xls",
}


def _map_document_media_type(media_type: Optional[str], title: Optional[str] = None) -> Optional[str]:
    mt = (media_type or "").split(";")[0].strip().lower()
    if mt in _DOC_MEDIA_TYPE_MAP:
        return _DOC_MEDIA_TYPE_MAP[mt]
    if title and "." in title:
        ext = title.rsplit(".", 1)[-1].strip().lower()
        if ext in ("pdf", "csv", "md", "txt", "doc", "xls"):
            return ext
        if ext == "docx":
            return "doc"
        if ext == "xlsx":
            return "xls"
    return None


def extract_documents_from_anthropic_content(content: Any) -> List[Dict[str, Any]]:
    """Extract native base64 document attachments (PDF/MD/TXT/CSV/DOC/XLS) for Kiro."""
    docs: List[Dict[str, Any]] = []
    if not isinstance(content, list):
        return docs
    for block in content:
        btype = block.get("type") if isinstance(block, dict) else getattr(block, "type", None)
        if btype != "document":
            continue
        src = block.get("source") if isinstance(block, dict) else getattr(block, "source", None)
        title = block.get("title") if isinstance(block, dict) else getattr(block, "title", None)
        if not isinstance(src, dict):
            continue
        if src.get("type") != "base64":
            continue
        data = src.get("data")
        if not isinstance(data, str) or not data:
            continue
        fmt = _map_document_media_type(src.get("media_type"), title)
        if not fmt:
            continue
        docs.append({
            "format": fmt,
            "name": title or f"attachment_{len(docs) + 1}",
            "data": data,
        })
    return docs


def extract_tool_results_from_anthropic_content(content: Any) -> List[Dict[str, Any]]:
    """
    Extracts tool results from Anthropic message content.

    Looks for content blocks with type="tool_result".

    Args:
        content: Anthropic message content (list of content blocks)

    Returns:
        List of tool results in unified format
    """
    tool_results = []

    if not isinstance(content, list):
        return tool_results

    for block in content:
        block_type = None
        tool_use_id = None
        result_content = ""

        is_error = False
        if isinstance(block, dict):
            block_type = block.get("type")
            tool_use_id = block.get("tool_use_id")
            result_content = block.get("content", "")
            is_error = bool(block.get("is_error", False))
        elif hasattr(block, "type"):
            block_type = block.type
            tool_use_id = getattr(block, "tool_use_id", None)
            result_content = getattr(block, "content", "")
            is_error = bool(getattr(block, "is_error", False))

        if block_type == "tool_result" and tool_use_id:
            # Convert content to text if it's a list
            if isinstance(result_content, list):
                result_content = extract_text_content(result_content)
            elif not isinstance(result_content, str):
                result_content = str(result_content) if result_content else ""

            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use_id,
                    "content": result_content or "(empty result)",
                    "is_error": is_error,
                }
            )

    return tool_results


def extract_images_from_tool_results(content: Any) -> List[Dict[str, Any]]:
    """
    Extracts images from tool_result content blocks.

    Tool results in Anthropic format can contain images (e.g., screenshots from browser tools).
    This function extracts those images so they can be passed to the model.

    Args:
        content: Anthropic message content (list of content blocks)

    Returns:
        List of images in unified format: [{"media_type": "image/jpeg", "data": "base64..."}]
    """
    images: List[Dict[str, Any]] = []

    if not isinstance(content, list):
        return images

    for block in content:
        block_type = None
        result_content = None

        if isinstance(block, dict):
            block_type = block.get("type")
            result_content = block.get("content")
        elif hasattr(block, "type"):
            block_type = block.type
            result_content = getattr(block, "content", None)

        if block_type == "tool_result" and isinstance(result_content, list):
            # Extract images from the tool_result's content
            tool_result_images = extract_images_from_content(result_content)
            images.extend(tool_result_images)

    if images:
        logger.debug(f"Extracted {len(images)} image(s) from tool_result content")

    return images

    return tool_results


def extract_tool_uses_from_anthropic_content(content: Any) -> List[Dict[str, Any]]:
    """
    Extracts tool uses from Anthropic assistant message content.

    Looks for content blocks with type="tool_use".

    Args:
        content: Anthropic message content (list of content blocks)

    Returns:
        List of tool calls in unified format
    """
    tool_calls = []

    if not isinstance(content, list):
        return tool_calls

    for block in content:
        block_type = None
        tool_id = None
        tool_name = None
        tool_input = {}

        if isinstance(block, dict):
            block_type = block.get("type")
            tool_id = block.get("id")
            tool_name = block.get("name")
            tool_input = block.get("input", {})
        elif hasattr(block, "type"):
            block_type = block.type
            tool_id = getattr(block, "id", None)
            tool_name = getattr(block, "name", None)
            tool_input = getattr(block, "input", {})

        if block_type == "tool_use" and tool_id and tool_name:
            tool_calls.append(
                {
                    "id": tool_id,
                    "type": "function",
                    "function": {
                        "name": tool_name,
                        "arguments": tool_input
                        if isinstance(tool_input, str)
                        else tool_input,
                    },
                }
            )

    return tool_calls


def convert_anthropic_messages(
    messages: List[AnthropicMessage],
) -> List[UnifiedMessage]:
    """
    Converts Anthropic messages to unified format.

    Handles:
    - Text content (string or list of text blocks)
    - Tool use blocks (assistant messages)
    - Tool result blocks (user messages)

    Args:
        messages: List of Anthropic messages

    Returns:
        List of messages in unified format
    """

    unified_messages = []
    total_tool_calls = 0
    total_tool_results = 0
    total_images = 0

    for msg in messages:
        role = "user" if msg.role == "system" else msg.role
        content = msg.content

        # Extract text content
        text_content = convert_anthropic_content_to_text(content)

        # Extract tool-related data and images based on role
        tool_calls = None
        tool_results = None
        images = None
        documents = None

        if role == "assistant":
            # Assistant messages may contain tool_use blocks
            tool_calls = extract_tool_uses_from_anthropic_content(content)
            if tool_calls:
                total_tool_calls += len(tool_calls)

        elif role == "user":
            # User messages may contain tool_result blocks, images, and native documents
            tool_results = extract_tool_results_from_anthropic_content(content)
            if tool_results:
                total_tool_results += len(tool_results)

            # Extract images from user messages (both top-level and inside tool_results)
            images = extract_images_from_content(content)

            # Also extract images from inside tool_result content blocks
            # (e.g., screenshots returned by browser MCP tools)
            tool_result_images = extract_images_from_tool_results(content)
            if tool_result_images:
                if images:
                    images.extend(tool_result_images)
                else:
                    images = tool_result_images

            if images:
                total_images += len(images)

            documents = extract_documents_from_anthropic_content(content)

        # Detect Anthropic cache_control on any content block or message
        msg_cache_control = getattr(msg, "cache_control", None)
        if not msg_cache_control and isinstance(content, list):
            for block in content:
                cc = block.get("cache_control") if isinstance(block, dict) else getattr(block, "cache_control", None)
                if cc:
                    msg_cache_control = cc

        unified_msg = UnifiedMessage(
            role=role,
            content=text_content,
            tool_calls=tool_calls if tool_calls else None,
            tool_results=tool_results if tool_results else None,
            images=images if images else None,
            documents=documents if documents else None,
            cache_control=msg_cache_control,
        )
        unified_messages.append(unified_msg)

    # Log summary if any tool content or images were found
    if total_tool_calls > 0 or total_tool_results > 0 or total_images > 0:
        logger.debug(
            f"Converted {len(messages)} Anthropic messages: "
            f"{total_tool_calls} tool_calls, {total_tool_results} tool_results, {total_images} images"
        )

    return unified_messages


def convert_anthropic_tools(
    tools: Optional[List[AnthropicTool]],
) -> Optional[List[UnifiedTool]]:
    """
    Converts Anthropic tools to unified format.

    Args:
        tools: List of Anthropic tools

    Returns:
        List of tools in unified format, or None if no tools
    """
    if not tools:
        return None

    unified_tools = []
    for tool in tools:
        # Handle both dict and Pydantic model
        if isinstance(tool, dict):
            name = tool.get("name", "")
            description = tool.get("description")
            input_schema = tool.get("input_schema", {})
            cache_control = tool.get("cache_control")
        else:
            name = tool.name
            description = tool.description
            input_schema = tool.input_schema
            cache_control = getattr(tool, "cache_control", None)

        unified_tools.append(
            UnifiedTool(
                name=name,
                description=description,
                input_schema=input_schema,
                cache_control=cache_control,
            )
        )

    return unified_tools if unified_tools else None


def extract_thinking_config_from_anthropic(request: AnthropicMessagesRequest) -> ThinkingConfig:
    """
    Extract thinking configuration from Anthropic request.
    
    Handles thinking parameter:
    - {"type": "enabled", "budget_tokens": N} → enabled with budget
    - {"type": "disabled"} → disabled
    - None → enabled with default budget
    
    Args:
        request: Anthropic MessagesRequest
    
    Returns:
        ThinkingConfig for core layer
    
    Examples:
        >>> # No thinking specified → use defaults
        >>> request = AnthropicMessagesRequest(model="claude-sonnet-4.5", messages=[...], max_tokens=4096)
        >>> extract_thinking_config_from_anthropic(request)
        ThinkingConfig(enabled=True, budget_tokens=None)
        
        >>> # Explicitly disabled
        >>> request.thinking = {"type": "disabled"}
        >>> extract_thinking_config_from_anthropic(request)
        ThinkingConfig(enabled=False, budget_tokens=None)
        
        >>> # Enabled with custom budget
        >>> request.thinking = {"type": "enabled", "budget_tokens": 8000}
        >>> extract_thinking_config_from_anthropic(request)
        ThinkingConfig(enabled=True, budget_tokens=8000)
    """
    explicit_effort = None
    output_cfg = getattr(request, "output_config", None)
    if isinstance(output_cfg, dict):
        raw_effort = output_cfg.get("effort")
        if isinstance(raw_effort, str) and raw_effort.strip():
            explicit_effort = raw_effort.strip().lower()

    if not request.thinking or not isinstance(request.thinking, dict):
        return ThinkingConfig(enabled=True, budget_tokens=None, effort=explicit_effort)
    
    thinking_type = request.thinking.get("type")
    
    if thinking_type == "disabled":
        return ThinkingConfig(enabled=False, budget_tokens=None, effort=None)
    
    if thinking_type in ("enabled", "adaptive"):
        budget = request.thinking.get("budget_tokens")
        logger.debug(
            f"Extracted thinking config from Anthropic: type={thinking_type!r}, budget={budget}, effort={explicit_effort!r}"
        )
        return ThinkingConfig(enabled=True, budget_tokens=budget, effort=explicit_effort)
    
    return ThinkingConfig(enabled=True, budget_tokens=None, effort=explicit_effort)


def anthropic_to_kiro(
    request: AnthropicMessagesRequest, conversation_id: str, profile_arn: str
) -> dict:
    """
    Converts Anthropic Messages API request to Kiro API payload.

    This is the main entry point for Anthropic → Kiro conversion.

    Key differences from OpenAI:
    - System prompt is a separate field (not in messages)
    - Content can be string or list of content blocks
    - Tool format uses input_schema instead of parameters

    Args:
        request: Anthropic MessagesRequest
        conversation_id: Unique conversation ID
        profile_arn: AWS CodeWhisperer profile ARN

    Returns:
        Payload dictionary for POST request to Kiro API

    Raises:
        ValueError: If there are no messages to send
    """
    # Convert messages to unified format
    unified_messages = convert_anthropic_messages(request.messages)

    # Clean up trivial trailing assistant JSON prefill (e.g. "{" / "[" / "```json")
    # so Kiro doesn't insert an awkward synthetic "(empty placeholder)" user turn
    if (
        len(unified_messages) >= 2
        and unified_messages[-1].role == "assistant"
        and not unified_messages[-1].tool_calls
        and isinstance(unified_messages[-1].content, str)
        and unified_messages[-1].content.strip() in ("{", "[", "```json", "```")
    ):
        logger.debug(f"Dropping trivial trailing assistant prefill: {unified_messages[-1].content.strip()!r}")
        unified_messages = unified_messages[:-1]

    # Convert tools to unified format and apply tool_choice constraints
    unified_tools = convert_anthropic_tools(request.tools)
    tc = request.tool_choice
    tc_type = None
    tc_name = None
    if isinstance(tc, dict):
        tc_type = (tc.get("type") or "").strip().lower()
        tc_name = tc.get("name")
    elif tc is not None:
        tc_type = str(getattr(tc, "type", "") or "").strip().lower()
        tc_name = getattr(tc, "name", None)

    tool_choice_note = ""
    if tc_type == "none":
        unified_tools = None
    elif tc_type == "tool" and tc_name and unified_tools:
        matched = [t for t in unified_tools if t.name == tc_name]
        if matched:
            unified_tools = matched
        tool_choice_note = f"\n\n[Tool requirement: You MUST invoke the tool '{tc_name}' in this turn.]"
    elif tc_type == "any" and unified_tools:
        tool_choice_note = "\n\n[Tool requirement: You MUST invoke at least one of the provided tools in this turn.]"

    if tool_choice_note and unified_messages and unified_messages[-1].role == "user":
        cur_txt = extract_text_content(unified_messages[-1].content)
        unified_messages[-1].content = (cur_txt + tool_choice_note) if cur_txt else tool_choice_note.strip()

    # System prompt is already separate in Anthropic format!
    # It can be a string or list of content blocks (for prompt caching)
    system_prompt = extract_system_prompt(request.system)
    system_cache_control = False
    if isinstance(request.system, list):
        for block in request.system:
            cc = block.get("cache_control") if isinstance(block, dict) else getattr(block, "cache_control", None)
            if cc:
                system_cache_control = True
                break

    # Get model ID for Kiro API (normalizes + resolves hidden models)
    # Pass-through principle: we normalize and send to Kiro, Kiro decides if valid
    model_id = get_model_id_for_kiro(request.model, HIDDEN_MODELS)

    # Extract thinking configuration from thinking parameter
    thinking_config = extract_thinking_config_from_anthropic(request)

    logger.debug(
        f"Converting Anthropic request: model={request.model} -> {model_id}, "
        f"messages={len(unified_messages)}, tools={len(unified_tools) if unified_tools else 0}, "
        f"system_prompt_length={len(system_prompt)}, "
        f"thinking_enabled={thinking_config.enabled}, thinking_budget={thinking_config.budget_tokens}"
    )

    # Use core function to build payload
    result = build_kiro_payload(
        messages=unified_messages,
        system_prompt=system_prompt,
        model_id=model_id,
        tools=unified_tools,
        conversation_id=conversation_id,
        profile_arn=profile_arn,
        thinking_config=thinking_config,
        system_cache_control=system_cache_control,
    )

    return result.payload
