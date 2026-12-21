import html
import io
import logging
import math
from typing import Any

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MessageOriginChannel,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import config
from db import LectureDB
from parsers import (
    build_channel_post_url,
    detect_resource_type,
    parse_channel_post,
    parse_telegram_link,
    resource_icon,
    suggest_title_from_message,
)

logging.basicConfig(
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("lecture-bot")

PAGE_SIZE = 8
MAX_BUTTON_TEXT = 48

db = LectureDB(config.DB_PATH)


# ---------------- Helpers ----------------


def is_admin(user_id: int | None) -> bool:
    if user_id is None:
        return False
    return user_id in config.ADMIN_IDS


def is_allowed_channel(chat_id: int, username: str | None) -> bool:
    if not config.ALLOWED_CHANNELS:
        return True
    if str(chat_id).lower() in config.ALLOWED_CHANNELS:
        return True
    if username and f"@{username.lstrip('@').lower()}" in config.ALLOWED_CHANNELS:
        return True
    return False


def _coerce_chat_id(channel_id: str) -> int | str:
    raw = channel_id.strip()
    if raw.lstrip("-").isdigit():
        return int(raw)
    return raw


def _short(text: str, limit: int = MAX_BUTTON_TEXT) -> str:
    clean = " ".join(text.split()).strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _build_subjects_view() -> tuple[str, InlineKeyboardMarkup]:
    subjects = db.list_subjects_with_counts()
    if not subjects:
        text = (
            "📚 <b>أهلاً بك في بوت المحاضرات!</b>\n\n"
            "لا توجد مواد مضافة حالياً.\n"
            "إذا كنت أدمن القناة، استخدم /admin لمعرفة طريقة إضافة المواد والمحاضرات."
        )
        markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔄 تحديث", callback_data="home")]]
        )
        return text, markup

    total_lectures = sum(s["lecture_count"] for s in subjects)
    text = (
        "📚 <b>مكتبة المحاضرات الجامعية</b>\n"
        f"عدد المواد: <b>{len(subjects)}</b> | إجمالي المحاضرات: <b>{total_lectures}</b>\n\n"
        "اختر المادة لعرض محاضراتها:"
    )

    keyboard: list[list[InlineKeyboardButton]] = []
    for subj in subjects:
        label = f"📘 {_short(subj['name'], 38)} ({subj['lecture_count']})"
        keyboard.append(
            [InlineKeyboardButton(label, callback_data=f"subj:{subj['id']}:0")]
        )
    keyboard.append([InlineKeyboardButton("🔍 بحث في المحاضرات", callback_data="search_prompt")])
    return text, InlineKeyboardMarkup(keyboard)


def _build_subject_lectures_view(
    subject_id: int, page: int = 0
) -> tuple[str, InlineKeyboardMarkup] | None:
    subject = db.get_subject(subject_id)
    if not subject:
        return None

    total = db.count_lectures_by_subject(subject_id)
    total_pages = max(1, math.ceil(total / PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    offset = page * PAGE_SIZE
    lectures = db.list_lectures_by_subject(subject_id, limit=PAGE_SIZE, offset=offset)

    safe_name = html.escape(subject["name"])
    if not lectures:
        text = (
            f"📘 <b>{safe_name}</b>\n\n"
            "لا توجد محاضرات مضافة لهذه المادة بعد."
        )
        markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("🔙 رجوع للمواد", callback_data="home")]]
        )
        return text, markup

    text = (
        f"📘 <b>{safe_name}</b>\n"
        f"إجمالي المحاضرات: <b>{total}</b>"
    )
    if total_pages > 1:
        text += f" | صفحة <b>{page + 1}/{total_pages}</b>"
    text += "\n\nاختر المحاضرة لتحميلها:"

    keyboard: list[list[InlineKeyboardButton]] = []
    for idx, lec in enumerate(lectures, start=offset + 1):
        icon = resource_icon(lec["resource_type"])
        label = f"{icon} {idx}. {_short(lec['title'], 38)}"
        keyboard.append(
            [InlineKeyboardButton(label, callback_data=f"lec:{lec['id']}")]
        )

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 0:
            nav_row.append(
                InlineKeyboardButton("➡️ السابق", callback_data=f"subj:{subject_id}:{page - 1}")
            )
        nav_row.append(
            InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop")
        )
        if page < total_pages - 1:
            nav_row.append(
                InlineKeyboardButton("التالي ⬅️", callback_data=f"subj:{subject_id}:{page + 1}")
            )
        keyboard.append(nav_row)

    keyboard.append([InlineKeyboardButton("🔙 رجوع للمواد", callback_data="home")])
    return text, InlineKeyboardMarkup(keyboard)


def _build_forward_subject_keyboard(suggested_subject: str | None = None) -> InlineKeyboardMarkup:
    subjects = db.list_subjects_with_counts()
    rows: list[list[InlineKeyboardButton]] = []

    if suggested_subject:
        existing = db.find_subject_by_name(suggested_subject)
        if not existing:
            rows.append(
                [
                    InlineKeyboardButton(
                        f"✨ إنشاء وإضافة في: {_short(suggested_subject, 28)}",
                        callback_data="fw_suggested",
                    )
                ]
            )

    for subj in subjects:
        rows.append(
            [
                InlineKeyboardButton(
                    f"📘 {_short(subj['name'], 38)} ({subj['lecture_count']})",
                    callback_data=f"fw_sub:{subj['id']}",
                )
            ]
        )

    rows.append([InlineKeyboardButton("➕ مادة جديدة", callback_data="fw_new_sub")])
    rows.append([InlineKeyboardButton("❌ إلغاء", callback_data="fw_cancel")])
    return InlineKeyboardMarkup(rows)


async def _send_chunks(update: Update, text: str, parse_mode: str | None = ParseMode.HTML) -> None:
    if not update.effective_message:
        return
    max_len = 3800
    lines = text.splitlines(keepends=True)
    chunk = ""
    for line in lines:
        if len(chunk) + len(line) > max_len and chunk:
            await update.effective_message.reply_text(chunk, parse_mode=parse_mode)
            chunk = line
        else:
            chunk += line
    if chunk:
        await update.effective_message.reply_text(chunk, parse_mode=parse_mode)


async def _deliver_lecture(
    chat_id: int, lecture: dict[str, Any], context: ContextTypes.DEFAULT_TYPE
) -> None:
    safe_subject = html.escape(lecture["subject_name"])
    safe_title = html.escape(lecture["title"])
    icon = resource_icon(lecture["resource_type"])
    post_url = build_channel_post_url(
        lecture.get("channel_id"),
        lecture.get("message_id"),
        lecture.get("channel_username"),
    )

    buttons: list[list[InlineKeyboardButton]] = []
    if post_url:
        buttons.append([InlineKeyboardButton("🔗 فتح في القناة", url=post_url)])
    elif lecture.get("external_url"):
        buttons.append([InlineKeyboardButton("🔗 فتح رابط المحاضرة", url=lecture["external_url"])])
    buttons.append(
        [
            InlineKeyboardButton(
                f"🔙 محاضرات {_short(lecture['subject_name'], 28)}",
                callback_data=f"subj:{lecture['subject_id']}:0",
            )
        ]
    )
    markup = InlineKeyboardMarkup(buttons)

    extra_files = db.list_lecture_files(lecture["id"])
    all_items: list[dict[str, Any]] = []
    if lecture.get("channel_id") and lecture.get("message_id") is not None:
        all_items.append(
            {
                "channel_id": lecture["channel_id"],
                "message_id": lecture["message_id"],
                "channel_username": lecture.get("channel_username"),
                "label": None,
            }
        )
    all_items.extend(extra_files)

    if all_items:
        sent_any = False
        for idx, item in enumerate(all_items):
            is_last = idx == len(all_items) - 1
            item_markup = markup if is_last else None
            from_chat = _coerce_chat_id(item["channel_id"])
            msg_id = int(item["message_id"])
            try:
                await context.bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=from_chat,
                    message_id=msg_id,
                    reply_markup=item_markup,
                )
                sent_any = True
            except BadRequest as exc:
                logger.warning(
                    "copy_message failed for lecture %s (%s/%s): %s",
                    lecture["id"],
                    from_chat,
                    msg_id,
                    exc,
                )
                try:
                    await context.bot.forward_message(
                        chat_id=chat_id,
                        from_chat_id=from_chat,
                        message_id=msg_id,
                    )
                    sent_any = True
                    if is_last:
                        await context.bot.send_message(
                            chat_id=chat_id,
                            text=f"{icon} <b>{safe_title}</b>\n📘 المادة: {safe_subject}",
                            parse_mode=ParseMode.HTML,
                            reply_markup=markup,
                        )
                except TelegramError as fwd_exc:
                    logger.warning("forward_message fallback failed: %s", fwd_exc)
                    if is_last:
                        error_text = (
                            f"⚠️ تعذّر إرسال أحد ملفات المحاضرة <b>{safe_title}</b>.\n"
                            "قد تكون الرسالة حُذفت من القناة أو أن البوت لا يملك صلاحية الوصول إليها."
                        )
                        await context.bot.send_message(
                            chat_id=chat_id,
                            text=error_text,
                            parse_mode=ParseMode.HTML,
                            reply_markup=markup,
                        )
            except Forbidden as exc:
                logger.warning("Forbidden copying lecture %s: %s", lecture["id"], exc)
                if is_last:
                    await context.bot.send_message(
                        chat_id=chat_id,
                        text=(
                            "⚠️ لا أملك صلاحية قراءة هذه الرسالة من القناة.\n"
                            "تأكد أن البوت مضاف كـ <b>Admin</b> في القناة."
                        ),
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                    )
        if sent_any:
            return
        return

    # External link only
    if lecture.get("external_url"):
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"{icon} <b>{safe_title}</b>\n📘 المادة: {safe_subject}",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
    else:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"⚠️ المحاضرة <b>{safe_title}</b> لا تحتوي على ملف أو رابط مرتبط.",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )


def _clear_pending_states(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in (
        "awaiting_search",
        "pending_forward",
        "awaiting_new_subject_for_forward",
    ):
        context.user_data.pop(key, None)


# ---------------- Student Commands ----------------


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    _clear_pending_states(context)
    text, markup = _build_subjects_view()
    await update.effective_message.reply_text(
        text, parse_mode=ParseMode.HTML, reply_markup=markup
    )


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    text = (
        "📖 <b>طريقة استخدام البوت</b>\n\n"
        "• /start أو /subjects — عرض جميع المواد\n"
        "• /search <i>كلمة البحث</i> — البحث عن محاضرة بالاسم أو المادة\n"
        "• /cancel — إلغاء أي عملية حالية\n"
    )
    if is_admin(update.effective_user.id if update.effective_user else None):
        text += "\n🔐 أنت أدمن — استخدم /admin لعرض لوحة وأوامر الإدارة."
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def search_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_message:
        return
    query = " ".join(context.args).strip()
    if not query:
        context.user_data["awaiting_search"] = True
        await update.effective_message.reply_text(
            "🔍 أرسل كلمة البحث (اسم المحاضرة أو المادة).\n"
            "أو أرسل /cancel للإلغاء."
        )
        return
    await _run_search(update, query)


async def _run_search(update: Update, query: str) -> None:
    if not update.effective_message:
        return
    results = db.search_lectures(query, limit=20)
    safe_query = html.escape(query)
    if not results:
        markup = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("🔍 بحث آخر", callback_data="search_prompt")],
                [InlineKeyboardButton("🔙 كل المواد", callback_data="home")],
            ]
        )
        await update.effective_message.reply_text(
            f"لا توجد نتائج مطابقة لـ <b>{safe_query}</b>.",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
        return

    rows: list[list[InlineKeyboardButton]] = []
    for lec in results:
        icon = resource_icon(lec["resource_type"])
        label = f"{icon} {_short(lec['title'], 28)} · {_short(lec['subject_name'], 14)}"
        rows.append([InlineKeyboardButton(label, callback_data=f"lec:{lec['id']}")])
    rows.append([InlineKeyboardButton("🔙 كل المواد", callback_data="home")])

    await update.effective_message.reply_text(
        f"🔍 نتائج البحث عن <b>{safe_query}</b> ({len(results)}):",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def cancel_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _clear_pending_states(context)
    if update.effective_message:
        await update.effective_message.reply_text("✅ تم إلغاء العملية الحالية.")


# ---------------- Admin Commands ----------------


def _require_admin_message(update: Update) -> bool:
    user = update.effective_user
    return is_admin(user.id if user else None)


async def _deny_non_admin(update: Update) -> None:
    if update.effective_message:
        await update.effective_message.reply_text("⛔ هذا الأمر مخصص للأدمن فقط.")


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    stats = db.get_stats()
    channels_info = (
        ", ".join(sorted(config.ALLOWED_CHANNELS))
        if config.ALLOWED_CHANNELS
        else "أي قناة يكون البوت فيها Admin"
    )
    text = (
        "🛠 <b>لوحة تحكم الأدمن</b>\n\n"
        f"📘 المواد: <b>{stats['subjects']}</b> | 📄 المحاضرات: <b>{stats['lectures']}</b>\n"
        f"📢 القنوات المسموحة: <code>{html.escape(channels_info)}</code>\n\n"
        "<b>أسهل طريقة لإضافة المحاضرات القديمة:</b>\n"
        "فقط اعمل <b>Forward</b> لأي رسالة من القناة هنا في الخاص، وسيطلب منك البوت اختيار المادة!\n\n"
        "<b>الإضافة التلقائية للمحاضرات الجديدة:</b>\n"
        "انشر في القناة مع هاشتاج المادة، مثال:\n"
        "<code>#هياكل_البيانات\nالمحاضرة 3 - Linked Lists</code>\n"
        "أو:\n"
        "<code>المادة: هياكل البيانات\nالعنوان: Linked Lists</code>\n\n"
        "<b>الأوامر المتاحة:</b>\n"
        "• /addsubject <code>اسم المادة</code>\n"
        "• /renamesubject <code>القديم | الجديد</code>\n"
        "• /deletesubject <code>اسم المادة</code>\n"
        "• /linklecture <code>المادة | العنوان | الرابط</code>\n"
        "• /renamelecture <code>ID | العنوان الجديد</code>\n"
        "• /movelecture <code>ID | المادة الجديدة</code>\n"
        "• /deletelecture <code>ID</code>\n"
        "• /listall — عرض كل المواد والمحاضرات مع الـ ID\n"
        "• /export — تصدير نسخة احتياطية JSON\n"
        "• /channelid — معرفة معرف القناة\n"
    )
    if update.effective_message:
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def channel_id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    if update.effective_message:
        await update.effective_message.reply_text(
            "📌 لمعرفة <b>Channel ID</b>:\n"
            "اعمل <b>Forward</b> لأي رسالة من قناتك هنا في الشات الخاص مع البوت، "
            "وسأعرض لك الـ Channel ID مباشرة!",
            parse_mode=ParseMode.HTML,
        )


async def add_subject_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    name = " ".join(context.args).strip()
    if not name:
        await update.effective_message.reply_text(
            "الاستخدام:\n<code>/addsubject هياكل البيانات</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    subject, created = db.add_subject(name)
    safe = html.escape(subject["name"])
    if created:
        await update.effective_message.reply_text(
            f"✅ تمت إضافة المادة: <b>{safe}</b>", parse_mode=ParseMode.HTML
        )
    else:
        await update.effective_message.reply_text(
            f"ℹ️ المادة <b>{safe}</b> موجودة بالفعل.", parse_mode=ParseMode.HTML
        )


async def rename_subject_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    raw = " ".join(context.args).strip()
    if "|" not in raw:
        await update.effective_message.reply_text(
            "الاستخدام:\n<code>/renamesubject الاسم القديم | الاسم الجديد</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    old_name, new_name = [part.strip() for part in raw.split("|", 1)]
    subject = db.find_subject_by_name(old_name)
    if not subject:
        await update.effective_message.reply_text(
            f"❌ لم أجد مادة باسم: <b>{html.escape(old_name)}</b>",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        updated = db.rename_subject(subject["id"], new_name)
    except ValueError as exc:
        await update.effective_message.reply_text(f"❌ {exc}")
        return
    await update.effective_message.reply_text(
        f"✅ تم تغيير اسم المادة من <b>{html.escape(old_name)}</b> إلى <b>{html.escape(updated['name'])}</b>.",
        parse_mode=ParseMode.HTML,
    )


async def delete_subject_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    name = " ".join(context.args).strip()
    if not name:
        await update.effective_message.reply_text(
            "الاستخدام:\n<code>/deletesubject اسم المادة</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    subject = db.find_subject_by_name(name)
    if not subject:
        await update.effective_message.reply_text(
            f"❌ لم أجد مادة باسم: <b>{html.escape(name)}</b>",
            parse_mode=ParseMode.HTML,
        )
        return
    count = db.count_lectures_by_subject(subject["id"])
    markup = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🗑️ نعم، احذف المادة ومحاضراتها",
                    callback_data=f"del_sub_ok:{subject['id']}",
                )
            ],
            [InlineKeyboardButton("إلغاء", callback_data="del_sub_no")],
        ]
    )
    await update.effective_message.reply_text(
        f"⚠️ هل أنت متأكد من حذف مادة <b>{html.escape(subject['name'])}</b> "
        f"وعدد <b>{count}</b> محاضرة مرتبطة بها؟",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


async def link_lecture_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    raw = " ".join(context.args).strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 3 or not all(parts[:3]):
        await update.effective_message.reply_text(
            "الاستخدام:\n"
            "<code>/linklecture اسم المادة | عنوان المحاضرة | رابط التسجيل | رابط PDF 1 | رابط PDF 2 ...</code>\n\n"
            "روابط الـ PDF اختيارية، وتقدر تضيف أكتر من واحد.\n\n"
            "مثال:\n"
            "<code>/linklecture هياكل البيانات | المحاضرة 1 | https://t.me/my_channel/15 | https://t.me/my_channel/16</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    subject_name, title, url = parts[0], parts[1], parts[2]
    pdf_urls = [p for p in parts[3:] if p]
    subject, _ = db.get_or_create_subject(subject_name)
    tg_link = parse_telegram_link(url)

    if tg_link:
        lecture, created = db.add_lecture(
            subject_id=subject["id"],
            title=title,
            channel_id=tg_link.channel_id,
            message_id=tg_link.message_id,
            channel_username=tg_link.channel_username,
            resource_type="post",
        )
    elif url.startswith(("http://", "https://")):
        lecture, created = db.add_lecture(
            subject_id=subject["id"],
            title=title,
            resource_type="link",
            external_url=url,
        )
    else:
        await update.effective_message.reply_text(
            "❌ الرابط غير صالح. استخدم رابط رسالة تليجرام (https://t.me/...) أو رابط http/https."
        )
        return

    # Attach extra PDF/files to this lecture
    files_added = 0
    files_skipped = 0
    files_bad: list[str] = []
    for pdf_url in pdf_urls:
        pdf_link = parse_telegram_link(pdf_url)
        if not pdf_link:
            files_bad.append(pdf_url)
            continue
        _, file_created = db.add_lecture_file(
            lecture_id=lecture["id"],
            channel_id=pdf_link.channel_id,
            message_id=pdf_link.message_id,
            channel_username=pdf_link.channel_username,
            resource_type="pdf",
        )
        if file_created:
            files_added += 1
        else:
            files_skipped += 1

    safe_subj = html.escape(lecture["subject_name"])
    safe_title = html.escape(lecture["title"])
    files_line = ""
    if pdf_urls:
        files_line = f"\n📎 ملفات PDF مضافة: <b>{files_added}</b>"
        if files_skipped:
            files_line += f" (مكررة: {files_skipped})"
        if files_bad:
            files_line += f"\n⚠️ روابط غير صالحة: {len(files_bad)}"

    if created:
        await update.effective_message.reply_text(
            f"✅ تمت إضافة المحاضرة!\n"
            f"ID: <code>{lecture['id']}</code>\n"
            f"📘 المادة: <b>{safe_subj}</b>\n"
            f"📄 العنوان: <b>{safe_title}</b>"
            f"{files_line}",
            parse_mode=ParseMode.HTML,
        )
    else:
        await update.effective_message.reply_text(
            f"ℹ️ هذه المحاضرة مضافة مسبقاً:\n"
            f"ID: <code>{lecture['id']}</code> | {safe_subj} — {safe_title}"
            f"{files_line}",
            parse_mode=ParseMode.HTML,
        )


async def rename_lecture_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    raw = " ".join(context.args).strip()
    if "|" not in raw:
        await update.effective_message.reply_text(
            "الاستخدام:\n<code>/renamelecture ID | العنوان الجديد</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    lec_id_str, new_title = [p.strip() for p in raw.split("|", 1)]
    if not lec_id_str.isdigit():
        await update.effective_message.reply_text("❌ الـ ID يجب أن يكون رقماً.")
        return
    updated = db.rename_lecture(int(lec_id_str), new_title)
    if not updated:
        await update.effective_message.reply_text(f"❌ لا توجد محاضرة بالرقم {lec_id_str}.")
        return
    await update.effective_message.reply_text(
        f"✅ تم تعديل عنوان المحاضرة #{updated['id']} إلى: <b>{html.escape(updated['title'])}</b>",
        parse_mode=ParseMode.HTML,
    )


async def move_lecture_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    raw = " ".join(context.args).strip()
    if "|" not in raw:
        await update.effective_message.reply_text(
            "الاستخدام:\n<code>/movelecture ID | اسم المادة الجديدة</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    lec_id_str, target_subject_name = [p.strip() for p in raw.split("|", 1)]
    if not lec_id_str.isdigit():
        await update.effective_message.reply_text("❌ الـ ID يجب أن يكون رقماً.")
        return
    lec = db.get_lecture(int(lec_id_str))
    if not lec:
        await update.effective_message.reply_text(f"❌ لا توجد محاضرة بالرقم {lec_id_str}.")
        return
    target_subject, _ = db.get_or_create_subject(target_subject_name)
    updated = db.move_lecture(lec["id"], target_subject["id"])
    await update.effective_message.reply_text(
        f"✅ تم نقل <b>{html.escape(updated['title'])}</b> إلى مادة <b>{html.escape(updated['subject_name'])}</b>.",
        parse_mode=ParseMode.HTML,
    )


async def delete_lecture_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text(
            "الاستخدام:\n<code>/deletelecture ID</code>\n(اعرف الـ ID من /listall)",
            parse_mode=ParseMode.HTML,
        )
        return
    lec_id = int(context.args[0])
    if db.delete_lecture(lec_id):
        await update.effective_message.reply_text(f"🗑️ تم حذف المحاضرة رقم <code>{lec_id}</code>.", parse_mode=ParseMode.HTML)
    else:
        await update.effective_message.reply_text(f"❌ لا توجد محاضرة برقم <code>{lec_id}</code>.", parse_mode=ParseMode.HTML)


async def list_all_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    subjects = db.list_subjects_with_counts()
    if not subjects:
        await update.effective_message.reply_text("لا توجد مواد حالياً.")
        return
    all_lectures = db.list_all_lectures()
    grouped: dict[int, list[dict[str, Any]]] = {}
    for lec in all_lectures:
        grouped.setdefault(lec["subject_id"], []).append(lec)

    lines: list[str] = ["📋 <b>قائمة كل المواد والمحاضرات</b>\n"]
    for subj in subjects:
        lines.append(f"\n📘 <b>{html.escape(subj['name'])}</b> ({subj['lecture_count']})")
        lecs = grouped.get(subj["id"], [])
        if not lecs:
            lines.append("  — لا توجد محاضرات")
        for lec in lecs:
            icon = resource_icon(lec["resource_type"])
            lines.append(
                f"  • <code>#{lec['id']}</code> {icon} {html.escape(lec['title'])}"
            )
    await _send_chunks(update, "\n".join(lines), parse_mode=ParseMode.HTML)


async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    data = db.export_json().encode("utf-8")
    bio = io.BytesIO(data)
    bio.name = "lectures_backup.json"
    await update.effective_message.reply_document(
        document=bio,
        caption="💾 نسخة احتياطية من قاعدة بيانات المواد والمحاضرات.",
    )


# ---------------- Channel Auto-Indexing ----------------


async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    post = update.channel_post
    if not post or not post.chat:
        return
    if not is_allowed_channel(post.chat.id, post.chat.username):
        logger.info("Ignoring post from unlisted channel %s (%s)", post.chat.id, post.chat.username)
        return

    parsed = parse_channel_post(post)
    if not parsed.subject:
        return

    subject, subj_created = db.get_or_create_subject(parsed.subject)
    lecture, lec_created = db.add_lecture(
        subject_id=subject["id"],
        title=parsed.title,
        channel_id=post.chat.id,
        message_id=post.message_id,
        channel_username=post.chat.username,
        resource_type=parsed.resource_type,
    )
    if not lec_created:
        return

    logger.info(
        "Auto-indexed lecture #%s: [%s] %s (channel=%s msg=%s)",
        lecture["id"],
        subject["name"],
        lecture["title"],
        post.chat.id,
        post.message_id,
    )

    if config.NOTIFY_ADMINS:
        extra = " (مادة جديدة ✨)" if subj_created else ""
        msg = (
            "📥 <b>تمت فهرسة محاضرة جديدة تلقائياً</b>\n"
            f"ID: <code>{lecture['id']}</code>\n"
            f"📘 المادة: <b>{html.escape(subject['name'])}</b>{extra}\n"
            f"📄 العنوان: <b>{html.escape(lecture['title'])}</b>\n"
            f"📢 Channel ID: <code>{post.chat.id}</code>"
        )
        for admin_id in config.ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id, text=msg, parse_mode=ParseMode.HTML
                )
            except TelegramError as exc:
                logger.warning("Could not notify admin %s: %s", admin_id, exc)


async def handle_edited_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    post = update.edited_channel_post
    if not post or not post.chat:
        return
    if not is_allowed_channel(post.chat.id, post.chat.username):
        return

    existing = db.find_lecture_by_source(post.chat.id, post.message_id)
    parsed = parse_channel_post(post)
    if not parsed.subject:
        return

    subject, _ = db.get_or_create_subject(parsed.subject)
    if existing:
        db.update_lecture_from_source(
            lecture_id=existing["id"],
            subject_id=subject["id"],
            title=parsed.title,
            channel_username=post.chat.username,
            resource_type=parsed.resource_type,
        )
        logger.info("Updated indexed lecture #%s from edited channel post.", existing["id"])
    else:
        db.add_lecture(
            subject_id=subject["id"],
            title=parsed.title,
            channel_id=post.chat.id,
            message_id=post.message_id,
            channel_username=post.chat.username,
            resource_type=parsed.resource_type,
        )
        logger.info("Indexed previously untagged edited post %s/%s.", post.chat.id, post.message_id)


# ---------------- Private Messages (Forwarding + Prompts) ----------------


async def handle_forwarded_channel_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    message = update.effective_message
    if not message or not _require_admin_message(update):
        return

    origin = message.forward_origin
    if not isinstance(origin, MessageOriginChannel):
        await message.reply_text(
            "ℹ️ لإضافة محاضرة، اعمل <b>Forward</b> لرسالة من <b>قناة</b> (وليس محادثة شخصية أو مجموعة).",
            parse_mode=ParseMode.HTML,
        )
        return

    chat = origin.chat
    msg_id = origin.message_id
    parsed = parse_channel_post(message)
    title = parsed.title or suggest_title_from_message(message)
    res_type = detect_resource_type(message)

    existing = db.find_lecture_by_source(chat.id, msg_id)
    if existing:
        await message.reply_text(
            "ℹ️ هذه المحاضرة مضافة بالفعل!\n"
            f"ID: <code>{existing['id']}</code>\n"
            f"📘 المادة: <b>{html.escape(existing['subject_name'])}</b>\n"
            f"📄 العنوان: <b>{html.escape(existing['title'])}</b>\n\n"
            f"لنقلها لمادة أخرى: <code>/movelecture {existing['id']} | اسم المادة</code>\n"
            f"لتغيير عنوانها: <code>/renamelecture {existing['id']} | العنوان الجديد</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    context.user_data["pending_forward"] = {
        "channel_id": str(chat.id),
        "channel_username": chat.username,
        "message_id": msg_id,
        "title": title,
        "resource_type": res_type,
        "suggested_subject": parsed.subject,
    }
    context.user_data.pop("awaiting_new_subject_for_forward", None)

    safe_title = html.escape(title)
    safe_chan = html.escape(chat.title or str(chat.id))
    info_lines = [
        "📥 <b>تم التقاط محاضرة من القناة</b>",
        f"📢 القناة: <b>{safe_chan}</b> (<code>{chat.id}</code>)",
        f"{resource_icon(res_type)} العنوان المقترح: <b>{safe_title}</b>",
    ]
    if parsed.subject:
        info_lines.append(f"🏷️ المادة المكتشفة: <b>{html.escape(parsed.subject)}</b>")
    info_lines.append("\nاختر المادة التي تريد إضافة المحاضرة إليها:")

    await message.reply_text(
        "\n".join(info_lines),
        parse_mode=ParseMode.HTML,
        reply_markup=_build_forward_subject_keyboard(parsed.subject),
    )


async def handle_private_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if not message or not message.text:
        return
    text = message.text.strip()
    if not text:
        return

    # 1) Pending new subject name for a forwarded lecture (admin)
    if context.user_data.get("awaiting_new_subject_for_forward"):
        if not _require_admin_message(update):
            _clear_pending_states(context)
            return
        pending = context.user_data.get("pending_forward")
        if not pending:
            _clear_pending_states(context)
            await message.reply_text("انتهت العملية السابقة. اعمل Forward للرسالة مرة أخرى.")
            return
        subject, _ = db.get_or_create_subject(text)
        lecture, created = db.add_lecture(
            subject_id=subject["id"],
            title=pending["title"],
            channel_id=pending["channel_id"],
            message_id=pending["message_id"],
            channel_username=pending["channel_username"],
            resource_type=pending["resource_type"],
        )
        _clear_pending_states(context)
        verb = "تمت الإضافة" if created else "موجودة مسبقاً"
        await message.reply_text(
            f"✅ {verb}!\n"
            f"ID: <code>{lecture['id']}</code>\n"
            f"📘 المادة: <b>{html.escape(subject['name'])}</b>\n"
            f"📄 العنوان: <b>{html.escape(lecture['title'])}</b>",
            parse_mode=ParseMode.HTML,
        )
        return

    # 2) Pending search prompt (any user)
    if context.user_data.get("awaiting_search"):
        context.user_data.pop("awaiting_search", None)
        await _run_search(update, text)
        return

    # 3) Plain text fallback -> helpful shortcut
    if text:
        await message.reply_text(
            "استخدم /start لتصفح المواد، أو /search للبحث عن محاضرة."
        )


# ---------------- Callback Queries ----------------


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    data = query.data

    if data == "noop":
        await query.answer()
        return

    if data == "home":
        await query.answer()
        _clear_pending_states(context)
        text, markup = _build_subjects_view()
        try:
            await query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=markup
            )
        except BadRequest:
            if query.message:
                await query.message.reply_text(
                    text, parse_mode=ParseMode.HTML, reply_markup=markup
                )
        return

    if data == "search_prompt":
        await query.answer()
        context.user_data["awaiting_search"] = True
        if query.message:
            await query.message.reply_text(
                "🔍 أرسل كلمة البحث (اسم المحاضرة أو المادة).\n"
                "أو أرسل /cancel للإلغاء."
            )
        return

    if data.startswith("subj:"):
        await query.answer()
        parts = data.split(":")
        subject_id = int(parts[1])
        page = int(parts[2]) if len(parts) > 2 else 0
        view = _build_subject_lectures_view(subject_id, page)
        if not view:
            await query.edit_message_text("❌ هذه المادة لم تعد موجودة.")
            return
        text, markup = view
        try:
            await query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=markup
            )
        except BadRequest:
            pass
        return

    if data.startswith("lec:"):
        await query.answer("جاري إرسال المحاضرة...")
        lec_id = int(data.split(":", 1)[1])
        lecture = db.get_lecture(lec_id)
        if not lecture:
            if query.message:
                await query.message.reply_text("❌ هذه المحاضرة لم تعد موجودة.")
            return
        if query.message:
            await _deliver_lecture(query.message.chat_id, lecture, context)
        return

    # --- Admin callbacks ---
    if data.startswith(("fw_", "del_sub_")):
        if not is_admin(query.from_user.id if query.from_user else None):
            await query.answer("⛔ للأدمن فقط", show_alert=True)
            return

    if data == "fw_cancel":
        await query.answer("تم الإلغاء")
        _clear_pending_states(context)
        await query.edit_message_text("❌ تم إلغاء إضافة المحاضرة.")
        return

    if data == "fw_new_sub":
        await query.answer()
        if not context.user_data.get("pending_forward"):
            await query.edit_message_text("⚠️ انتهت العملية. اعمل Forward للرسالة مرة أخرى.")
            return
        context.user_data["awaiting_new_subject_for_forward"] = True
        await query.edit_message_text(
            "✏️ أرسل الآن <b>اسم المادة الجديدة</b> (أو /cancel للإلغاء):",
            parse_mode=ParseMode.HTML,
        )
        return

    if data == "fw_suggested" or data.startswith("fw_sub:"):
        pending = context.user_data.get("pending_forward")
        if not pending:
            await query.answer("انتهت العملية", show_alert=True)
            await query.edit_message_text("⚠️ انتهت العملية. اعمل Forward للرسالة مرة أخرى.")
            return

        if data == "fw_suggested":
            suggested_name = pending.get("suggested_subject")
            if not suggested_name:
                await query.answer("لا يوجد اسم مقترح", show_alert=True)
                return
            subject, _ = db.get_or_create_subject(suggested_name)
        else:
            subject_id = int(data.split(":", 1)[1])
            subject = db.get_subject(subject_id)
            if not subject:
                await query.answer("المادة غير موجودة", show_alert=True)
                return

        lecture, created = db.add_lecture(
            subject_id=subject["id"],
            title=pending["title"],
            channel_id=pending["channel_id"],
            message_id=pending["message_id"],
            channel_username=pending["channel_username"],
            resource_type=pending["resource_type"],
        )
        _clear_pending_states(context)
        await query.answer("تم الحفظ ✅")
        verb = "تمت إضافة المحاضرة بنجاح!" if created else "هذه المحاضرة مضافة مسبقاً."
        await query.edit_message_text(
            f"✅ <b>{verb}</b>\n"
            f"ID: <code>{lecture['id']}</code>\n"
            f"📘 المادة: <b>{html.escape(subject['name'])}</b>\n"
            f"📄 العنوان: <b>{html.escape(lecture['title'])}</b>",
            parse_mode=ParseMode.HTML,
        )
        return

    if data == "del_sub_no":
        await query.answer("تم الإلغاء")
        await query.edit_message_text("✅ تم إلغاء الحذف.")
        return

    if data.startswith("del_sub_ok:"):
        subject_id = int(data.split(":", 1)[1])
        subj = db.get_subject(subject_id)
        if subj and db.delete_subject(subject_id):
            await query.answer("تم الحذف")
            await query.edit_message_text(
                f"🗑️ تم حذف مادة <b>{html.escape(subj['name'])}</b> وجميع محاضراتها.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await query.answer("المادة غير موجودة", show_alert=True)
            await query.edit_message_text("❌ المادة غير موجودة بالفعل.")
        return


# ---------------- Error & Startup ----------------


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled exception while handling update %s", update, exc_info=context.error)


async def post_init(application: Application) -> None:
    commands = [
        BotCommand("start", "عرض جميع المواد"),
        BotCommand("subjects", "قائمة المواد"),
        BotCommand("search", "بحث في المحاضرات"),
        BotCommand("help", "طريقة الاستخدام"),
        BotCommand("admin", "لوحة تحكم الأدمن"),
    ]
    await application.bot.set_my_commands(commands)
    me = await application.bot.get_me()
    logger.info("Bot started successfully as @%s (id=%s)", me.username, me.id)

# ===== Sections (ترم الأطفال / الكريتيكال / ترم النساء) =====
SECTIONS = [
    ("peds", "👶 ترم الأطفال"),
    ("critical", "🚑 الكريتيكال"),
    ("women", "🤰 ترم النساء"),
    ("mgmt", "📊 مبادئ إدارة"),
]


def _subject_section_keys(name: str) -> set[str]:
    n = name.lower()
    keys: set[str] = set()
    if "pediatric" in n or "developmental psychology" in n or "community health" in n:
        keys.add("peds")
    if "critical" in n:
        keys.add("critical")
    if "community health" in n:
        keys.add("women")
    if not keys  and "management" not in n:
        keys.add("women")
    if "management" in n: 
        keys.add("mgmt")
    return keys


_orig_build_subjects_view = _build_subjects_view


def _build_subjects_view() -> tuple[str, InlineKeyboardMarkup]:
    subjects = db.list_subjects_with_counts()
    if not subjects:
        return _orig_build_subjects_view()
    total_lectures = sum(s["lecture_count"] for s in subjects)
    text = (
        "📚 <b>مكتبة المحاضرات الجامعية</b>\n"
        f"عدد المواد: <b>{len(subjects)}</b> | إجمالي المحاضرات: <b>{total_lectures}</b>\n\n"
        "اختر القسم:"
    )
    keyboard: list[list[InlineKeyboardButton]] = []
    for key, label in SECTIONS:
        n = sum(1 for sj in subjects if key in _subject_section_keys(sj["name"]))
        keyboard.append([InlineKeyboardButton(f"{label} ({n})", callback_data=f"sec:{key}")])
    keyboard.append([InlineKeyboardButton("🔍 بحث في المحاضرات", callback_data="search_prompt")])
    return text, InlineKeyboardMarkup(keyboard)


def _build_section_view(key: str) -> tuple[str, InlineKeyboardMarkup] | None:
    label = dict(SECTIONS).get(key)
    if not label:
        return None
    subjects = [
        sj for sj in db.list_subjects_with_counts()
        if key in _subject_section_keys(sj["name"])
    ]
    text = f"<b>{label}</b>\n\nاختر المادة لعرض محاضراتها:"
    keyboard: list[list[InlineKeyboardButton]] = []
    for subj in subjects:
        btn = f"📘 {_short(subj['name'], 38)} ({subj['lecture_count']})"
        keyboard.append([InlineKeyboardButton(btn, callback_data=f"subj:{subj['id']}:0")])
    keyboard.append([InlineKeyboardButton("🔙 رجوع للأقسام", callback_data="home")])
    return text, InlineKeyboardMarkup(keyboard)


_orig_handle_callback = handle_callback


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query and query.data and query.data.startswith("sec:"):
        await query.answer()
        view = _build_section_view(query.data.split(":", 1)[1])
        if view:
            text, markup = view
            try:
                await query.edit_message_text(
                    text, parse_mode=ParseMode.HTML, reply_markup=markup
                )
            except BadRequest:
                pass
        return
    await _orig_handle_callback(update, context)

async def bulk_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _require_admin_message(update):
        await _deny_non_admin(update)
        return
    text = update.effective_message.text or ""
    lines = [l.strip() for l in text.split("\n") if l.strip()]
    first = lines[0].split(None, 1)
    if len(first) < 2 or len(lines) < 2:
        await update.effective_message.reply_text(
            "الاستخدام:\n/bulk اسم المادة\nعنوان | لينك المحاضرة | لينك PDF\nعنوان | لينك المحاضرة"
        )
        return
    subject, _ = db.get_or_create_subject(first[1].strip())
    added = 0
    skipped = 0
    bad: list[str] = []
    for line in lines[1:]:
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            bad.append(line)
            continue
        tg = parse_telegram_link(parts[1])
        if not tg:
            bad.append(line)
            continue
        lecture, created = db.add_lecture(
            subject_id=subject["id"],
            title=parts[0],
            channel_id=tg.channel_id,
            message_id=tg.message_id,
            channel_username=tg.channel_username,
            resource_type="post",
        )
        for pdf in parts[2:]:
            p = parse_telegram_link(pdf)
            if p:
                db.add_lecture_file(
                    lecture_id=lecture["id"],
                    channel_id=p.channel_id,
                    message_id=p.message_id,
                    channel_username=p.channel_username,
                    resource_type="pdf",
                )
        if created:
            added += 1
        else:
            skipped += 1
    msg = f"✅ أضفت {added} محاضرة"
    if skipped:
        msg += f" | مكررة: {skipped}"
    if bad:
        msg += f"\n⚠️ سطور غلط: {len(bad)}"
    await update.effective_message.reply_text(msg)


def main() -> None:
    config.validate_config()
    if not config.ADMIN_IDS:
        logger.warning(
            "ADMIN_IDS is empty! Nobody will be able to use admin commands until you set ADMIN_IDS in .env."
        )

    app = (
        Application.builder()
        .token(config.BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    # Student commands
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("subjects", start_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CommandHandler("search", search_cmd))
    app.add_handler(CommandHandler("cancel", cancel_cmd))
    app.add_handler(CommandHandler("bulk", bulk_cmd))

    # Admin commands
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("channelid", channel_id_cmd))
    app.add_handler(CommandHandler("addsubject", add_subject_cmd))
    app.add_handler(CommandHandler("renamesubject", rename_subject_cmd))
    app.add_handler(CommandHandler("deletesubject", delete_subject_cmd))
    app.add_handler(CommandHandler("linklecture", link_lecture_cmd))
    app.add_handler(CommandHandler("renamelecture", rename_lecture_cmd))
    app.add_handler(CommandHandler("movelecture", move_lecture_cmd))
    app.add_handler(CommandHandler("deletelecture", delete_lecture_cmd))
    app.add_handler(CommandHandler("listall", list_all_cmd))
    app.add_handler(CommandHandler("export", export_cmd))

    # Channel auto-indexing
    app.add_handler(
        MessageHandler(filters.UpdateType.CHANNEL_POST, handle_channel_post)
    )
    app.add_handler(
        MessageHandler(filters.UpdateType.EDITED_CHANNEL_POST, handle_edited_channel_post)
    )

    # Forwarding channel posts to bot in private chat (for easy importing of old lectures)
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.FORWARDED,
            handle_forwarded_channel_message,
        )
    )

    # Private text messages (search input / new subject name)
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
            handle_private_text,
        )
    )

    # Inline keyboard buttons
    app.add_handler(CallbackQueryHandler(handle_callback))

    app.add_error_handler(error_handler)

    logger.info("Starting polling...")
    app.run_polling(
        allowed_updates=["message", "callback_query", "channel_post", "edited_channel_post"]
    )


if __name__ == "__main__":
    main()
