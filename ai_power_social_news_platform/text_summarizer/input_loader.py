"""Load/normalize input without inferring news facts or missing metadata."""

import hashlib
import json
from pathlib import Path

from .schemas import NewsInput, PreparedNews, Provenance, SourceRecord


def json_snapshot(value: dict) -> tuple[dict, str]:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return json.loads(encoded), hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def prepare_news(
    payload: NewsInput | dict, *, topic: str | None = None,
    as_of: str | None = None, asset_root: Path | None = None,
) -> PreparedNews:
    if isinstance(payload, NewsInput):
        payload = payload.model_dump(mode="json")
    if not isinstance(payload, dict):
        raise ValueError("News input must be a JSON object.")
    raw, digest = json_snapshot(payload)
    if "data" in raw and "topic" not in raw:
        news, index = _adapt_posts(raw, topic, as_of)
    else:
        values = dict(raw)
        for key, override in (("topic", topic), ("as_of", as_of)):
            if override is not None:
                if key in values and values[key] != override:
                    raise ValueError(f"Explicit {key} conflicts with the input file.")
                values[key] = override
        news = NewsInput.model_validate(values)
        index = {}
        for group in ("facts", "posts", "visual_assets"):
            for position, item in enumerate(getattr(news, group)):
                urls = item.source_urls if group == "facts" else [
                    url for url in [getattr(item, "source_url", None), getattr(item, "url", None)] if url
                ]
                index[item.id] = SourceRecord(
                    raw_pointer=f"/{group}/{position}",
                    original_id=getattr(item, "original_id", None), urls=urls,
                )
    if asset_root is not None:
        for asset in news.visual_assets:
            if asset.local_path:
                asset.availability = "available" if (asset_root / asset.local_path).is_file() else "missing"
    return PreparedNews(
        news=news,
        provenance=Provenance(input_sha256=digest, raw_input=raw, source_index=index),
    )


def _adapt_posts(raw: dict, topic: str | None, as_of: str | None) -> tuple[NewsInput, dict]:
    if not topic or not as_of:
        raise ValueError("Post-collection input requires explicit topic and as_of; these are never inferred.")
    rows = raw.get("data")
    includes = raw.get("includes", {})
    meta = raw.get("meta", {})
    if not isinstance(rows, list) or not rows or not isinstance(includes, dict) or not isinstance(meta, dict):
        raise ValueError("Expected nonempty data list and includes/meta objects.")
    users, media = includes.get("users", []), includes.get("media", [])
    if not all(isinstance(items, list) and all(isinstance(item, dict) for item in items) for items in (rows, users, media)):
        raise ValueError("Posts, users and media must be lists of objects.")
    authors = {str(user.get("id")): user for user in users}
    posts, assets, index = [], [], {}
    media_owners: dict[str, list[str]] = {}
    platform_ids: set[str] = set()
    for position, row in enumerate(rows):
        identifier = f"P{position + 1}"
        original_id = row.get("id")
        if original_id is not None:
            if not isinstance(original_id, str) or not original_id.isascii() or not original_id.isdigit():
                raise ValueError("Platform post IDs must be digit strings or null.")
            if original_id in platform_ids:
                raise ValueError("Duplicate platform post ID in input.")
            platform_ids.add(original_id)
        source_url = f"https://x.com/i/status/{original_id}" if original_id else None
        author_id = row.get("author_id")
        author = authors.get(str(author_id), {}).get("username", author_id)
        posts.append({
            "id": identifier, "text": row.get("text"), "original_id": original_id,
            "author": author, "created_at": row.get("created_at"), "lang": row.get("lang"),
            "source_url": source_url, "url_origin": "constructed" if source_url else "missing",
            "metadata": {key: value for key, value in row.items() if key not in {
                "id", "text", "author_id", "created_at", "lang"
            }},
        })
        index[identifier] = SourceRecord(
            raw_pointer=f"/data/{position}", original_id=original_id,
            urls=[source_url] if source_url else [],
        )
        attachments = row.get("attachments", {})
        if not isinstance(attachments, dict) or not isinstance(attachments.get("media_keys", []), list):
            raise ValueError("attachments.media_keys must be a list.")
        for key in attachments.get("media_keys", []):
            if not isinstance(key, str):
                raise ValueError("Media keys must be strings.")
            media_owners.setdefault(key, []).append(identifier)
    seen_media: set[str] = set()
    for position, item in enumerate(media):
        key = item.get("media_key")
        if not isinstance(key, str) or not key or key in seen_media:
            raise ValueError("Each media entry requires a unique media_key.")
        seen_media.add(key)
        identifier = f"A{position + 1}"
        kind = {"photo": "image", "video": "video", "animated_gif": "video"}.get(item.get("type"))
        if kind is None:
            raise ValueError("Unsupported media type; expected photo, video or animated_gif.")
        assets.append({
            "id": identifier, "kind": kind, "source_refs": media_owners.get(key, []),
            "local_path": item.get("local_path"), "url": item.get("url"),
        })
        index[identifier] = SourceRecord(
            raw_pointer=f"/includes/media/{position}", original_id=key,
            urls=[item["url"]] if item.get("url") else [],
        )
    notes = meta.get("notes", [])
    if not isinstance(notes, list) or any(not isinstance(note, str) for note in notes):
        raise ValueError("meta.notes must be a list of strings.")
    source = meta.get("source")
    if source is not None and not isinstance(source, str):
        raise ValueError("meta.source must be a string.")
    return NewsInput.model_validate({
        "topic": topic, "as_of": as_of, "facts": [], "posts": posts,
        "visual_assets": assets,
        "source_notes": ([source] if source else []) + notes + [
            "Post URLs constructed from platform IDs have not been verified.",
            "Posts are attributed source material, not independently verified facts.",
        ],
    }), index


def load_news_input(
    path: str | Path, *, topic: str | None = None, as_of: str | None = None,
    asset_root: str | Path | None = None,
) -> PreparedNews:
    input_path = Path(path).resolve()
    data = input_path.read_bytes()
    payload = json.loads(data.decode("utf-8-sig"))
    prepared = prepare_news(
        payload, topic=topic, as_of=as_of,
        asset_root=Path(asset_root).resolve() if asset_root is not None else input_path.parent,
    )
    prepared.provenance.input_file = str(input_path)
    prepared.provenance.file_sha256 = hashlib.sha256(data).hexdigest()
    return prepared
