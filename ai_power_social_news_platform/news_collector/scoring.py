"""Pure helpers for collect v2: rank by engagement velocity, flag noise, find protagonists.

No I/O: everything works on X post/user objects as returned by the API, so it can
be tested without a database or network.
"""

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .agent import engagement_score

# A post is new news if it gathers engagement fast. Dividing by (age + 2 h)^1.5,
# as Hacker News does, lets a 1-hour-old post with 30k likes outrank a 6-day-old
# one with 400, while a fresh post with nothing yet stays low.
AGE_OFFSET_HOURS = 2.0
GRAVITY = 1.5
UNKNOWN_AGE_HOURS = 24 * 7.0
NOISE_PENALTY = 0.05  # flagged posts stay visible, ranked near the bottom

BOT_ACCOUNTS = frozenset({
    "grok", "askperplexity", "threadreaderapp", "unrollthread", "readwiseio", "savevideo",
    "remindme_ofthis", "pikaso_me", "memdotai", "colorisebot", "downloaderbot",
})
PROMO = re.compile(
    r"\b(referral|airdrop|giveaway|presale|whitelist|promo code|use my (code|link)|dm me|claim (yours|now)"
    r"|join [^.\n]{0,40}(ecosystem|community|telegram|discord))\b", re.I)


def velocity_score(post: Mapping[str, Any], now: datetime, flags: Iterable[str] = ()) -> float:
    age = UNKNOWN_AGE_HOURS
    created = post.get("created_at")
    if isinstance(created, str):
        try:
            age = max((now - datetime.fromisoformat(created.replace("Z", "+00:00"))).total_seconds() / 3600, 0.0)
        except ValueError:
            pass
    score = engagement_score(post) / (age + AGE_OFFSET_HOURS) ** GRAVITY
    return score * NOISE_PENALTY if list(flags) else score


def noise_flags(post: Mapping[str, Any], author: Mapping[str, Any] | None) -> list[str]:
    flags = []
    username = str((author or {}).get("username") or "").lower()
    if username in BOT_ACCOUNTS or username.endswith("bot"):
        flags.append("bot")
    if PROMO.search(str(post.get("text") or "")):
        flags.append("promo")
    return flags


# ----- protagonists ------------------------------------------------------------
URL = re.compile(r"https?://\S+")
NAME = re.compile(r"(?<![@#\w])[A-Z][A-Za-z0-9]*(?:[ .&'-][A-Z][A-Za-z0-9]*)*")
HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}")
COMMON = frozenset("""
a about after again all also am an and any are as at be because been before being but by can could did do
does done dont don't down each even every few for from get got had has have he her here him his how i if
in into is it its it's just let like made make many me more most much my new no not now of off oh ok okay on
once one only or other our out over own really same see she so some still such than that the their them then
there these they this those through to too under up us very was way we well were what when where which while
who why will with would yes yet you your yours im ive i'm i've thats that's whats what's wow lol omg rt
breaking update today tonight tomorrow yesterday thread video photo look watch read nice good great best
better big first last next amazing insane huge finally official officially live news people everyone
monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december run join try use using check vs
""".split())


@dataclass(frozen=True)
class Protagonist:
    name: str              # as written most often in the posts
    posts: int             # how many posts mention it
    handle: str | None     # X username to search, None if no plausible one
    handle_source: str     # "mention", "author" (matches an author in the data), "guess" or "none"


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def find_protagonists(posts: Iterable[Mapping[str, Any]], users: Iterable[Mapping[str, Any]],
                      topic: str, *, limit: int = 6, min_posts: int = 2) -> list[Protagonist]:
    """Count organisations and people named across the posts (word frequency, no model).

    @mentions count under their handle. Capitalised names are matched to an author
    in the data when possible (name or username), else the name itself is offered as
    a guessed handle; a search for a handle that does not exist returns nothing.
    Words of the topic itself (e.g. "Astra"), names that mostly sit right next to
    it (e.g. "GPT" in "GPT-6.3 Astra") and common words are ignored.
    """
    topic_words = {_norm(w) for w in re.split(r"\W+", topic) if w}
    by_norm: dict[str, Mapping[str, Any]] = {}
    for user in users:
        for key in (user.get("username"), user.get("name")):
            if isinstance(key, str) and _norm(key):
                by_norm.setdefault(_norm(key), user)

    topic_re = re.compile("|".join(re.escape(w) for w in re.split(r"\W+", topic) if w) or "(?!)", re.I)
    counts: Counter[str] = Counter()
    beside_topic: Counter[str] = Counter()  # posts where the name sits right next to the topic word
    spelling: dict[str, Counter[str]] = {}
    mention_handles: dict[str, str] = {}
    for post in posts:
        text = URL.sub(" ", str(post.get("text") or ""))
        letters = [c for c in text if c.isalpha()]
        shouting = bool(letters) and sum(c.isupper() for c in letters) / len(letters) > 0.5
        seen: set[str] = set()
        for m in (post.get("entities") or {}).get("mentions", []):
            handle = str(m.get("username") or "")
            key = _norm(handle)
            if key and handle.lower() not in BOT_ACCOUNTS and key not in seen:
                seen.add(key)
                mention_handles[key] = handle
                spelling.setdefault(key, Counter())["@" + handle] += 1
        for match in NAME.finditer(re.sub(r"@\w+", " ", text)):
            name = match.group(0).strip(" .&'-")
            words = [w for w in re.split(r"[ .&'-]+", name) if w]
            while words and (words[0].lower() in COMMON or _norm(words[0]) in topic_words):
                words.pop(0)
            while words and (words[-1].lower() in COMMON or _norm(words[-1]) in topic_words):
                words.pop()
            name = " ".join(words)
            key = _norm(name)
            if (not key or len(key) < 2 or key in topic_words or name.lower() in COMMON
                    or (shouting and name.isupper()) or key.isdigit()):
                continue
            if key not in seen:
                seen.add(key)
                spelling.setdefault(key, Counter())[name] += 1
                near = text[max(match.start() - 12, 0):match.end() + 12]
                if topic_re.search(near.replace(match.group(0), " ")):
                    beside_topic[key] += 1
        counts.update(seen)

    found = []
    for key, n in counts.most_common():
        if n < min_posts or len(found) >= limit:
            break
        if key not in mention_handles and beside_topic[key] * 2 > n:
            continue  # part of the topic's own name, like "GPT" in "GPT-6.3 Astra"
        name = spelling[key].most_common(1)[0][0]
        if key in mention_handles:
            handle, source = mention_handles[key], "mention"
        elif key in by_norm and isinstance(by_norm[key].get("username"), str):
            handle, source = str(by_norm[key]["username"]), "author"
        elif HANDLE.fullmatch(name.replace(" ", "")):
            handle, source = name.replace(" ", ""), "guess"
        else:
            handle, source = None, "none"
        found.append(Protagonist(name=name.lstrip("@"), posts=n, handle=handle, handle_source=source))
    return found

