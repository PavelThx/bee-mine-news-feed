"""Build an append-preserving public archive and the existing three-post feed.

GitHub Actions commits feed/ after this script succeeds, so clients never see
an incomplete commit. A failed media download keeps the previous commit intact.
"""
import json
import re
from pathlib import Path

import telegram_news_compat as news

ARCHIVE_LIMIT = 100
IMAGE_NAME = re.compile(r"photo-[0-9a-f]{64}\.(?:jpg|png|webp)\Z")


def read_posts(path):
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    posts = data["posts"]
    if not isinstance(posts, list):
        raise ValueError("Invalid previous feed")
    for post in posts:
        if (not isinstance(post, dict) or not isinstance(post.get("id"), int)
                or isinstance(post["id"], bool) or post["id"] < 1
                or not isinstance(post.get("text"), str)
                or not isinstance(post.get("published"), str)):
            raise ValueError("Invalid previous post")
        for field in ("photo", "pending_photo"):
            name = post.get(field)
            if name is not None and (not isinstance(name, str) or not IMAGE_NAME.fullmatch(name)):
                raise ValueError("Invalid previous image")
    return posts


def encode(posts):
    return json.dumps({"posts": posts}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sync(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    archived = read_posts(directory / "archive.json")
    old_latest = read_posts(directory / "latest.json")
    old_by_id = {post["id"]: post for post in archived}
    # During initial migration latest.json can contain posts not in the archive.
    for post in old_latest:
        old_by_id.setdefault(post["id"], post)

    html = news.fetch(news.FEED_URL, 2_000_000).decode("utf-8")
    current = news.parse_posts(html, limit=ARCHIVE_LIMIT)
    if not current:
        raise ValueError("No public posts found; keeping previous feed")
    updated = dict(old_by_id)
    accepted = []
    for source_post in current:
        post = dict(source_post)
        source = post.pop("source_photo", None)
        key = post.pop("source_photo_key", None)
        old = old_by_id.get(post["id"], {})
        old_name = old.get("photo")
        old_exists = bool(old_name and (directory / old_name).is_file())
        if not post["text"] and old.get("text"):
            post["text"] = old["text"]
        if post.get("video") is True:
            # The website links to Telegram with a shared cover, even without a thumbnail.
            updated[post["id"]] = post
            accepted.append(post)
            continue
        if not post["text"] and not source and not old:
            # Unsupported attachments alone carry no indexable news content.
            continue
        if source:
            # Telegram may rotate CDN URLs for an unchanged attachment. Reuse
            # the existing bytes when its stable media identity is unchanged.
            name = old_name if old_exists and key and key == old.get("photo_key") else news.mirror_photo(directory, source)
            # Temporary CDN failure may reuse a known copy of the same media;
            # never assign an old attachment to a confirmed different image.
            if not name and old_exists and key and key == old.get("photo_key"):
                name = old_name
            if not name or not (directory / name).is_file() or not IMAGE_NAME.fullmatch(name):
                if len(accepted) < news.POST_LIMIT:
                    raise RuntimeError("Image unavailable for current post %s; retaining previous feed" % post["id"])
                # Older new/changed posts can wait for a future sync. Retain a
                # complete prior version when available, without pairing it
                # with a different image. Do not block the current three.
                if old and (not old_name or old_exists):
                    updated[post["id"]] = dict(old)
                elif old and old_name:
                    pending = dict(old)
                    pending.pop("photo", None)
                    pending["pending_photo"] = old_name
                    updated[post["id"]] = pending
                continue
            post["photo"] = name
            if key:
                post["photo_key"] = key
        elif old_exists:
            # When markup vanishes we cannot establish whether media changed.
            # Retain the complete previous version instead of pairing a new
            # caption with an unconfirmed older image.
            post = dict(old)
        elif old_name:
            if len(accepted) < news.POST_LIMIT:
                raise RuntimeError("Previous image missing for current post %s" % post["id"])
            pending = dict(old)
            pending.pop("photo", None)
            pending["pending_photo"] = old_name
            updated[post["id"]] = pending
            continue
        elif old.get("pending_photo"):
            if len(accepted) < news.POST_LIMIT:
                raise RuntimeError("Pending image missing for current post %s" % post["id"])
            post = dict(old)
        updated[post["id"]] = post
        accepted.append(post)

    all_posts = sorted(updated.values(), key=lambda item: item["id"], reverse=True)
    if not accepted:
        raise ValueError("No supported public posts found; keeping previous feed")
    latest = accepted[:news.POST_LIMIT]
    # A missing historical file should not prevent current news from updating.
    # Preserve the text and pending name so it may be recovered later.
    for post in all_posts:
        if post.get("photo") and not (directory / post["photo"]).is_file():
            if post["id"] in {item["id"] for item in latest}:
                raise RuntimeError("Current image missing for post %s" % post["id"])
            post["pending_photo"] = post.pop("photo")
    news.publish(directory / "archive.json", encode(all_posts))
    news.publish(directory / "latest.json", encode(latest))


if __name__ == "__main__":
    sync(Path("feed"))
