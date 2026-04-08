import os
import sys
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

logging.basicConfig(level=logging.INFO, stream=sys.stderr)
logger = logging.getLogger("max-bot-mcp")

mcp = FastMCP("max-bot")

API_BASE = "https://platform-api.max.ru"
TOKEN = os.environ.get("MAX_BOT_TOKEN", "")

if not TOKEN:
    logger.error("MAX_BOT_TOKEN environment variable is required")
    sys.exit(1)


async def api_request(method: str, path: str, params: dict | None = None) -> dict[str, Any]:
    """Make authenticated request to Max API."""
    headers = {"Authorization": TOKEN}
    async with httpx.AsyncClient() as client:
        response = await client.request(method, f"{API_BASE}{path}", headers=headers, params=params, timeout=30.0)
        response.raise_for_status()
        return response.json()


def parse_date(date_str: str) -> int:
    """Convert date string to Unix timestamp in milliseconds. Supports: 'today', 'yesterday', 'YYYY-MM-DD'."""
    now = datetime.now(timezone.utc)
    if date_str == "today":
        dt = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elif date_str == "yesterday":
        dt = (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        try:
            dt = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except ValueError:
            raise ValueError(f"Invalid date format: '{date_str}'. Use 'today', 'yesterday', or 'YYYY-MM-DD'.")
    return int(dt.timestamp() * 1000)


@mcp.tool()
async def get_chats() -> str:
    """Get list of all bot chats in Max messenger."""
    data = await api_request("GET", "/chats")
    chats = data.get("chats", [])
    if not chats:
        return "No chats found."
    lines = []
    for chat in chats:
        chat_id = chat.get("chat_id", "?")
        title = chat.get("title", "Untitled")
        chat_type = chat.get("type", "unknown")
        participants = chat.get("participants_count", "?")
        lines.append(f"- [{chat_type}] {title} (id: {chat_id}, participants: {participants})")
    return "\n".join(lines)


@mcp.tool()
async def get_chat_members(chat_id: int) -> str:
    """Get list of members in a Max chat.

    Args:
        chat_id: ID of the chat
    """
    data = await api_request("GET", f"/chats/{chat_id}/members")
    members = data.get("members", [])
    if not members:
        return "No members found."
    lines = []
    for m in members:
        user = m.get("user", {})
        name = user.get("name", "Unknown")
        user_id = user.get("user_id", "?")
        is_admin = m.get("is_admin", False)
        role = " [admin]" if is_admin else ""
        lines.append(f"- {name} (id: {user_id}){role}")
    return "\n".join(lines)


@mcp.tool()
async def get_messages(
    chat_id: int,
    from_date: str = "",
    to_date: str = "",
    count: int = 50,
) -> str:
    """Get messages from a Max chat with optional date filtering.

    Args:
        chat_id: ID of the chat
        from_date: Start date filter — 'today', 'yesterday', or 'YYYY-MM-DD'. Empty = no filter.
        to_date: End date filter — 'today', 'yesterday', or 'YYYY-MM-DD'. Empty = no filter.
        count: Max messages to return (default 50, API max per request is 100)
    """
    params: dict[str, Any] = {"chat_id": chat_id}
    if from_date:
        params["from"] = parse_date(from_date)
    if to_date:
        params["to"] = parse_date(to_date)

    all_messages = []
    remaining = count
    current_to = params.get("to")

    while remaining > 0:
        batch_size = min(remaining, 100)
        req_params = {**params, "count": batch_size}
        if current_to is not None:
            req_params["to"] = current_to

        data = await api_request("GET", "/messages", params=req_params)
        messages = data.get("messages", [])
        if not messages:
            break

        all_messages.extend(messages)
        remaining -= len(messages)

        if len(messages) < batch_size:
            break

        last_ts = messages[-1].get("timestamp")
        if last_ts is not None:
            current_to = last_ts - 1
        else:
            break

    if not all_messages:
        return "No messages found."

    lines = []
    for msg in all_messages:
        sender = msg.get("sender", {}).get("name", "Unknown")
        text = msg.get("body", {}).get("text", "")
        ts = msg.get("timestamp", 0)
        dt = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else "?"
        attachments = msg.get("body", {}).get("attachments", [])
        att_info = ""
        if attachments:
            att_types = [a.get("type", "?") for a in attachments]
            att_info = f" [attachments: {', '.join(att_types)}]"
        msg_id = msg.get("body", {}).get("mid", msg.get("message", {}).get("mid", "?"))
        lines.append(f"[{dt}] {sender} (msg_id: {msg_id}): {text}{att_info}")
    return "\n".join(lines)


@mcp.tool()
async def search_messages(
    chat_id: int,
    query: str,
    from_date: str = "",
    to_date: str = "",
    max_scan: int = 5000,
) -> str:
    """Search messages in a Max chat by text content.

    Args:
        chat_id: ID of the chat
        query: Text to search for (case-insensitive)
        from_date: Start date — 'today', 'yesterday', or 'YYYY-MM-DD'
        to_date: End date — 'today', 'yesterday', or 'YYYY-MM-DD'
        max_scan: Max messages to scan (default 5000, to avoid unbounded loops)
    """
    params: dict[str, Any] = {"chat_id": chat_id, "count": 100}
    if from_date:
        params["from"] = parse_date(from_date)
    if to_date:
        params["to"] = parse_date(to_date)

    matched = []
    scanned = 0
    current_to = params.get("to")
    query_lower = query.lower()

    while scanned < max_scan:
        req_params = {**params}
        if current_to is not None:
            req_params["to"] = current_to

        data = await api_request("GET", "/messages", params=req_params)
        messages = data.get("messages", [])
        if not messages:
            break

        scanned += len(messages)
        for msg in messages:
            text = msg.get("body", {}).get("text", "")
            if query_lower in text.lower():
                sender = msg.get("sender", {}).get("name", "Unknown")
                ts = msg.get("timestamp", 0)
                dt = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else "?"
                msg_id = msg.get("body", {}).get("mid", "?")
                matched.append(f"[{dt}] {sender} (msg_id: {msg_id}): {text}")

        if len(messages) < 100:
            break

        last_ts = messages[-1].get("timestamp")
        if last_ts is not None:
            current_to = last_ts - 1
        else:
            break

    if not matched:
        return f"No messages matching '{query}' found."
    return f"Found {len(matched)} messages:\n" + "\n".join(matched)


async def download_attachment(
    message_id: str,
    attachment_type: str | None,
    save_path: str,
) -> str:
    """Download attachment from a message. Returns path to saved file."""
    data = await api_request("GET", "/messages", params={"message_ids": message_id})
    messages = data.get("messages", [])
    if not messages:
        return f"Message {message_id} not found."

    msg = messages[0]
    attachments = msg.get("body", {}).get("attachments", [])
    if not attachments:
        return "No attachments in this message."

    target = None
    for att in attachments:
        if attachment_type is None or att.get("type") == attachment_type:
            target = att
            break

    if target is None:
        available = [a.get("type", "?") for a in attachments]
        return f"No {'audio' if attachment_type == 'audio' else 'matching'} attachment found. Available: {', '.join(available)}"

    url = target.get("url") or target.get("payload", {}).get("url")
    if not url:
        return f"No download URL in attachment: {target}"

    save_dir = Path(save_path)
    save_dir.mkdir(parents=True, exist_ok=True)

    raw_filename = target.get("filename") or target.get("payload", {}).get("filename") or f"{message_id}_{target.get('type', 'file')}"
    filename = Path(raw_filename).name  # Strip directory components to prevent path traversal

    async with httpx.AsyncClient() as client:
        response = await client.get(url, timeout=120.0, follow_redirects=True)
        response.raise_for_status()
        content = response.content

    # Add extension based on content type or magic bytes if missing
    if "." not in filename:
        content_type = response.headers.get("content-type", "")
        ext_map = {
            "audio/mpeg": ".mp3", "audio/mp3": ".mp3", "audio/ogg": ".ogg",
            "audio/wav": ".wav", "audio/flac": ".flac", "audio/aac": ".aac",
            "video/mp4": ".mp4", "image/jpeg": ".jpg", "image/png": ".png",
            "application/pdf": ".pdf",
        }
        ext = ext_map.get(content_type.split(";")[0].strip(), "")
        if not ext and (content[:3] == b"ID3" or content[:2] == b"\xff\xfb"):
            ext = ".mp3"
        elif not ext and content[:4] == b"OggS":
            ext = ".ogg"
        filename += ext

    file_path = (save_dir / filename).resolve()
    if not str(file_path).startswith(str(save_dir.resolve())):
        return f"Unsafe filename rejected: {raw_filename}"

    file_path.write_bytes(content)

    return str(file_path.resolve())


@mcp.tool()
async def download_audio(
    message_id: str,
    save_path: str = "./downloads",
) -> str:
    """Download audio attachment from a Max message.

    Args:
        message_id: ID of the message containing audio
        save_path: Directory to save the file (default: ./downloads)
    """
    return await download_attachment(message_id, "audio", save_path)


@mcp.tool()
async def download_file(
    message_id: str,
    save_path: str = "./downloads",
) -> str:
    """Download any file attachment from a Max message.

    Args:
        message_id: ID of the message containing the file
        save_path: Directory to save the file (default: ./downloads)
    """
    return await download_attachment(message_id, None, save_path)


if __name__ == "__main__":
    mcp.run(transport="stdio")
