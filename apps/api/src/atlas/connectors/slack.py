"""Slack as a source: one document per channel per day, readable by the channel's members.

Both ways in, an export folder and the Web API, produce the same channels, users and messages,
and everything after that is shared. A thread stays with the message that started it.
"""

import hashlib
import json
import os
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from atlas.connectors.base import Item, ItemProblem, Listing, SourceUnavailable

API = "https://slack.com/api/"
MAX_ITEMS = 5000
MAX_MESSAGES = 100_000
MAX_EXPORT_FILE_BYTES = 20_000_000
MAX_WAIT_SECONDS = 60
# Joins, leaves, renames and the like carry no subtype listed here.
KEPT_SUBTYPES = {None, "thread_broadcast", "me_message", "file_share", "bot_message"}


@dataclass
class Channel:
    id: str
    name: str
    members: list[str]
    messages: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class User:
    name: str
    email: str  # empty when unknown, or for an account that mustn't be given anything


def _clean(value: object) -> str:
    """One line of printable text: no control characters, no halves of a surrogate pair."""
    kept = "".join(
        c for c in str(value) if c.isspace() or unicodedata.category(c) not in ("Cc", "Cs")
    )
    return " ".join(kept.split())


def _user(raw: dict[str, Any]) -> User:
    profile = raw.get("profile") or {}
    name = (
        profile.get("display_name")
        or profile.get("real_name")
        or raw.get("real_name")
        or raw.get("name")
        or "unknown"
    )
    gone = raw.get("deleted") or raw.get("is_bot")
    email = "" if gone else str(profile.get("email") or "").strip().lower()
    return User(_clean(name), email)


def _users(raw: list[dict[str, Any]]) -> dict[str, User]:
    return {str(u["id"]): _user(u) for u in raw if u.get("id")}


def _plain(text: str, users: dict[str, User]) -> str:
    """Slack's markup as the words a person sees, on one line."""

    def shown(match: re.Match[str]) -> str:
        target, _, label = match.group(1).partition("|")
        if target.startswith("@"):
            return "@" + (users[target[1:]].name if target[1:] in users else label or "someone")
        if target.startswith("#"):
            return "#" + (label or "a-channel")
        if target.startswith("!"):
            return label or "@" + target[1:].split("^")[0]
        return f"{label} ({target})" if label else target

    text = re.sub(r"<([^<>]*)>", shown, text)
    return _clean(text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"))


def _apply_changes(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """An export can list an edit or a deletion as a message of its own, beside the old one."""
    deleted = {
        str(m.get("original_ts") or m.get("deleted_ts"))
        for m in messages
        if m.get("subtype") == "message_deleted"
    }
    edited = {
        str(m.get("original_ts") or (m.get("message") or {}).get("ts")): str(
            (m.get("message") or {}).get("text") or m.get("text") or ""
        )
        for m in messages
        if m.get("subtype") == "message_changed"
    }
    kept: dict[str, dict[str, Any]] = {}
    for m in messages:
        ts = str(m.get("ts") or "")
        if m.get("type") != "message" or m.get("subtype") not in KEPT_SUBTYPES:
            continue
        if not re.fullmatch(r"\d{1,10}(\.\d+)?", ts) or ts in deleted:
            continue
        kept[ts] = {**m, "text": edited[ts]} if ts in edited else m
    return list(kept.values())


def _when(ts: str) -> datetime:
    return datetime.fromtimestamp(float(ts), UTC)


def _days(channel: Channel, users: dict[str, User]) -> dict[str, list[str]]:
    """The lines of each day, oldest first, with each thread under the message that began it."""
    messages = _apply_changes(channel.messages)
    by_ts = {str(m["ts"]): m for m in messages}
    replies: dict[str, list[dict[str, Any]]] = {}
    roots = []
    for m in messages:
        parent = str(m.get("thread_ts") or m["ts"])
        if parent == str(m["ts"]) or parent not in by_ts:
            roots.append(m)
        else:
            replies.setdefault(parent, []).append(m)

    def author(m: dict[str, Any]) -> str:
        found = users.get(str(m.get("user") or ""))
        name = found.name if found else _clean(m.get("username") or "unknown")
        # An app can call itself anything, a member's name included. Slack labels it, so do we.
        app = m.get("subtype") == "bot_message" or m.get("bot_id")
        return f"{name} (app)" if app else name

    days: dict[str, list[str]] = {}
    for root in sorted(roots, key=lambda m: float(m["ts"])):
        day = _when(str(root["ts"])).date().isoformat()
        lines = days.setdefault(day, [])
        said = _plain(str(root.get("text") or ""), users)
        if said:
            lines.append(f"{_when(str(root['ts'])):%H:%M} {author(root)}: {said}")
        for reply in sorted(replies.get(str(root["ts"]), []), key=lambda m: float(m["ts"])):
            answer = _plain(str(reply.get("text") or ""), users)
            if not answer:
                continue
            at = _when(str(reply["ts"]))
            stamp = f"{at:%H:%M}" if at.date().isoformat() == day else f"{at:%Y-%m-%d %H:%M}"
            if not said:
                to = ", replying in a thread"
            elif author(root) == author(reply):
                to = ", following up"
            else:
                to = f", replying to {author(root)}"
            lines.append(f"{stamp} {author(reply)}{to}: {answer}")
    return {day: lines for day, lines in days.items() if lines}


def _loader(data: bytes, limit: int) -> Callable[[], bytes]:
    def load() -> bytes:
        if len(data) > limit:
            raise ItemProblem(f"This day is larger than {limit // (1024 * 1024)} MB.")
        return data

    return load


def document(name: str, day: str, lines: list[str]) -> bytes:
    """The day as a file. Each message is a paragraph of its own, after two of heading."""
    head = f"# #{name} on {day}\n\nSlack messages. Times are UTC."
    return "\n\n".join([head, *lines]).encode("utf-8", "replace") + b"\n"


def _paragraphs(data: bytes) -> list[str]:
    return data.decode("utf-8", "replace").strip().split("\n\n")


def messages_of(data: bytes) -> list[str]:
    """The paragraphs of `document` that are messages."""
    return _paragraphs(data)[2:]


def lost_text(old: bytes, new: bytes) -> bool:
    """Whether anything the old file said, the channel's name included, isn't in the new one."""
    return bool(Counter(_paragraphs(old)) - Counter(_paragraphs(new)))


def _items(channels: list[Channel], users: dict[str, User], max_bytes: int) -> Listing:
    items: list[Item] = []
    unknown: set[str] = set()
    for channel in sorted(channels, key=lambda c: c.name):
        readers = set()
        for member in channel.members:
            found = users.get(member)
            if found and found.email:
                readers.add(found.email)
            elif found is None:
                unknown.add(member)
        for day, lines in _days(channel, users).items():
            data = document(channel.name, day, lines)
            items.append(
                Item(
                    external_id=f"{channel.id}/{day}",
                    title=f"#{channel.name} {day}",
                    filename=f"{channel.name}-{day}.md",
                    marker=hashlib.sha256(data).hexdigest(),
                    readers=frozenset(readers),
                    load=_loader(data, max_bytes),
                )
            )
            if len(items) > MAX_ITEMS:
                raise SourceUnavailable(f"Slack has more than {MAX_ITEMS} channel days.")
    notes = []
    if not any(u.email for u in users.values()):
        notes.append("Slack gave no e-mail addresses, so nobody can be matched or read anything.")
    elif unknown:
        notes.append(f"{len(unknown)} channel members are not in the list of users.")
    return Listing(items, notes)


# --- an export folder ---


def _read(root: Path, path: Path) -> bytes:
    if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(root.resolve()):
        raise SourceUnavailable("The export holds a symbolic link.")
    if path.stat().st_size > MAX_EXPORT_FILE_BYTES:
        raise SourceUnavailable("A file of the export is too large.")
    return path.read_bytes()


def _json_list(data: bytes, name: str) -> list[dict[str, Any]]:
    try:
        found = json.loads(data.decode("utf-8-sig"))
    except ValueError as exc:
        raise SourceUnavailable(f"{name} isn't valid JSON.") from exc
    if not isinstance(found, list) or not all(isinstance(v, dict) for v in found):
        raise SourceUnavailable(f"{name} isn't a list.")
    return found


# Public channels, and private ones where the export has them. The lists of direct messages are
# read only so that a channel can't claim one of their folders.
_LISTS = ("users.json", "channels.json", "groups.json")
_DIRECT = ("dms.json", "mpims.json")


def _heads(root: Path) -> dict[str, bytes]:
    return {n: _read(root, root / n) for n in _LISTS + _DIRECT if (root / n).exists()}


def _day_files(root: Path, folder: str) -> list[os.DirEntry[str]]:
    """A channel's files. Unlike glob this fails when the folder can't be read, so that it
    isn't taken for an emptied channel. A channel nobody wrote in may have no folder."""
    inside = root / folder
    if inside.is_symlink() or inside.is_junction():
        raise SourceUnavailable("The export holds a symbolic link.")
    try:
        with os.scandir(inside) as entries:
            return sorted((e for e in entries if e.name.endswith(".json")), key=lambda e: e.name)
    except FileNotFoundError:
        return []


def _stamps(root: Path, folders: list[str]) -> list[tuple[str, str, int, int]]:
    out = []
    for folder in folders:
        for entry in _day_files(root, folder):
            stat = entry.stat()
            out.append((folder, entry.name, stat.st_size, stat.st_mtime_ns))
    return out


def export_listing(root: Path, max_bytes: int) -> Listing:
    try:
        if root.is_symlink() or not all((root / n).is_file() for n in _LISTS[:2]):
            raise SourceUnavailable(
                "This isn't a Slack export: users.json and channels.json aren't there."
                " Is it mounted?"
            )
        heads = _heads(root)
        users = _users(_json_list(heads["users.json"], "users.json"))
        channels: list[Channel] = []
        total = 0
        # Two channels with one folder would give one's messages to the other's members.
        ids: set[str] = set()
        folders = {
            str(raw.get("name") or raw.get("id") or "").casefold()
            for name in _DIRECT
            if name in heads
            for raw in _json_list(heads[name], name)
        }
        read: list[str] = []
        stamps: list[tuple[str, str, int, int]] = []
        for name in _LISTS[1:]:
            for raw in _json_list(heads[name], name) if name in heads else []:
                folder = str(raw.get("name") or "")
                if (
                    not re.fullmatch(r"[^/\\.:][^/\\:]{0,79}", folder)
                    or _clean(folder) != folder
                    or not raw.get("id")
                ):
                    raise SourceUnavailable(f"{name} has a channel without a usable name or id.")
                members = [str(m) for m in raw.get("members") or []]
                channel = Channel(str(raw["id"]), folder, members)
                if channel.id in ids or folder.casefold() in folders:
                    raise SourceUnavailable("Two conversations of the export share a name or id.")
                ids.add(channel.id)
                folders.add(folder.casefold())
                read.append(folder)
                stamps += _stamps(root, [folder])
                for entry in _day_files(root, folder):
                    data = _read(root, Path(entry.path))
                    channel.messages += _json_list(data, f"{folder}/{entry.name}")
                    if total + len(channel.messages) > MAX_MESSAGES:
                        raise SourceUnavailable(f"The export has over {MAX_MESSAGES} messages.")
                total += len(channel.messages)
                channels.append(channel)
        # An export being unzipped or replaced while it was read.
        if _stamps(root, read) != stamps:
            raise SourceUnavailable("The export changed while it was being read.")
    except OSError as exc:
        raise SourceUnavailable("Part of the export couldn't be read.") from exc

    def unchanged() -> bool:
        try:
            return _heads(root) == heads
        except (OSError, SourceUnavailable):
            return False

    # A drive that dropped out while the days were read looks like emptied channels.
    if not unchanged():
        raise SourceUnavailable("The export changed while it was being read.")
    listing = _items(channels, users, max_bytes)
    return Listing(listing.items, listing.notes, unchanged=unchanged)


# --- the Web API ---


class _Api:
    def __init__(self, client: httpx.Client, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}

    def call(self, method: str, **params: str) -> dict[str, Any]:
        for _ in range(5):
            response = self.client.get(API + method, params=params, headers=self.headers)
            if response.status_code != 429:
                break
            wait = int(response.headers.get("Retry-After", "1"))
            if wait > MAX_WAIT_SECONDS:
                break
            time.sleep(wait)
        if response.status_code == 429:
            raise SourceUnavailable("Slack is limiting requests. The next run tries again.")
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not data.get("ok"):
            # A short code such as invalid_auth or missing_scope.
            error = str(data.get("error") if isinstance(data, dict) else "")[:60]
            raise SourceUnavailable(f"Slack refused {method}: {error}")
        return data

    def pages(self, method: str, key: str, **params: str) -> Iterator[Any]:
        cursor = ""
        for _ in range(2000):
            data = self.call(method, **params, **({"cursor": cursor} if cursor else {}))
            yield from data[key]
            cursor = str((data.get("response_metadata") or {}).get("next_cursor") or "")
            if not cursor:
                return
        raise SourceUnavailable(f"Slack's answer to {method} didn't end.")


def _read_workspace(api: _Api) -> tuple[list[Channel], dict[str, User]]:
    """Messages are read before members, and members before people: whoever is taken out while
    this runs mustn't be given what was said after they left."""
    found = api.pages(
        "conversations.list", "channels", types="public_channel,private_channel", limit="200"
    )
    channels: dict[str, Channel] = {}
    total = 0
    for raw in list(found):
        cid = str(raw["id"])
        if not raw.get("is_member") or cid in channels:
            continue  # the app reads only where it was invited
        name = _clean(re.sub(r"[/\\:]", "-", str(raw.get("name") or cid))) or cid
        channel = channels[cid] = Channel(cid, name, [])
        for message in api.pages("conversations.history", "messages", channel=cid, limit="200"):
            channel.messages.append(message)
            if message.get("reply_count"):
                channel.messages += api.pages(
                    "conversations.replies", "messages", channel=cid, ts=str(message["ts"])
                )
            if total + len(channel.messages) > MAX_MESSAGES:
                raise SourceUnavailable(f"Slack has over {MAX_MESSAGES} messages.")
        total += len(channel.messages)
    for cid, channel in channels.items():
        members = api.pages("conversations.members", "members", channel=cid)
        channel.members = [str(m) for m in members]
    users = _users(list(api.pages("users.list", "members", limit="200")))
    return list(channels.values()), users


def live_listing(
    token: str, max_bytes: int, transport: httpx.BaseTransport | None = None
) -> Listing:
    if not token:
        raise SourceUnavailable("ATLAS_SLACK_TOKEN isn't set.")
    try:
        with httpx.Client(timeout=30, transport=transport) as client:
            channels, users = _read_workspace(_Api(client, token))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        # The message of these can hold the request, so it isn't passed on.
        raise SourceUnavailable("Slack couldn't be reached or answered oddly.") from exc
    listing = _items(channels, users, max_bytes)
    if not channels:
        listing.notes.append("The app isn't in any channel. Type /invite @atlas in one.")
    return listing
