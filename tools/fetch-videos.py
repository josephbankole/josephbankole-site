#!/usr/bin/env python3
"""Refresh the Film & TV page's video list from the @jobankole YouTube channel.

    python3 tools/fetch-videos.py            # refresh, keep the old list on any failure
    python3 tools/fetch-videos.py --strict   # exit 1 instead of keeping the old list

Founder, 3 Dec 2026: a Film & TV tab with videos linking to the @jobankole channel,
"the same way thearchv.ca links to its YouTube". This is a port of thearchv.ca's
scripts/fetch-videos.mjs and scripts/videos/lib.mjs to this site's Python tooling.

HOW. YouTube publishes two keyless Atom feeds per channel: the channel id with UC
swapped for UULF lists every public long-form upload, UUSH every Short. Each entry
is checked (11-character id, this channel's id, a date that parses, a title, and a
link that matches its playlist: /watch for long-form, /shorts/ for a Short).

NO API KEY, and none may be added.

THUMBNAILS ARE COPIED to assets/videos/<id>.webp. The site CSP says img-src 'self',
and nothing is sent to YouTube until the visitor presses play, so a hot-linked
i.ytimg.com image would break both. Each run re-downloads every thumbnail.

IT NEVER BREAKS THE SITE. A network error, a feed that will not parse, or a result
that looks wrong (empty, or far smaller than the list on disk) keeps the list on
disk and exits 0 with a loud line.

View counts are never stored or shown. Hidden videos: put the id in
tools/data/videos-hidden.json (a JSON list) and run this again.

Run tools/build-pages.py afterwards: it renders the snapshot into film-tv/index.html.
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import io
import json
import pathlib
import re
import ssl
import sys
import time
import urllib.request

from PIL import Image

REPO = pathlib.Path(__file__).resolve().parent.parent
SNAPSHOT = REPO / "tools" / "data" / "videos.json"
HIDDEN = REPO / "tools" / "data" / "videos-hidden.json"
THUMB_DIR = REPO / "assets" / "videos"

SCHEMA = "jb-videos/1"
CHANNEL_ID = "UCehS2DS3yNXH0kQX5bFpHoQ"  # @jobankole
PLAYLISTS = {"long": "UULF" + CHANNEL_ID[2:], "shorts": "UUSH" + CHANNEL_ID[2:]}
KEEP = {"long": 9, "shorts": 12}
THUMB = {"long": (800, 450), "shorts": (405, 720)}
ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
TAG = "[fetch-videos]"
# A generic client name: nothing about the site or its owner goes out with a request.
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; static-site-build)", "Accept": "*/*"}
MAX_IMAGE = 3 * 1024 * 1024


def _ssl_context() -> ssl.SSLContext:
    """python.org builds ship without a CA bundle; fall back to certifi, then macOS's."""
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        pass
    if pathlib.Path("/etc/ssl/cert.pem").exists():
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ssl.create_default_context()


SSL_CTX = _ssl_context()


def feed_url(playlist: str) -> str:
    return "https://www.youtube.com/feeds/videos.xml?playlist_id=%s" % playlist


def get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15, context=SSL_CTX) as res:
        if res.status != 200:
            raise RuntimeError("%s answered %s" % (url, res.status))
        body = res.read(MAX_IMAGE + 1)
    if len(body) > MAX_IMAGE:
        raise RuntimeError("%s is over %d bytes" % (url, MAX_IMAGE))
    return body


def get_feed(url: str) -> str:
    try:
        return get(url).decode("utf-8")
    except Exception as err:  # one retry after three seconds
        print("%s %s; one retry in 3s" % (TAG, err), file=sys.stderr)
        time.sleep(3)
        return get(url).decode("utf-8")


def clean_title(raw: str) -> str:
    """Hashtags never ship from this house, so a '#shorts' YouTube added is dropped."""
    text = html.unescape(raw)
    text = re.sub(r"(^|\s)#(?=[^\W\d_])\w+(?=\s|$)", r"\1", text)
    return re.sub(r"\s+", " ", text).strip().rstrip("|").strip()


def tag(xml: str, name: str) -> str:
    m = re.search(r"<%s(?:\s[^>]*)?>([\s\S]*?)</%s>" % (re.escape(name), re.escape(name)), xml)
    return m.group(1).strip() if m else ""


def parse_feed(xml: str, kind: str) -> list[dict]:
    if not re.search(r"<feed[\s>]", xml) or "</feed>" not in xml:
        raise RuntimeError("not an Atom feed")
    items, seen = [], set()
    for entry in re.findall(r"<entry(?:\s[^>]*)?>([\s\S]*?)</entry>", xml):
        vid = tag(entry, "yt:videoId")
        title = clean_title(tag(entry, "title"))
        published = tag(entry, "published")
        link = re.search(r'<link\b[^>]*rel=["\']alternate["\'][^>]*href=["\']([^"\']+)["\']', entry) \
            or re.search(r'<link\b[^>]*href=["\']([^"\']+)["\'][^>]*rel=["\']alternate["\']', entry)
        href = html.unescape(link.group(1)) if link else ""
        why = None
        if not ID_RE.match(vid):
            why = "bad video id"
        elif vid in seen:
            why = "duplicate"
        elif tag(entry, "yt:channelId") != CHANNEL_ID:
            why = "another channel"
        elif not title:
            why = "empty title"
        else:
            try:
                dt.datetime.fromisoformat(published.replace("Z", "+00:00"))
            except ValueError:
                why = "bad published date"
        if not why:
            want = ("https://www.youtube.com/shorts/%s" % vid) if kind == "shorts" \
                else ("https://www.youtube.com/watch?v=%s" % vid)
            if href != want:
                why = "link %s does not match the %s playlist" % (href or "(none)", kind)
        if why:
            print("%s %s: dropped %s: %s" % (TAG, kind, vid or "(no id)", why), file=sys.stderr)
            continue
        seen.add(vid)
        items.append({"id": vid, "title": title, "published": published, "url": href})
    items.sort(key=lambda v: v["published"], reverse=True)
    return items


def mirror_thumb(vid: str, kind: str) -> pathlib.Path:
    width, height = THUMB[kind]
    names = ["oardefault", "maxresdefault", "hq720", "sddefault", "hqdefault"] if kind == "shorts" \
        else ["maxresdefault", "hq720", "sddefault", "hqdefault"]
    last = None
    for name in names:
        try:
            img = Image.open(io.BytesIO(get("https://i.ytimg.com/vi/%s/%s.jpg" % (vid, name))))
            img.load()
            if img.width < 320:
                raise RuntimeError("%s is %dx%d" % (name, img.width, img.height))
            if name == "oardefault" and img.height <= img.width:
                raise RuntimeError("oardefault is not portrait")
            img = img.convert("RGB")
            if kind == "shorts" and img.height <= img.width:
                w = min(img.width, round(img.height * 9 / 16))
                left = (img.width - w) // 2
                img = img.crop((left, 0, left + w, img.height))
            # cover fit, centred
            scale = max(width / img.width, height / img.height)
            img = img.resize((max(width, round(img.width * scale)), max(height, round(img.height * scale))),
                             Image.LANCZOS)
            left, top = (img.width - width) // 2, (img.height - height) // 2
            img = img.crop((left, top, left + width, top + height))
            THUMB_DIR.mkdir(parents=True, exist_ok=True)
            out = THUMB_DIR / ("%s.webp" % vid)
            img.save(out, "WEBP", quality=72)
            return out
        except Exception as err:
            last = err
    raise RuntimeError("no usable thumbnail for %s: %s" % (vid, last))


def hidden_ids() -> set[str]:
    if not HIDDEN.exists():
        return set()
    try:
        return {v for v in json.loads(HIDDEN.read_text(encoding="utf-8")) if isinstance(v, str)}
    except (ValueError, TypeError):
        print("%s videos-hidden.json does not parse; hiding nothing" % TAG, file=sys.stderr)
        return set()


def keep(why: str, strict: bool) -> int:
    print("%s *** NOT REFRESHED: %s. Keeping the list on disk. ***" % (TAG, why), file=sys.stderr)
    return 1 if strict else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()

    previous = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.exists() else None
    try:
        parsed = {kind: parse_feed(get_feed(feed_url(pl)), kind) for kind, pl in PLAYLISTS.items()}
    except Exception as err:
        return keep("could not read the feeds (%s)" % err, args.strict)

    hidden = hidden_ids()
    lists = {k: [v for v in parsed[k] if v["id"] not in hidden][:KEEP[k]] for k in parsed}
    if not lists["long"] and not lists["shorts"]:
        return keep("both feeds came back empty", args.strict)
    if previous:
        before = len(previous.get("long", [])) + len(previous.get("shorts", []))
        after = len(lists["long"]) + len(lists["shorts"])
        if before >= 4 and after < before // 2:
            return keep("the new list (%d) is far smaller than the one on disk (%d)" % (after, before),
                        args.strict)

    out = {"schema": SCHEMA, "fetchedAt": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "channel": "https://www.youtube.com/@jobankole", "long": [], "shorts": []}
    for kind in ("long", "shorts"):
        for v in lists[kind]:
            try:
                mirror_thumb(v["id"], kind)
            except Exception as err:
                print("%s %s: skipped %s (%s)" % (TAG, kind, v["id"], err), file=sys.stderr)
                continue
            w, h = THUMB[kind]
            out[kind].append(dict(v, thumb="/assets/videos/%s.webp" % v["id"], thumbWidth=w, thumbHeight=h))

    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    wanted = {"%s.webp" % v["id"] for k in ("long", "shorts") for v in out[k]}
    for f in THUMB_DIR.glob("*.webp"):
        if f.name not in wanted:
            f.unlink()
    print("%s %d long-form, %d Shorts" % (TAG, len(out["long"]), len(out["shorts"])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
