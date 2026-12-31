"""Shared descriptors for scoped operations. Handlers do not depend on argparse."""
from dataclasses import dataclass
from typing import Callable

from .capabilities import capabilities
from .refs import inspect_message
from ..operations.folders import folders
from ..operations.saved import saved
from ..operations.drafts import draft
from ..operations.polls import results as poll_results
from ..operations.permissions import members, permissions, profile
from ..operations.changes import changes
from ..operations.dialogs import list_dialogs
from ..operations.inbox import inbox
from ..operations.emoji import download as download_emoji
from ..operations.reactions import inspect_reactions
from ..operations.media import media_operation
from ..operations.preview import preview
from ..operations.gallery import gallery
from ..operations.threads import browse_thread, probe_message
from ..operations.search import FILTERS, search_messages


@dataclass(frozen=True)
class Operation:
    help: str
    handler: Callable
    inputs: tuple
    output: str
    example: str
    effect: str = "read"
    account_required: bool = True
    views: bool = True


FOLDERS = ("main", "archive", "all")
PAGE = (("--limit", dict(type=int, default=20, help="page size (1-100)")),
        ("--cursor", dict(help="continue with the same account and filters")))
DIALOGS = PAGE + (
    ("--folder", dict(choices=FOLDERS)),
    ("--type", dict(dest="chat_type", choices=("private", "bot", "group", "supergroup", "channel"))),
    ("--pinned-only", dict(action="store_true")),
    ("--scan-limit", dict(type=int, help="maximum candidates per folder (1-2000, default 200)")),
)

PACK = (("pack", dict(help="Emoji pack short name or https://t.me/addemoji/NAME")),
        ("--pack-version", dict(help="version from the first page; required to continue or edit")))
PACK_ITEM = (("pack", dict(help="Emoji pack short name or addemoji link")),
             ("--pack-version", dict(required=True, help="version from emoji-pack")),
             ("--id", dict(dest="emoji_id", required=True, help="decimal ID from this pack")))
PACK_PAGE = PACK + (
    ("--id", dict(dest="emoji_id", help="focus on one decimal document ID")),
    ("--after", dict(type=int, help="continue after this pack position using --pack-version")),
    ("--query", dict(help="match local descriptions, interpretations and tags")),
    ("--unknown", dict(action="store_true", help="only emoji without a saved note")),
)
CHAT = (("chat_id", {}),)
TOPIC = (("--topic", dict(type=int, help="forum topic ID")),)

MEDIA = (("--media", dict(choices=sorted(FILTERS))),)
SEARCH_PAGE = PAGE + (
    ("--max-tokens", dict(type=int, help="compact response token cap including metadata; implies a projected view")),
    ("--tokenizer", dict(choices=("o200k_base", "cl100k_base"), help="local tokenizer for --max-tokens")),
    ("--refs", dict(action="store_true", help="include account-bound m1 message addresses")),
    ("--explain", dict(action="store_true", help="show text evidence or mark Telegram-only matches")),
)
SEARCH = CHAT + (("query", dict(nargs="?", default="")),
                 ("--local", dict(action="store_true", help="match text locally in a bounded single-chat sample")),
                 ("--scan-limit", dict(type=int, help="local candidates to check before text matching (1-100, default 50)")),
                 ("--near", dict(type=int, help="local search around this message ID, excluding the message itself")),
                 ("--before", dict(type=int, help="older visible messages near the anchor (0-49, default 10)")),
                 ("--after", dict(type=int, help="newer visible messages near the anchor (0-49, default 10)")),
                 ("--from-user", dict(help="user ID, @username or me")),
                 ("--since", dict(help="UTC date or timestamp with offset")),
                 ("--until", dict(help="UTC date or timestamp with offset"))) + TOPIC + MEDIA + SEARCH_PAGE

MESSAGE = CHAT + (("message_id", dict(type=int)),)

BUDGET = (("--max-bytes", dict(type=int, help="optional positive byte budget for the whole download")),)

ADDRESS = (("chat_id", dict(help="Chat before message ID, or an m1 reference or t.me message link alone.")),
           ("message_id", dict(type=int, nargs="?", help="Required with a chat; omit for a link or reference.")))

CHANGES = CHAT + (("--consumer", dict(required=True, help="stable per-job name (1-48 letters, digits, _ or -)")),
                  ("--recheck", dict(type=int, help="compare the last 1-32 matched messages; keep this window on ACK/status")),
                  ("--since-last", dict(action="store_true", help="poll a local stream; ACK only after consumption")),
                  ("--ack", dict(help="commit the pending page with meta.ack")),
                  ("--status", dict(action="store_true", help="inspect local progress, version and expiry")),
                  ("--forget", dict(help="clear only this local stream using its status version")),
                  ("--from-now", dict(action="store_true", help="start after the latest visible message")),
                  ("--backfill", dict(type=int, help="start within the latest 1-100 visible messages")),
                  ("--kind", dict(choices=("all", "text", "media"), default="all", help="filter after scanning")),
                  ("--max-bytes", dict(type=int, help="compact page data budget, default 32768, maximum 262144"))) + TOPIC + PAGE

INBOX = PAGE + (
    ("--folder", dict(choices=FOLDERS, default="main")),
    ("--scan-limit", dict(type=int, default=30, help="total dialog slots across folders (1-100)")),
    ("--rpc-limit", dict(type=int, default=5, help="logical Telegram reads including identity (2-8)")),
)

OPERATIONS = {
    "capabilities": Operation(
        "check read, send, pin, delete, download and member management without trying those actions",
        capabilities, (("--chat", dict(dest="chat_id", required=True, help="numeric chat ID or @username")),
                       ("--local", dict(action="store_true", help="inspect local support only; login and rights stay unknown"))),
        "capability_snapshot", "capabilities --chat @example", views=False),
    "folders": Operation("list custom chat folders; detail shows explicit peers and rules, not expanded matches",
                         folders, (("--folder-id", dict(type=int, help="Exact custom folder ID, not main or archive.")),
                                   ("--query", dict(help="Local case-insensitive title substring."))),
                         "folder[]", "--view detail folders --folder-id 2"),
    "saved": Operation("list or search this account's Saved Messages, or read one saved ID or reference",
                       saved, (("query", dict(nargs="?", help="Telegram search within Saved Messages")),
                               ("--ref", dict(help="Saved m1 address for this account")),
                               ("--message-id", dict(type=int, help="ID in Saved Messages, not the original chat"))) + PAGE,
                       "message[]", "saved --limit 5"),
    "draft": Operation("read one unsent Telegram draft; specify the exact topic for forums",
                       draft, CHAT + TOPIC, "draft_snapshot", "draft @example --topic 7", views=False),
    "poll_results": Operation("read poll totals and ordered vote counts without voter identities or voting",
                              poll_results, MESSAGE, "poll_snapshot", "poll-results @example 85", views=False),
    "members": Operation("page visible group or channel members; check visibility and partial before drawing conclusions",
                         members, CHAT + PAGE, "visible_member[]", "members @example --limit 2", views=False),
    "permissions": Operation("check the selected account's role and reported admin or member rights",
                             permissions, CHAT, "own_permissions", "permissions @example", views=False),
    "profile": Operation("read peer identity, verification flags and optional bot Mini App metadata",
                         profile, CHAT + (("--miniapp", dict(help="@main or an app short name; never launch")),),
                         "profile", "profile @example", views=False),
    "inbox": Operation("rank unread chats with latest activity and evidence for direct mentions and replies",
                       inbox, INBOX, "inbox_chat[]", "inbox --limit 5 --rpc-limit 3"),
    "changes": Operation("poll new messages oldest first; optionally recheck earlier ones for changes", changes, CHANGES,
                         "message[]", "changes -1001234567890 --consumer reports --from-now"),
    "inspect": Operation("read one verified message and return a reusable account-bound ref", inspect_message,
                         ADDRESS + (("--with-version", dict(action="store_true", help="pin this observation for a reviewed reply or reaction")),),
                         "message", "inspect https://t.me/example/7/42"),
    "album": Operation("inspect visible album members without downloading", media_operation,
                       ADDRESS, "message[]", "--view detail album @example 42"),
    "reactions": Operation("inspect reaction totals, my selection, policy and custom emoji IDs in text, quotes, rich blocks, captions, buttons and reactions",
                           inspect_reactions, ADDRESS + (("--with-version", dict(action="store_true", help="pin this reaction target")),
                                                        ("--recall-pack", dict(
                               help="Recall versioned notes for IDs in this message from one granted pack, no media.")),),
                           "reaction_state", "reactions @example 42", views=False),
    "emoji_art": Operation("save one numbered JPEG of up to six pack members", gallery,
                           PACK_PAGE + (("--limit", dict(type=int, default=6)),
                                        ("--allow-original", dict(action="store_true", help="permit original for motion")),
                                        ("--frames", dict(type=int, help="2–6 timed samples with --allow-original")),
                                        ("--max-bytes", dict(type=int, default=6291456))),
                           "pack_sheet", "emoji-art AgentArt --limit 3", effect="local_write", views=False),
    "emoji_note": Operation("create, correct or delete a local pack annotation, not a Telegram edit", gallery,
                            PACK_ITEM + (("--description", dict(help="observed visual description, up to 512 characters")),
                                         ("--interpretation", dict(help="possible meaning, not visual evidence (1–256)")),
                                         ("--clear-interpretation", dict(action="store_true")),
                                         ("--tag", dict(dest="tags", action="append", help="repeat to replace tags")),
                                         ("--clear-tags", dict(action="store_true")),
                                         ("--revision", dict(help="expected note revision for update or delete")),
                                         ("--delete", dict(action="store_true"))),
                            "local_note", "emoji-note AgentArt --id 9007199254740993 --pack-version 4a437517bca781797c6eaff2306a1ea6 --description 'gold star'",
                            effect="local_write", views=False),
    "emoji_save": Operation("save one pack original without overwriting", gallery,
                            PACK_ITEM + (("--max-bytes", dict(type=int, default=1048576)),),
                            "file_receipt", "emoji-save AgentArt --id 9007199254740993 --pack-version 4a437517bca781797c6eaff2306a1ea6",
                            effect="local_write", views=False),
    "emoji_pack": Operation("browse an emoji pack or search saved descriptions without transferring media", gallery,
                            PACK_PAGE + (("--limit", dict(type=int, default=24, help="items per page (1–48)")),),
                            "pack_page", "emoji-pack AgentArt", views=False),
    "emoji": Operation("save one custom emoji preview or original from a visible message", download_emoji,
                       ADDRESS + (("--id", dict(dest="emoji_id", required=True, help="ID from reactions")),
                                  ("--original", dict(action="store_true", help="original instead of static preview")),
                                  ("--max-bytes", dict(type=int, default=1048576, help="preview capped at 256 KiB, original 1 MiB"))),
                       "file_receipt", "emoji @example 42 --id 9007199254740993", effect="local_write", views=False),
    "media_preview": Operation("save a JPEG preview from thumbnails or selected frames", preview,
                               ADDRESS + (("--album", dict(action="store_true", help="number the visible album in one image")),
                                          ("--emojis", dict(action="store_true", help="one sheet of custom emoji and button icons; --allow-original for motion")),
                                          ("--layout", dict(action="store_true", help="local message and keyboard reconstruction with inline emoji (PangoCairo)")),
                                          ("--emoji-page", dict(type=int, help="with --emojis or --layout: 1-based page of six unique IDs")),
                                          ("--emoji-id", dict(help="with --frames: custom emoji ID on this message")),
                                          ("--frames", dict(type=int, help="2–6 timed samples of a video or sticker; needs --allow-original")),
                                          ("--allow-original", dict(action="store_true", help="permit original for frames or missing still thumbnail")),
                                          ("--max-bytes", dict(type=int, help="total input bytes (defaults to harness.preview_input_bytes)"))),
                               "preview", "media preview @example 42", effect="local_write", views=False),
    "media_info": Operation("inspect file metadata without downloading", media_operation,
                            ADDRESS, "media", "media-info @example 42", views=False),
    "download": Operation("download one verified file under the downloads root", media_operation,
                          ADDRESS + BUDGET + (("--file-name", dict(help="file name inside the download directory")),),
                          "file_receipt", "download @example 42", effect="local_write", views=False),
    "download_album": Operation("download the visible members of one album", media_operation, ADDRESS + BUDGET,
                                "album_receipt", "download-album @example 42", effect="local_write", views=False),
    "topics": Operation("list forum topics", browse_thread, CHAT + (("--query", dict(default="")),) + PAGE,
                        "topic[]", "topics @example"),
    "thread": Operation("read a forum topic", browse_thread, CHAT + (("topic_id", dict(type=int)),) + PAGE,
                        "message[]", "thread @example 7"),
    "replies": Operation("read discussion replies or the linked channel comments", browse_thread, ADDRESS + PAGE,
                         "message[]", "replies @example 42"),
    "probe_message": Operation("check visibility without assuming deletion", probe_message,
                               MESSAGE, "visibility", "probe-message @example 42", views=False),
    "search": Operation("search one chat via Telegram or match locally in recent history or near a hit", search_messages, SEARCH,
                        "message[]", "--view brief search @example report --media document"),
    "search_global": Operation("search messages across explicitly selected folders", search_messages,
                               (("query", {}), ("--scope", dict(choices=FOLDERS, required=True))) + MEDIA + SEARCH_PAGE,
                               "message[]", "search-global report --scope main"),
    "mentions": Operation("messages mentioning this account, not just unread ones", search_messages,
                          CHAT + TOPIC + SEARCH_PAGE, "message[]", "mentions @example"),
    "pinned": Operation("pinned messages in a chat", search_messages,
                        CHAT + TOPIC + SEARCH_PAGE, "message[]", "pinned @example"),
    "dialogs": Operation("list chats, including pins", list_dialogs, DIALOGS, "dialog[]",
                         "--view brief dialogs --folder all"),
    "unread": Operation("list chats with unread messages or an unread mark", list_dialogs, DIALOGS,
                        "dialog[]", "unread --folder archive"),
}


def add_parsers(sub, chat_id):
    for name, spec in OPERATIONS.items():
        parser = sub.add_parser(name.replace("_", "-"), help=spec.help, epilog="Example: tgharness --account work " + spec.example)
        for flag, options in spec.inputs:
            if flag in {"chat_id", "--chat", "--from-user"}:
                options = dict(options, type=chat_id)
            parser.add_argument(flag, **options)
        if name == "media_preview":
            group = sub.add_parser("media", help="preview media locally")
            child = group.add_subparsers(required=True).add_parser("preview", parents=[parser], add_help=False)
            child.set_defaults(command="media-preview")
