import re
from dataclasses import dataclass
from telegram import Message

# Matches Arabic/English/digits/underscore hashtags like #CS101 or #هياكل_بيانات
HASHTAG_RE = re.compile(r"#([\w\u0600-\u06FF]+)", re.UNICODE)

# Matches explicit subject/title lines (Arabic or English)
SUBJECT_LINE_RE = re.compile(
    r"^(?:المادة|الماده|مادة|ماده|المقرر|subject|course)\s*[:：\-]\s*(.+)$",
    re.IGNORECASE,
)
TITLE_LINE_RE = re.compile(
    r"^(?:العنوان|عنوان|المحاضرة|المحاضره|محاضرة|title|lecture)\s*[:：\-]\s*(.+)$",
    re.IGNORECASE,
)

# Generic hashtags to ignore when guessing the subject from hashtags
IGNORED_TAGS = {
    "lecture",
    "lectures",
    "pdf",
    "video",
    "audio",
    "slides",
    "slide",
    "notes",
    "note",
    "summary",
    "exam",
    "sheet",
    "lab",
    "section",
    "محاضرة",
    "محاضره",
    "محاضرات",
    "ملخص",
    "ملف",
    "فيديو",
    "سلايد",
    "سلايدات",
    "امتحان",
    "شيت",
    "معمل",
    "سكشن",
    "عملي",
    "نظري",
}

# Telegram message links:
# Private: https://t.me/c/1234567890/42
# Public:  https://t.me/channel_username/42
PRIVATE_LINK_RE = re.compile(r"^https?://t\.me/c/(\d+)/(\d+)(?:\?.*)?$", re.IGNORECASE)
PUBLIC_LINK_RE = re.compile(
    r"^https?://t\.me/([A-Za-z][A-Za-z0-9_]{3,})/(\d+)(?:\?.*)?$", re.IGNORECASE
)

RESOURCE_ICONS = {
    "pdf": "📄",
    "document": "📎",
    "video": "🎬",
    "audio": "🎧",
    "voice": "🎙️",
    "photo": "🖼️",
    "link": "🔗",
    "post": "📝",
}


@dataclass
class ParsedPost:
    subject: str | None
    title: str
    resource_type: str


@dataclass
class ParsedTelegramLink:
    channel_id: str
    message_id: int
    channel_username: str | None


def resource_icon(resource_type: str) -> str:
    return RESOURCE_ICONS.get(resource_type, "📝")


def detect_resource_type(message: Message) -> str:
    if message.document:
        mime = (message.document.mime_type or "").lower()
        name = (message.document.file_name or "").lower()
        if "pdf" in mime or name.endswith(".pdf"):
            return "pdf"
        return "document"
    if message.video:
        return "video"
    if message.audio:
        return "audio"
    if message.voice:
        return "voice"
    if message.photo:
        return "photo"
    return "post"


def _strip_extension(filename: str) -> str:
    cleaned = filename.replace("_", " ").strip()
    if "." in cleaned:
        stem, ext = cleaned.rsplit(".", 1)
        if 1 <= len(ext) <= 5 and stem.strip():
            return stem.strip()
    return cleaned


def suggest_title_from_message(message: Message) -> str:
    text = (message.caption or message.text or "").strip()
    if text:
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            title_match = TITLE_LINE_RE.match(line)
            if title_match:
                return _truncate(title_match.group(1).strip(), 120)
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if SUBJECT_LINE_RE.match(line):
                continue
            # Remove hashtags to see if meaningful text remains
            without_tags = HASHTAG_RE.sub("", line).strip(" -:|،,")
            if without_tags:
                return _truncate(without_tags, 120)

    if message.document and message.document.file_name:
        return _truncate(_strip_extension(message.document.file_name), 120)
    if message.video and message.video.file_name:
        return _truncate(_strip_extension(message.video.file_name), 120)
    if message.audio and message.audio.title:
        return _truncate(message.audio.title, 120)
    if message.audio and message.audio.file_name:
        return _truncate(_strip_extension(message.audio.file_name), 120)

    return f"محاضرة #{message.message_id}"


def parse_channel_post(message: Message) -> ParsedPost:
    text = (message.caption or message.text or "").strip()
    subject: str | None = None
    explicit_title: str | None = None

    if text:
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if subject is None:
                subj_match = SUBJECT_LINE_RE.match(line)
                if subj_match:
                    subject = subj_match.group(1).strip()
                    continue
            if explicit_title is None:
                title_match = TITLE_LINE_RE.match(line)
                if title_match:
                    explicit_title = title_match.group(1).strip()
                    continue

        if subject is None:
            for tag in HASHTAG_RE.findall(text):
                normalized_tag = tag.strip("_").lower()
                if not normalized_tag or normalized_tag in IGNORED_TAGS:
                    continue
                # Strip optional prefix like "مادة_" or "subject_"
                candidate = re.sub(
                    r"^(?:مادة|ماده|subject|course)_+", "", tag, flags=re.IGNORECASE
                )
                candidate = candidate.replace("_", " ").strip()
                if candidate:
                    subject = candidate
                    break

    title = explicit_title or suggest_title_from_message(message)
    resource_type = detect_resource_type(message)
    return ParsedPost(
        subject=_truncate(subject, 64) if subject else None,
        title=_truncate(title, 120),
        resource_type=resource_type,
    )


def parse_telegram_link(url: str) -> ParsedTelegramLink | None:
    clean = url.strip()
    priv = PRIVATE_LINK_RE.match(clean)
    if priv:
        raw_chat_id, msg_id = priv.groups()
        return ParsedTelegramLink(
            channel_id=f"-100{raw_chat_id}",
            message_id=int(msg_id),
            channel_username=None,
        )
    pub = PUBLIC_LINK_RE.match(clean)
    if pub:
        username, msg_id = pub.groups()
        return ParsedTelegramLink(
            channel_id=f"@{username.lower()}",
            message_id=int(msg_id),
            channel_username=username,
        )
    return None


def build_channel_post_url(
    channel_id: str | None,
    message_id: int | None,
    channel_username: str | None,
) -> str | None:
    if message_id is None:
        return None
    if channel_username:
        return f"https://t.me/{channel_username.lstrip('@')}/{message_id}"
    if channel_id and channel_id.startswith("-100"):
        internal_id = channel_id[4:]
        if internal_id.isdigit():
            return f"https://t.me/c/{internal_id}/{message_id}"
    return None


def _truncate(text: str, max_len: int) -> str:
    cleaned = " ".join(text.split()).strip()
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip() + "…"
