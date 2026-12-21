
import os
import re
import asyncio

from datetime import datetime, timezone

from dotenv import load_dotenv
from telethon import TelegramClient, events
from python_socks import ProxyType
from telethon.errors import FloodWaitError

from telethon.tl.types import (
    MessageMediaPhoto,
    MessageMediaDocument,
    DocumentAttributeVideo,
    DocumentAttributeAudio,
    DocumentAttributeSticker,
    DocumentAttributeAnimated,
)

from sqlalchemy import func

from database import SessionLocal
from models import Post, PostSnapshot

# ==================================================
# UNAVAILABLE POSTS
# ==================================================

unavailable_posts = set()

# ==================================================
# 1. CONFIGURATION
# ==================================================

load_dotenv("config.env")

API_ID = int(os.getenv("API_ID"))
API_HASH = os.getenv("API_HASH")

PROXY_IP_ADDRESS = os.getenv("PROXY_IP_ADDRESS")
PROXY_PORT_VALUE = os.getenv("PROXY_PORT")

if PROXY_IP_ADDRESS and PROXY_PORT_VALUE:
    PROXY = (
        ProxyType.HTTP,
        PROXY_IP_ADDRESS,
        int(PROXY_PORT_VALUE)
    )

elif PROXY_IP_ADDRESS or PROXY_PORT_VALUE:
    raise ValueError(
        "Both PROXY_IP_ADDRESS and PROXY_PORT must be set."
    )

else:
    PROXY = None


CHANNEL_CATEGORIES = {
    "technology": [
        username.strip().lstrip("@")
        for username in os.getenv("TECHNOLOGY_CHANNELS", "").split(",")
        if username.strip()
    ],

    "cooking": [
        username.strip().lstrip("@")
        for username in os.getenv("COOKING_CHANNELS", "").split(",")
        if username.strip()
    ],

    "sport": [
        username.strip().lstrip("@")
        for username in os.getenv("SPORT_CHANNELS", "").split(",")
        if username.strip()
    ],

    "entertainment": [
        username.strip().lstrip("@")
        for username in os.getenv("ENTERTAINMENT_CHANNELS", "").split(",")
        if username.strip()
    ],

    "crypto": [
        username.strip().lstrip("@")
        for username in os.getenv("CRYPTO_CHANNELS", "").split(",")
        if username.strip()
    ],

    "news": [
        username.strip().lstrip("@")
        for username in os.getenv("NEWS_CHANNELS", "").split(",")
        if username.strip()
    ],

    "movie": [
        username.strip().lstrip("@")
        for username in os.getenv("MOVIE_CHANNELS", "").split(",")
        if username.strip()
    ],

    "travel": [
        username.strip().lstrip("@")
        for username in os.getenv("TRAVEL_CHANNELS", "").split(",")
        if username.strip()
    ],
}


channel_entities = {}
channel_categories = {}


client = TelegramClient(
    "telegram_session",
    API_ID,
    API_HASH,
    proxy=PROXY
)


# ==================================================
# 2. DATETIME HELPERS
# ==================================================

def utc_now():
    """Return current UTC datetime without timezone information."""

    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_utc_naive(dt):
    """Convert Telegram datetime to UTC without timezone information."""

    if dt is None:
        return None

    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)

    return dt


# ==================================================
# 3. CHANNEL INFORMATION HELPERS
# ==================================================

def get_channel_username(channel):

    if channel.username:
        return channel.username

    for item in getattr(channel, "usernames", []) or []:

        if item.active and item.username:
            return item.username

    return None


# ==================================================
# 4. POST INFORMATION
# ==================================================

def get_media_type(message):

    if not message.media:
        return "text"

    media = message.media

    if isinstance(media, MessageMediaPhoto):
        return "photo"

    if isinstance(media, MessageMediaDocument):

        if not media.document:
            return "document"

        attributes = media.document.attributes

        if any(
            isinstance(a, DocumentAttributeVideo)
            for a in attributes
        ):
            return "video"

        if any(
            isinstance(a, DocumentAttributeAudio)
            for a in attributes
        ):
            return "audio"

        if any(
            isinstance(a, DocumentAttributeSticker)
            for a in attributes
        ):
            return "sticker"

        if any(
            isinstance(a, DocumentAttributeAnimated)
            for a in attributes
        ):
            return "animation"

        return "document"

    return None


def extract_text_information(text):

    links = re.findall(
        r"https?://\S+|(?:www\.)?t\.me/\S+",
        text
    )

    hashtags = re.findall(
        r"#[\w]+",
        text
    )

    mentions = re.findall(
        r"(?<!\w)@[\w]+",
        text
    )

    return links, hashtags, mentions


def get_reaction_breakdown(message):

    breakdown = {}

    if not message.reactions:
        return breakdown

    for result in message.reactions.results:

        reaction = result.reaction

        if hasattr(reaction, "emoticon"):

            reaction_name = reaction.emoticon

        elif hasattr(reaction, "document_id"):

            reaction_name = f"custom_emoji_{reaction.document_id}"

        else:

            reaction_name = "unknown"

        breakdown[reaction_name] = (
            breakdown.get(reaction_name, 0) + result.count
        )

    return breakdown


def normalize_messages(messages):
    """Normalize a single message or a list of messages."""

    if messages is None:
        return []

    if isinstance(messages, (list, tuple)):
        result = list(messages)
    else:
        result = [messages]

    return sorted(
        [message for message in result if message],
        key=lambda message: message.id
    )


# ==================================================
# 5. ALBUM HELPERS
# ==================================================

async def get_album_messages(channel, post_id):
    """
    Retrieve all messages belonging to an album.

    No album-specific information is stored in the database.

    The first message is retrieved using post_id.
    Its grouped_id is then used to identify the other album messages.
    """

    first_message = await client.get_messages(
        channel,
        ids=post_id
    )

    if not first_message:
        return []

    grouped_id = first_message.grouped_id

    if grouped_id is None:
        return [first_message]

    # Telegram albums contain at most 10 media items.
    # Search a wider range of message IDs to handle possible gaps.
    candidate_ids = list(
        range(first_message.id, first_message.id + 20)
    )

    candidates = await client.get_messages(
        channel,
        ids=candidate_ids
    )

    candidates = normalize_messages(candidates)

    album_messages = [
        message
        for message in candidates
        if message.grouped_id == grouped_id
    ]

    if not album_messages:
        return [first_message]

    return album_messages


# ==================================================
# 6. CREATE SNAPSHOT
# ==================================================


def create_snapshot(messages, post, schedule_hour):
    """
    Create one snapshot for a single post or an entire album.

    Metrics are aggregated using the maximum value
    across all messages in the album.
    """

    messages = normalize_messages(messages)

    views = 0
    forwards = 0
    replies = 0

    reactions = {}

    for message in messages:

        views = max(views, message.views or 0)

        forwards = max(forwards, message.forwards or 0)

        if message.replies:
            replies = max(
                replies,
                message.replies.replies or 0
            )

        message_reactions = get_reaction_breakdown(message)

        for reaction_name, count in message_reactions.items():

            reactions[reaction_name] = max(
                reactions.get(reaction_name, 0),
                count
            )

    collected_at = utc_now()

    publication_date = to_utc_naive(
        post.publication_date
    )

    actual_hours = 0

    if publication_date:

        actual_hours = int(
            (collected_at - publication_date).total_seconds() // 3600
        )

    return PostSnapshot(

        channel_id=post.channel_id,
        post_id=post.post_id,

        collected_at=collected_at,

        hours_since_publication=max(0, actual_hours),

        schedule_hour=schedule_hour,

        views=views,
        forwards=forwards,
        replies=replies,

        total_reactions=sum(reactions.values()),

        reaction_breakdown=reactions
    )



# ==================================================
# 7. SAVE POST AND INITIAL SNAPSHOT
# ==================================================

def save_post(message, channel, album_messages=None):
    """
    Save a normal post or an album.

    Normal post:
        One Telegram message = one Post record.

    Album:
        Multiple Telegram messages = one Post record.
    """

    if album_messages is not None:

        messages = normalize_messages(album_messages)

        if not messages:
            return False

        # The lowest message ID identifies the album.
        message = messages[0]

        media_type = "album"

        media_count = len(messages)

    else:

        messages = [message]

        # Album messages must be handled by the album listener.
        if message.grouped_id is not None:
            return False

        media_type = get_media_type(message)

        media_count = 1 if message.media else 0

    # Usually only one message in an album contains the caption.
    caption_message = next(
        (
            item for item in messages
            if item.message and item.message.strip()
        ),
        message
    )

    text = caption_message.message or ""

    links, hashtags, mentions = extract_text_information(text)

    with SessionLocal() as db:

        existing_post = db.query(Post).filter_by(
            channel_id=channel.id,
            post_id=message.id
        ).first()

        if existing_post:
            return False

        forwarded = any(
            item.fwd_from is not None
            for item in messages
        )

        original_channel = None

        for item in messages:

            if item.fwd_from and item.fwd_from.from_id:

                original_channel = str(
                    item.fwd_from.from_id
                )

                break

        publication_date = to_utc_naive(
            min(item.date for item in messages)
        )

        edit_dates = [
            to_utc_naive(item.edit_date)
            for item in messages
            if item.edit_date is not None
        ]

        last_edit_date = (
            max(edit_dates)
            if edit_dates
            else None
        )

        initial_schedule_hour = max(
            0,
            int(
                (utc_now() - publication_date).total_seconds() // 3600
            )
        )

        post = Post(

            post_id=message.id,

            channel_id=channel.id,

            channel_username=get_channel_username(channel),

            channel_category=channel_categories.get(channel.id),

            publication_date=publication_date,

            text=text,

            text_length=len(text),

            word_count=len(text.split()),

            media_type=media_type,

            media_count=media_count,

            has_link=bool(links),

            link_count=len(links),

            hashtags=hashtags,

            mentions=mentions,

            is_forwarded=forwarded,

            original_channel=original_channel,

            is_edited=bool(edit_dates),

            last_edit_date=last_edit_date
        )

        db.add(post)

        db.flush()

        initial_snapshot = create_snapshot(
            messages,
            post,
            initial_schedule_hour
        )

        db.add(initial_snapshot)

        db.commit()

    print(
        f"Post saved | Channel: {get_channel_username(channel)} "
        f"| Post: {message.id} "
        f"| Type: {media_type} "
        f"| Media count: {media_count} "
        f"| Initial snapshot saved."
    )

    return True


# ==================================================
# 8. SNAPSHOT SCHEDULE
# ==================================================

def get_snapshot_schedule():

    schedule = []

    # Day 1: every hour (1-24)
    schedule.extend(range(1, 25))

    # Day 2: every 3 hours (27-48)
    schedule.extend(range(27, 49, 3))

    # Day 3: every 6 hours (54-72)
    schedule.extend(range(54, 73, 6))

    # Days 4-7: every 12 hours (84-168)
    schedule.extend(range(84, 169, 12))

    # After day 7: every 24 hours
    schedule.extend(range(192, 1000000, 24))

    return schedule


# ==================================================
# 9. COLLECT A SNAPSHOT
# ==================================================

async def collect_snapshot(channel, post_id, schedule_hour):

    key = (channel.id, post_id)

    if key in unavailable_posts:
        return

    with SessionLocal() as db:

        post = db.query(Post).filter_by(
            channel_id=channel.id,
            post_id=post_id
        ).first()

        if not post:
            return

        existing = db.query(PostSnapshot).filter_by(
            channel_id=channel.id,
            post_id=post_id,
            schedule_hour=schedule_hour
        ).first()

        if existing:
            return

        # Keep only the required values before closing the session.
        media_type = post.media_type

        publication_date = post.publication_date

    # Retrieve the original message or all album messages.
    if media_type == "album":

        messages = await get_album_messages(
            channel,
            post_id
        )

    else:

        message = await client.get_messages(
            channel,
            ids=post_id
        )

        messages = [message] if message else []

    messages = normalize_messages(messages)

    if not messages:

        unavailable_posts.add(key)

        print(
            f"Post unavailable, skipping future snapshots | "
            f"Channel: {channel.id} | "
            f"Post: {post_id} | "
            f"Media type: {media_type}"
        )

        return

    with SessionLocal() as db:

        post = db.query(Post).filter_by(
            channel_id=channel.id,
            post_id=post_id
        ).first()

        if not post:
            return

        # Check again to avoid duplicate snapshots.
        existing = db.query(PostSnapshot).filter_by(
            channel_id=channel.id,
            post_id=post_id,
            schedule_hour=schedule_hour
        ).first()

        if existing:
            return

        snapshot = create_snapshot(
            messages,
            post,
            schedule_hour
        )

        db.add(snapshot)

        db.commit()

    total_views = sum(
        message.views or 0
        for message in messages
    )

    print(
        f"Snapshot saved | Channel: {get_channel_username(channel)} "
        f"| Post: {post_id} "
        f"| Scheduled hour: {schedule_hour} "
        f"| Views: {total_views} "
        f"| Media count: {len(messages)}"
    )


# ==================================================
# 10. SNAPSHOT SCHEDULER
# ==================================================

async def snapshot_scheduler():

    schedule = get_snapshot_schedule()

    print("Snapshot scheduler started.")

    while True:

        now = utc_now()

        with SessionLocal() as db:

            posts = db.query(Post).all()

            post_list = [
                (
                    post.channel_id,
                    post.post_id,
                    post.publication_date
                )
                for post in posts
            ]

        for channel_id, post_id, publication_date in post_list:

            if publication_date is None:
                continue

            channel = channel_entities.get(channel_id)

            if channel is None:
                continue

            age_hours = int(
                (now - publication_date).total_seconds() // 3600
            )

            if age_hours < 1:
                continue

            with SessionLocal() as db:

                last_snapshot_hour = db.query(
                    func.max(PostSnapshot.schedule_hour)
                ).filter_by(
                    channel_id=channel_id,
                    post_id=post_id
                ).scalar()

            last_snapshot_hour = last_snapshot_hour or 0

            due_hours = [
                hour
                for hour in schedule
                if last_snapshot_hour < hour <= age_hours
            ]

            if not due_hours:
                continue

            scheduled_hour = max(due_hours)

            try:

                await collect_snapshot(
                    channel=channel,
                    post_id=post_id,
                    schedule_hour=scheduled_hour
                )

                await asyncio.sleep(1)

            except Exception as error:

                print(
                    f"Snapshot error | Channel: {channel_id} "
                    f"| Post: {post_id} | {error}"
                )

        await asyncio.sleep(60)


# ==================================================
# 11. NEW POST LISTENER
# ==================================================

def make_new_post_handler(channel, monitoring_started_at):

    async def handler(event):

        message = event.message

        if message.action:
            return

        # Albums are handled by events.Album.
        if message.grouped_id is not None:
            return

        message_date = to_utc_naive(message.date)

        if message_date < monitoring_started_at:
            return

        try:

            save_post(message, channel)

        except Exception as error:

            print(
                f"Error saving post {message.id} "
                f"| Channel: {get_channel_username(channel)} "
                f"| {error}"
            )

    return handler


# ==================================================
# 12. ALBUM LISTENER
# ==================================================

def make_album_handler(channel, monitoring_started_at):

    async def handler(event):

        messages = normalize_messages(event.messages)

        if not messages:
            return

        # Ignore incomplete or invalid albums.
        if len(messages) < 2:
            return

        first_message = messages[0]

        if first_message.grouped_id is None:
            return

        publication_date = to_utc_naive(
            first_message.date
        )

        if publication_date < monitoring_started_at:
            return

        try:

            saved = save_post(
                first_message,
                channel,
                album_messages=messages
            )

            if saved:

                print(
                    f"Album received | Channel: "
                    f"{get_channel_username(channel)} "
                    f"| Post: {first_message.id} "
                    f"| Media count: {len(messages)}"
                )

        except Exception as error:

            print(
                f"Error saving album | Post: {first_message.id} "
                f"| Channel: {get_channel_username(channel)} "
                f"| {error}"
            )

    return handler


# ==================================================
# 13. MAIN
# ==================================================

async def main():

    global channel_entities, channel_categories

    await client.start()

    print("Connected to Telegram.")

    # RESOLVE CHANNELS AND ASSIGN CATEGORIES

    for category, usernames in CHANNEL_CATEGORIES.items():

        for username in usernames:

            try:

                channel = await client.get_entity(username)

                if channel.id in channel_entities:

                    print(
                        f"Duplicate channel skipped: {username}"
                    )

                    continue

                channel_entities[channel.id] = channel
                channel_categories[channel.id] = category

                print(
                    f"Channel registered: "
                    f"{get_channel_username(channel)} "
                    f"| Category: {category}"
                )

                # Small delay between username resolutions.
                await asyncio.sleep(1)

            except FloodWaitError as error:

                wait_seconds = error.seconds + 1

                print(
                    f"FloodWait | Channel: {username} | "
                    f"Waiting: {wait_seconds} seconds"
                )

                await asyncio.sleep(wait_seconds)

                # Retry the same channel after waiting.
                try:

                    channel = await client.get_entity(username)

                    if channel.id in channel_entities:

                        print(
                            f"Duplicate channel skipped: {username}"
                        )

                        continue

                    channel_entities[channel.id] = channel
                    channel_categories[channel.id] = category

                    print(
                        f"Channel registered after waiting: "
                        f"{get_channel_username(channel)} "
                        f"| Category: {category}"
                    )

                except Exception as retry_error:

                    print(
                        f"Could not register channel after retry: "
                        f"{username} | Error: {retry_error}"
                    )

            except Exception as error:

                print(
                    f"Could not register channel: {username} "
                    f"| Error: {error}"
                )

    if not channel_entities:

        print("No channels were registered.")

        await client.disconnect()

        return

    # Record monitoring start time.
    monitoring_started_at = utc_now()

    # Register listeners.
    for channel in channel_entities.values():

        # Normal messages.
        client.add_event_handler(
            make_new_post_handler(
                channel,
                monitoring_started_at
            ),
            events.NewMessage(chats=channel)
        )

        # Grouped media albums.
        client.add_event_handler(
            make_album_handler(
                channel,
                monitoring_started_at
            ),
            events.Album(chats=channel)
        )

    # Start snapshot scheduler.
    scheduler_task = asyncio.create_task(
        snapshot_scheduler()
    )

    print("-----------------------------------")
    print(f"Monitoring {len(channel_entities)} channels.")
    print(f"Monitoring started at: {monitoring_started_at}")
    print("Normal post listener is active.")
    print("Album listener is active.")
    print("Snapshot scheduler is active.")
    print("Press CTRL+C to stop.")
    print("-----------------------------------")

    try:

        while True:

            try:

                if not client.is_connected():

                    print("Connecting to Telegram...")

                    await client.connect()

                print("Waiting for Telegram events...")

                await client.run_until_disconnected()

                print(
                    "Telegram disconnected. "
                    "Retrying in 10 seconds..."
                )

            except Exception as error:

                print(f"Connection error: {error}")

                print("Retrying in 10 seconds...")

            await asyncio.sleep(10)

    finally:

        scheduler_task.cancel()

        try:

            await scheduler_task

        except asyncio.CancelledError:

            pass

        await client.disconnect()

        print("Collector stopped.")


# ==================================================
# 14. RUN
# ==================================================

if __name__ == "__main__":

    try:

        asyncio.run(main())

    except KeyboardInterrupt:

        print("Stopped manually.")
