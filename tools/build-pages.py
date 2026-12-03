#!/usr/bin/env python3
"""Apply the shared page shell to every hand-written page on josephbankole.ca.

Why this exists: there is no build system, so the nav, the footer, the article
head, the article tail and every piece of head metadata were maintained by hand
across 57 files. They drifted. The 2026-08-09 audit found the drift in every
direction at once: no <main> and no skip link on any page, <article> on one page
in twenty-five, zero <time> elements on a daily news desk, twenty pages selling a
retired booking, three different footers, and 26 news pages pointing og:image at
a file that was never rendered.

This script owns the shell. It reads each page, lifts out the parts a human
wrote (the prose, the sources list, the headline, the standfirst, the curated
related rows, the head metadata) and rebuilds everything around them from one
template. Author copy is never rewritten, only re-housed. The one exception is
a hand-written .ctaband: those were all waitlist bands, and since 2026-09-23 a
rebuild drops them rather than lifting them.

It is idempotent. Running it twice produces byte-identical output, because it
parses its own output the same way it parses the original hand-written page.

    python3 tools/build-pages.py            # rewrite in place
    python3 tools/build-pages.py --check    # fail if anything would change,
                                            # or if a gate below fails

Run tools/build-news-feed.py afterwards if you added an edition.

Gates (added 2026-09-22, after the daily desk undid three August fixes that
nothing enforced):

  - A news edition dated today or later (Montreal time) must carry a <title> of
    60 characters or fewer and a meta description of 155 or fewer that ends on
    a full sentence. --check exits non-zero if it does not. Older editions only
    print a warning, because their copy belongs to the news desk.
  - Since 2026-09-30 the same caps are a gate on every blog post and answers
    page, whatever its date. The title cap measures the WHOLE <title> as a
    reader sees it, suffix included (the desk specs' rule since 2026-09-22; the
    gate had been measuring the part before the suffix). On news, blog and
    answers pages the build drops " · Joseph Bankole" when the whole title
    would run past 60 and the rest fits, so the suffix alone never trips it.
  - The homepage news teaser holds at most 6 rows. The build drops the oldest
    rows past six, so --check fails whenever the teaser has grown.

Gates added 2026-09-23, when the founder closed the client waitlist and made
recipes his own reference shelf:

  - No page this script writes, outside recipes/ and lab/, may carry a
    waitlist call to action (WAITLIST_MARKERS below). Author prose that uses
    the word, such as a news story about a product waitlist, is not a marker.
  - No page outside recipes/ may link to a /recipes/ URL, and llms.txt may not
    list one. Recipes stay live for Joseph and carry noindex,follow. Relative
    hrefs are resolved before they are judged (2026-09-30).
  - robots.txt may not Disallow any path that covers /recipes/, for any user
    agent, or the noindex is never read (2026-09-30).

Publish times (2026-09-30): a page's own datePublished time is kept when it
is a full timestamp on the page's own day; the 08:00 (news) and 09:00 stamps
are only a fallback. Recipes keep the 09:00 stamp. A blog or answers page
whose dateModified is earlier than its datePublished fails --check; on news
it is a warning.

Gates added 2026-09-30:

  - Every JSON-LD block on every page this script writes parses as JSON.

  - Every indexable page this script writes is listed in sitemap.xml, and a
    page's lastmod matches the day of its JSON-LD dateModified.
  - feed.xml and news-feed.xml match what build-blog-feed.py and
    build-news-feed.py would write. Run the feed builder after any edit to a
    blog page or news edition, then --check.

Tenure gate, added warn-only 2026-09-30 and enforced the same day:

  - "ten years" (not "ten years ago") must be followed within 90 characters
    by "the last five", and "a decade in payments" is never right. A breach
    fails --check, except on the five July briefs in TENURE_WARN_ONLY, which
    stay warnings until archv-ai-desk aligns them.
  - sitemap.xml may not list a /recipes/ URL. The build drops any it finds.

Answer links, added 2026-09-30 (review SEO-4, RB-5, ANS-9, ANS-14, RB-27):

  - News editions, blog posts and answers pages get a generated "Related
    answers" block ("More answers" on answers pages) in the article tail,
    matched from the page's own prose against ANSWER_TERMS. Rows come from
    the answers hub. The block carries data-generated="answers" and the class
    answer-links, never "related", so the curated-row lifter cannot mistake it
    for a human's picks. Recipes never get it.
  - The homepage's section#answers keeps its hand-written heading; its rows
    are rebuilt from the answers hub on every run (HOME_ANSWER_PICKS).
  - A "What is X?" answers page with no DefinedTerm node gets one, so the
    hub's DefinedTermSet covers every definitional page.

Warnings go to stderr and never change the exit code of a normal run.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import html
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import sitelib  # noqa: E402  (shared clock and block finder, tools/sitelib.py)

REPO = pathlib.Path(__file__).resolve().parent.parent
SITE = "https://josephbankole.ca"

# The offset used to be a constant, "-04:00  # Montreal, August", which would
# have stamped every page from November with the wrong time. It is now read
# per date from the time zone database (America/Toronto) by sitelib.local_iso.

PERSON_ID = "%s/#person" % SITE
# Google's parser does not follow an @id to another document, so a bare
# {"@id": ".../#person"} left the author nameless on every answers, recipe and
# hub page. Every author node is written out in full.
PERSON = {
    "@type": "Person",
    "name": "Joseph Bankole",
    "@id": PERSON_ID,
    "url": "%s/" % SITE,
}

DEFAULT_OG = "%s/assets/og/default.png" % SITE
RECIPES_OG = "%s/assets/og/recipes.png" % SITE

TITLE_MAX = sitelib.TITLE_MAX  # characters in the whole <title>, suffix included
DESC_MAX = sitelib.DESC_MAX    # characters in the meta description
TEASER_MAX = 6   # rows in the homepage news teaser
SUFFIX = " &middot; Joseph Bankole"

TITLE_SUFFIX_RE = sitelib.TITLE_SUFFIX_RE

# Collected during a run and printed to stderr at the end, grouped by kind.
WARNINGS: dict[str, list[str]] = {}
GATE_FAILURES: list[str] = []


def warn(kind: str, message: str) -> None:
    WARNINGS.setdefault(kind, []).append(message)

# The waitlist closed on 2026-09-23 and the site takes no client work, so
# nothing this script writes asks for it. The one contact route left is the
# neutral footer address.
ENQUIRY = "mailto:partnerships@josephbankole.ca?subject=Enquiry%20(josephbankole.ca)"
LINKEDIN = "https://www.linkedin.com/in/joseph-bankole/"

# The site's primary ask since 2026-09-23: The ARCHV AI on Substack. Every link
# carries utm_source and a utm_medium naming where on the site it sits, so
# Substack's referral report and the subscribe_click event in analytics.js
# (which reads utm_medium off the href) agree.
SUBSTACK = "https://archvai.substack.com"
ROBOTS_NOINDEX = "noindex,follow"


def substack_url(medium: str) -> str:
    """The Substack link for one placement, already escaped for an attribute."""
    return "%s/?utm_source=josephbankole.ca&amp;utm_medium=%s" % (SUBSTACK, medium)


# The band at the foot of articles and hubs (D-2026-10-06a, founder: the
# Substacks are paused, so the band invites readers to @thearchv.ai on Threads,
# which posts one sourced AI story most days). The nav button and footer link
# point there too from the same day; no page links to the Substack any more.
THREADS = "https://www.threads.com/@thearchv.ai"
SUBSCRIBE_HEADING = "@thearchv.ai on Threads"
SUBSCRIBE_COPY = "One AI story most days, with its sources named."
SUBSCRIBE_BUTTON = "Follow on Threads"

# Film & TV (founder, 3 Dec 2026): a tab of its own, with the @jobankole channel's
# videos on the page and the film and TV articles the site desk writes. Film pages
# end on the channel, not on Threads.
JOBANKOLE_YT = "https://www.youtube.com/@jobankole"
ARCHV_YT = "https://www.youtube.com/@thearchvca"
FILM_SUBSCRIBE_HEADING = "Jo Bankole on YouTube"
FILM_SUBSCRIBE_COPY = "Long-form episodes on one film or series at a time, and a Short most days."
FILM_SUBSCRIBE_BUTTON = "Watch on YouTube"

# What a waitlist call to action looks like in HTML. Lower-cased substrings.
# The bare word is not on the list: news prose uses it about other companies'
# product waitlists, and the homepage describes a product taking a pilot
# waitlist. These are the site's own client-waitlist furniture only.
WAITLIST_MARKERS = (
    "js-waitlist",
    "subject=waitlist",
    "join the waitlist",
    "to the waitlist",
    ">waitlist<",
    "waitlist link",
    "waitlist_click",
    "book-pill",
    "not taking new clients",
)

# ------------------------------------------------------------ tenure gate
#
# Only the last five of the ten years were in payments, so "ten years" on this
# site must come with "the last five" (in payments) close behind it, the
# wording the About section and the aligned briefs use. An allowlist, not a blocklist: a
# blocklist of phrasings ("ten years in payments") missed the homepage's "For
# ten years a human paged on-call". "ten years ago" is a date, not a tenure.
#
# ENFORCED since 30 Sep 2026, once P2 of the 26 Sep review had fixed the
# homepage sr-only hero line and lab/index.html: --check fails on any breach.
# The five July news briefs below stay warnings: their copy belongs to
# archv-ai-desk, and a red --check would stop that desk's lane. Remove a brief
# from the set once that desk has aligned its line.
TENURE_GATE_ENFORCE = True
TENURE_WARN_ONLY = frozenset({
    "news/2026-07-05-agentic-commerce.html",
    "news/2026-07-14-agentic-commerce.html",
    "news/2026-07-18-agentic-commerce.html",
    "news/2026-07-26-agentic-commerce.html",
    "news/2026-07-27-agentic-commerce.html",
})
TENURE_RE = re.compile(r"\b(?:ten|10)\s+years\b(?!\s+ago\b)", re.I)
TENURE_DECADE_RE = re.compile(r"\bdecade\s+(?:in|of)\s+(?:payments?|bank\w*)\b", re.I)
TENURE_QUALIFIER = "the last five"
TENURE_WINDOW = 90  # characters after "ten years" in which the qualifier must appear


def tenure_breaches(text: str) -> list[str]:
    """Tenure claims in a page's text that lack "the last five" nearby.

    Tags are dropped and entities decoded first, so markup between the words
    cannot hide a claim. JSON-LD and meta text are read too.
    """
    plain = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)))
    found = []
    for match in TENURE_RE.finditer(plain):
        after = plain[match.end():match.end() + TENURE_WINDOW]
        if TENURE_QUALIFIER not in after.lower():
            found.append(plain[max(0, match.start() - 20):match.end() + 40].strip())
    for match in TENURE_DECADE_RE.finditer(plain):
        found.append(plain[max(0, match.start() - 20):match.end() + 20].strip())
    return found


# ------------------------------------------------------- fix-count gate
#
# The About section's count is 73 permanent root-cause fixes across the two
# banks. The 134 that sat on the homepage
# from June 2026 was a double count, and nothing guarded the number the way
# the tenure gate guards "ten years". Any count of root-cause fixes on a page
# outside recipes/ and news/, or in llms.txt, must be 73 (news briefs quote
# other firms' figures). On every one of those pages, news included, 134
# within a sentence before "fix" or "fixes" fails whatever words sit between.
# "fixed" is not matched, so "$134 million in fixed income" stays legal.
FIX_COUNT = "73"
FIX_COUNT_RE = re.compile(r"\b(\d{1,4})\s+(?:[a-z-]+\s+){0,2}root[- ]cause\s+fix", re.I)
FIX_DOUBLE_COUNT_RE = re.compile(r"\b134\b[^.]{0,40}?\bfix(?:es)?\b", re.I)


def fix_count_breaches(text: str, double_count_only: bool = False) -> list[str]:
    """Root-cause fix counts in a page's text that are not the ruled 73.

    double_count_only skips the general count rule (news briefs) and keeps
    only the 134 double-count rule.
    """
    plain = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text)))
    found, starts = [], set()
    for match in ([] if double_count_only else FIX_COUNT_RE.finditer(plain)):
        if match.group(1) != FIX_COUNT:
            starts.add(match.start())
            found.append(plain[max(0, match.start() - 20):match.end() + 40].strip())
    for match in FIX_DOUBLE_COUNT_RE.finditer(plain):
        if match.start() not in starts:
            found.append(plain[max(0, match.start() - 20):match.end() + 20].strip())
    return found


FONTS = (
    # @jobankole brand kit (3 Dec 2026): Anton for display, Oswald for labels,
    # Inter Tight for reading. Fraunces and IBM Plex Mono retired.
    "https://fonts.googleapis.com/css2?family=Anton&family=Inter+Tight:wght@400..600&"
    "family=Oswald:wght@400..600&display=swap"
)

# ------------------------------------------------- content security policy
#
# The 2026-10-06 security audit asked for a basic CSP on this site and it was
# never added (audit gap8-4, gap2-6, deps-supply-chain-1, 2026-11-15). GitHub
# Pages cannot send headers, so it is a <meta> placed straight after the
# viewport meta, ahead of every stylesheet and script it governs. A meta CSP
# cannot carry frame-ancestors, report-uri or sandbox; those need a header.
#
# script-src: this site's own files, the one inline line the shell writes
# (pinned by hash, so editing it means the hash moves with it), and PostHog's
# hosts, which analytics.js loads array.js from. JSON-LD blocks are data,
# not scripts, so CSP does not touch them. style-src keeps 'unsafe-inline' for
# the four pages with a <style> block and for style attributes; styles cannot
# run code. Every page this script writes gets it; the five it does not write
# (lab/, salon/) carry the same meta by hand, and --check compares all of them.
INLINE_JS = 'document.documentElement.className+=" js";'
INLINE_JS_HASH = "sha256-" + base64.b64encode(hashlib.sha256(INLINE_JS.encode()).digest()).decode()
# PostHog's CSP guide asks for the *.posthog.com wildcard rather than named
# hosts, because it moves the SDK between subdomains (us-assets.i for
# array.js and remote config, us.i for events today), plus worker-src blob:.
POSTHOG = "https://*.posthog.com"
CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self' '%s' %s" % (INLINE_JS_HASH, POSTHOG),
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self' %s" % POSTHOG,
    "worker-src 'self' blob: data:",
    "frame-src 'none'",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
])
CSP_META = '<meta http-equiv="Content-Security-Policy" content="%s" />' % CSP
# The one page that embeds YouTube (Film & TV, 3 Dec 2026) may frame the
# privacy-enhanced player origin and nothing else. assets/videos.js names the
# same origin. Every other page keeps frame-src 'none'.
FRAME_ORIGIN = "https://www.youtube-nocookie.com"
VIDEO_PAGES = {"film-tv/index.html"}
CSP_VIDEO_META = CSP_META.replace("frame-src 'none'", "frame-src %s" % FRAME_ORIGIN)
CSP_META_RE = re.compile(r'<meta http-equiv="Content-Security-Policy" content="[^"]*" />\n?')
VIEWPORT_META = '<meta name="viewport" content="width=device-width, initial-scale=1.0" />'

# Scripts a page may load. Anything else, an inline script other than
# INLINE_JS, an on* attribute, a javascript: URL or an iframe, object or
# embed fails --check (audit gap2-6): the desks write page HTML from scraped
# sources, and this is what stands between a planted tag and the live site.
SCRIPT_SRC_ALLOW = frozenset({
    "/assets/site.js",
    "/assets/analytics.js",
    "/assets/experience.js",
    "/assets/bs-guide.js",
    "/assets/videos.js",
    "/lab/lab.js",
})


def with_csp(src: str, video: bool = False) -> str:
    """Put CSP_META on its own line straight after the viewport meta."""
    src = CSP_META_RE.sub("", src)
    if VIEWPORT_META not in src:
        return src
    return src.replace(VIEWPORT_META, VIEWPORT_META + "\n" + (CSP_VIDEO_META if video else CSP_META), 1)


def script_breaches(text: str) -> list[str]:
    """Active content in a page that the shell did not put there."""
    found = []
    for attrs, body in re.findall(r"<script\b([^>]*)>(.*?)</script\s*>", text, re.S | re.I):
        if re.search(r'type="application/ld\+json"', attrs):
            continue
        src = re.search(r'\ssrc="([^"]*)"', attrs)
        if src:
            if src.group(1) not in SCRIPT_SRC_ALLOW:
                found.append("script src %s" % src.group(1))
            elif body.strip():
                found.append("script with both src and a body")
        elif body.strip() != INLINE_JS:
            found.append("inline script (%s)" % re.sub(r"\s+", " ", body.strip())[:40])
    if len(re.findall(r"<script\b", text, re.I)) != len(re.findall(r"</script\s*>", text, re.I)):
        found.append("unbalanced <script> tags")
    for attr in re.findall(r"<[a-zA-Z][^>]*?\s(on[a-z]+)\s*=", text):
        found.append("%s= attribute" % attr)
    if re.search(r"""(?:href|src|action|formaction)\s*=\s*["']?\s*javascript:""", text, re.I):
        found.append("javascript: URL")
    for tag in re.findall(r"<(iframe|object|embed|frame)\b", text, re.I):
        found.append("<%s>" % tag.lower())
    return found


WPM = 225  # reading speed used for every "N min read" on the site

MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]
SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


# ---------------------------------------------------------------- extraction

def find_block(src: str, tag: str, cls: str | None = None, start: int = 0):
    """Locate the first <tag> (optionally carrying `cls`) and its matching close.

    Returns (open_start, inner_start, inner_end, close_end) or None. Nesting of
    the same tag is counted, so a <div class="prose"> containing <div>s closes
    in the right place.
    """
    if cls:
        pattern = re.compile(
            r"<%s\b[^>]*\bclass=\"[^\"]*(?<![-\w])%s(?![-\w])[^\"]*\"[^>]*>" % (tag, re.escape(cls))
        )
    else:
        pattern = re.compile(r"<%s\b[^>]*>" % tag)
    match = pattern.search(src, start)
    if not match:
        return None
    inner_start = match.end()
    depth = 1
    scan = re.compile(r"<(/?)%s\b" % tag)
    pos = inner_start
    while depth:
        step = scan.search(src, pos)
        if not step:
            return None
        if step.group(1):
            depth -= 1
            if depth == 0:
                return (match.start(), inner_start, step.start(), src.index(">", step.end()) + 1)
        else:
            depth += 1
        pos = step.end()
    return None


def inner(src: str, tag: str, cls: str | None = None) -> str | None:
    found = find_block(src, tag, cls)
    return src[found[1]:found[2]] if found else None


META_TAG = re.compile(r"""<meta\b(?:[^>"']|"[^"]*"|'[^']*')*>""", re.I)
META_ATTR = re.compile(r"""\s([\w:-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


def meta_content(src: str, attr: str, name: str) -> str | None:
    """content of the first <meta attr="name"> tag, in any attribute order and
    with either quote style, so a reordered tag never loses its description."""
    for tag in META_TAG.finditer(src):
        attrs = {}
        for key, dq, sq in META_ATTR.findall(tag.group(0)):
            attrs.setdefault(key.lower(), dq if dq or not sq else sq)
        if attrs.get(attr) == name and "content" in attrs:
            return attrs["content"]
    return None


def link_href(src: str, rel: str) -> str | None:
    match = re.search(r'<link\s+rel="%s"\s+href="([^"]*)"' % re.escape(rel), src)
    return match.group(1) if match else None


def tag_text(src: str, tag: str) -> str | None:
    match = re.search(r"<%s[^>]*>(.*?)</%s>" % (tag, tag), src, re.S)
    return match.group(1).strip() if match else None


def strip_tags(value: str) -> str:
    return re.sub(r"<[^>]+>", "", value)


def word_count(prose_html: str) -> int:
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", prose_html, flags=re.S)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return len(re.findall(r"[A-Za-z0-9][A-Za-z0-9'’\-]*", text))


def read_minutes(prose_html: str) -> int:
    return max(1, round(word_count(prose_html) / WPM))


def esc_attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")


# ------------------------------------------------------------------- shell

def head_block(page) -> str:
    lines = [
        '<meta charset="UTF-8" />',
        VIEWPORT_META,
        CSP_META,
        "<title>%s</title>" % page["title"],
    ]
    if page.get("description"):
        lines.append('<meta name="description" content="%s" />' % page["description"])
    lines.append('<meta name="theme-color" content="#04123F" />')
    lines.append('<meta name="robots" content="%s" />' % page.get("robots", "index, follow"))
    if page.get("canonical"):
        lines.append('<link rel="canonical" href="%s" />' % page["canonical"])

    # A page nobody should share (the 404) gets no share-card metadata.
    if page.get("social", True):
        og_type = page.get("og_type", "website")
        lines += [
            '<meta property="og:type" content="%s" />' % og_type,
            '<meta property="og:site_name" content="Joseph Bankole" />',
            '<meta property="og:title" content="%s" />' % page.get("og_title", page["title"]),
        ]
        if page.get("og_description"):
            lines.append('<meta property="og:description" content="%s" />' % page["og_description"])
        if page.get("canonical"):
            lines.append('<meta property="og:url" content="%s" />' % page["canonical"])
        lines += [
            '<meta property="og:image" content="%s" />' % page["og_image"],
            '<meta property="og:image:width" content="1200" />',
            '<meta property="og:image:height" content="630" />',
        ]
        if page.get("published_iso"):
            lines.append('<meta property="article:published_time" content="%s" />' % page["published_iso"])
            lines.append('<meta property="article:modified_time" content="%s" />' % page["modified_iso"])
            lines.append('<meta property="article:author" content="Joseph Bankole" />')
        lines += [
            '<meta name="twitter:card" content="summary_large_image" />',
            '<meta name="twitter:title" content="%s" />' % page.get("og_title", page["title"]),
        ]
        if page.get("og_description"):
            lines.append('<meta name="twitter:description" content="%s" />' % page["og_description"])
        lines.append('<meta name="twitter:image" content="%s" />' % page["og_image"])
    lines += [
        '<link rel="icon" type="image/png" sizes="96x96" href="/favicon.png" />',
        '<link rel="icon" href="/favicon.ico" sizes="48x48 32x32 16x16" />',
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png" />',
        '<link rel="preconnect" href="https://fonts.googleapis.com" />',
        '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />',
        '<link href="%s" rel="stylesheet" />' % FONTS,
        # Feed-discovery titles use the site's own title separator, the middle
        # dot. They carried an em dash until 2026-09-30, entity-encoded, which
        # is why a literal-character grep never found it.
        '<link rel="alternate" type="application/rss+xml" title="Joseph Bankole &#183; news desk" href="/news-feed.xml" />',
        '<link rel="alternate" type="application/rss+xml" title="Joseph Bankole &#183; field notes" href="/feed.xml" />',
        '<link rel="stylesheet" href="/assets/style.css" />',
    ]
    for extra in page.get("extra_css", []):
        lines.append('<link rel="stylesheet" href="%s" />' % extra)
    # Reveal animations are opt-in for scripted visitors only, so a page with
    # JavaScript switched off renders every block at full opacity instead of
    # hiding twelve of them.
    lines.append("<script>%s</script>" % INLINE_JS)
    if page.get("jsonld"):
        lines.append('<script type="application/ld+json">')
        lines.append(page["jsonld"])
        lines.append("</script>")
    return "\n".join(lines)


NAV_ITEMS = [
    ("About", "/about/"),
    ("Film &amp; TV", "/film-tv/"),
    ("Blog", "/blog/"),
    ("News", "/news/"),
    ("Answers", "/answers/"),
    ("Projects", "/#projects"),
]
# 3 Dec 2026: About, Film & TV, Blog, News and Answers are each a page of their
# own; the homepage holds About and Projects only. The nav link for the page you
# are on carries aria-current="page" (nav_block).
# Recipes came out of the nav on 2026-09-23. They are Joseph's own reference
# shelf: live at their URLs, noindex, and linked from nowhere outside recipes/.

# Sub-hubs inside recipes/. These are hubs, not articles, so the article glob
# below must skip them or they get rebuilt with an article shell.
RECIPE_HUBS = (
    "breakfast",
    "mains",
    "sides-and-starters",
    "desserts",
    "kitchen-basics",
    "trinidadian",
    "nigerian",
)


NAV_CURRENT = {"about": "/about/", "film": "/film-tv/", "blog": "/blog/", "news": "/news/",
               "answers": "/answers/"}


def nav_block(location: str, root: str = "/") -> str:
    current = NAV_CURRENT.get(location)
    items = "".join(
        '<a href="%s"%s>%s</a>' % (
            href, ' aria-current="page"' if href == current else "", label)
        for label, href in NAV_ITEMS
    )
    return (
        '<nav class="nav" aria-label="Primary">\n'
        '  <a class="brand" href="/"><img class="brand-mark" src="/assets/brand/jb-slate.svg" alt="" width="40" height="33" /> JOSEPH&nbsp;BANKOLE</a>\n'
        '  <div class="nav-links">\n'
        "    %s\n"
        '    <a class="btn" data-location="%s-nav" href="%s" target="_blank" rel="noopener">'
        "Threads</a>\n"
        "  </div>\n"
        "</nav>" % (items, location, THREADS)
    )


def footer_block(location: str) -> str:
    return (
        "<footer>\n"
        '  <div class="foot">\n'
        '    <div class="fcol">\n'
        '      <span class="footmark"><img class="brand-mark" src="/assets/brand/jb-slate.svg" alt="" width="40" height="33" /> JOSEPH BANKOLE</span>\n'
        '      <span class="copy">AI engineer &middot; film and TV &middot; Montreal</span>\n'
        "    </div>\n"
        '    <div class="fcol fcol-end">\n'
        '      <a href="/about/">About</a>\n'
        '      <a href="/film-tv/">Film &amp; TV</a>\n'
        '      <a href="/news/">News desk</a>\n'
        '      <a href="/blog/">Field notes</a>\n'
        '      <a href="/answers/">Answers</a>\n'
        '      <a href="%s" target="_blank" rel="noopener">YouTube</a>\n'
        '      <a data-location="%s-footer" href="%s" target="_blank" rel="noopener">Threads</a>\n'
        '      <a href="%s" target="_blank" rel="noopener">LinkedIn</a>\n'
        '      <a href="/privacy.html">Privacy</a>\n'
        '      <a href="%s">Contact</a>\n'
        "    </div>\n"
        "  </div>\n"
        '  <div class="foot foot-legal"><span class="copy">&copy; 2026 Joseph Bankole. All rights reserved.</span></div>\n'
        "</footer>" % (JOBANKOLE_YT, location, THREADS, LINKEDIN, ENQUIRY)
    )


HUBLINKS = (
    '<nav class="hublinks" aria-label="Sections of this site">\n'
    '  <a href="/news/"><span class="hl-t">The news desk</span>'
    '<span class="hl-d">A running brief on agentic commerce and payments, with every source named.</span></a>\n'
    '  <a href="/blog/"><span class="hl-t">Field notes</span>'
    '<span class="hl-d">What breaks when payment systems and AI agents run in production.</span></a>\n'
    '  <a href="/answers/"><span class="hl-t">Answers</span>'
    '<span class="hl-d">Short definitions of the terms that keep coming up.</span></a>\n'
    '  <a href="/film-tv/"><span class="hl-t">Film &amp; TV</span>'
    '<span class="hl-d">Videos from the @jobankole channel and writing on what is out now.</span></a>\n'
    "</nav>"
)


def subscribe_block(medium: str, location: str, kind: str = "") -> str:
    """The one ask at the foot of an article or hub: follow @thearchv.ai on Threads.

    It replaced the ARCHV AI Substack band on 2026-10-06 (D-2026-10-06a). Any
    hand-written .ctaband a page still carries is dropped on rebuild, never lifted.
    """
    return (
        '<section class="subband" aria-labelledby="sub-h">\n'
        '  <h2 id="sub-h">%s</h2>\n'
        "  <p>%s</p>\n"
        '  <a class="btn" data-location="%s" href="%s" target="_blank" rel="noopener">%s</a>\n'
        "</section>"
        % ((FILM_SUBSCRIBE_HEADING, FILM_SUBSCRIBE_COPY, location, JOBANKOLE_YT, FILM_SUBSCRIBE_BUTTON)
           if kind == "film" else
           (SUBSCRIBE_HEADING, SUBSCRIBE_COPY, location, THREADS, SUBSCRIBE_BUTTON))
    )


def block_text(value: str | None) -> str | None:
    """Normalise a lifted author block so re-parsing it yields the same string.

    Leading newlines are dropped (the opening tag is emitted on its own line)
    and trailing whitespace is trimmed. Without this the block gained a blank
    line on every run.
    """
    if value is None:
        return None
    return value.strip("\n").rstrip()


def tidy(doc: str) -> str:
    """Trailing whitespace is what stopped this being idempotent.

    Author blocks are lifted with their indentation and re-indented on the way
    back in, so a whitespace-only line grew by a level on every run. No page on
    this site contains a <pre>, so trimming line ends is safe.
    """
    return "\n".join(line.rstrip() for line in doc.split("\n"))


def document(page, body: str) -> str:
    return tidy(
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        "%s\n"
        "</head>\n"
        "<body>\n"
        '<a class="skip" href="#main">Skip to content</a>\n'
        "%s\n\n"
        "%s\n\n"
        "%s\n"
        '<script src="/assets/site.js" defer></script>\n'
        '<script src="/assets/analytics.js" defer></script>\n'
        "%s"
        "</body>\n"
        "</html>\n"
        % (
            head_block(page),
            nav_block(page["location"], page.get("nav_root", "/")),
            body,
            footer_block(page["location"]),
            "".join('<script src="%s" defer></script>\n' % s for s in page.get("extra_js", [])),
        )
    )


# -------------------------------------------------------------- page parsing

def promote_headings(prose: str) -> str:
    """A section heading inside an article is an h2.

    Three answers and privacy pages jumped h1 to h3 with no h2 between them, so
    their outline claimed a level that was never there.
    """
    if re.search(r"<h2\b", prose):
        return prose
    if not re.search(r"<h3\b", prose):
        return prose
    prose = re.sub(r"<h3(\b)", r"<h2\1", prose)
    prose = re.sub(r"</h3>", "</h2>", prose)
    return prose


def rel_name(path: pathlib.Path) -> str:
    try:
        return path.relative_to(REPO).as_posix()
    except ValueError:
        return str(path)


SHARE_TITLE_MIN = 20


def title_body(title: str) -> str:
    """The <title> without the site-name suffix, still HTML-escaped."""
    return sitelib.title_body(title)


def fit_title(title: str) -> str:
    """The <title> with the site-name suffix dropped when it does not fit.

    The rule is the whole title at 60 or under, with " · Joseph Bankole" on
    only when it still fits. When the full title runs past 60 but the words
    before the suffix fit, the suffix comes off. A title whose words alone run
    past 60 is left as written, so the length check still names it.
    """
    if text_len(title) > TITLE_MAX and text_len(title_body(title)) <= TITLE_MAX:
        return title_body(title)
    return title


def share_title(title: str) -> str:
    """og:title and twitter:title.

    The site-name suffix comes off, because og:site_name carries it, except
    where the rest is too short to say whose page it is: a card reading only
    "Privacy" or "Blog" names nobody.
    """
    body = title_body(title)
    if not body:
        return title
    return body if text_len(body) > SHARE_TITLE_MIN else title


def text_len(value: str) -> int:
    """Length as a reader or a search result sees it: entities decoded."""
    return sitelib.text_len(value)


def parse_common(path: pathlib.Path, src: str) -> dict:
    canonical = link_href(src, "canonical")
    title = tag_text(src, "title") or ""
    if not title:
        # Only when a page has no <title> at all is one derived from its h1.
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", src, re.S)
        if h1:
            words = strip_tags(h1.group(1)).strip()
            title = words + SUFFIX if text_len(words + SUFFIX) <= TITLE_MAX else words
            warn("pages with no <title>, derived from the h1", rel_name(path))
    og_image = meta_content(src, "property", "og:image") or ""
    # 26 news pages pointed at a per-edition card that was never rendered.
    if og_image.startswith(SITE):
        on_disk = REPO / og_image[len(SITE) + 1:]
        if not on_disk.exists():
            og_image = DEFAULT_OG
    if not og_image:
        og_image = DEFAULT_OG
    description = meta_content(src, "name", "description")
    # The authored <title> and meta description are the source of truth. The
    # share-card title follows the <title> (minus the site-name suffix, which
    # og:site_name already carries) and the share-card description follows the
    # meta description, so a trimmed meta cannot leave a 699-character
    # og:description behind it.
    return {
        "path": path,
        "title": title,
        "description": description,
        "canonical": canonical,
        "og_title": share_title(title),
        "og_description": description or meta_content(src, "property", "og:description"),
        "og_image": og_image,
        "og_type": meta_content(src, "property", "og:type") or "website",
    }


def check_lengths(page: dict, kind: str, day: dt.date | None, today: dt.date) -> None:
    """The title and description caps and the full-sentence rule.

    A gate for every blog and answers page, the homepage and today's news; a warning on
    older news, whose copy belongs to the news desk. The title is measured
    whole, suffix included, after fit_title has had its chance to drop it.
    """
    name = rel_name(page["path"])
    problems = []
    title_chars = text_len(page["title"])
    if title_chars > TITLE_MAX:
        problems.append("title %d chars incl. suffix (max %d)" % (title_chars, TITLE_MAX))
    desc = page.get("description") or ""
    desc_chars = text_len(desc)
    if not desc:
        problems.append("no meta description")
    elif desc_chars > DESC_MAX:
        problems.append("meta description %d chars (max %d)" % (desc_chars, DESC_MAX))
    elif not sitelib.ends_full_sentence(desc):
        problems.append("meta description does not end on a full sentence")
    if not problems:
        return
    line = "%s: %s" % (name, "; ".join(problems))
    if kind in ("blog", "answers", "home", "film") or (kind == "news" and day is not None and day >= today):
        GATE_FAILURES.append(line)
    else:
        warn("%s pages over the title or description cap" % kind, line)


def parse_article_head(src: str) -> dict:
    head = inner(src, "header", "article-head") or ""
    kicker = re.search(r'<span class="index"[^>]*>(.*?)</span>', head, re.S)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", head, re.S)
    stand = re.search(r'<p class="(?:standfirst|lede)"[^>]*>(.*?)</p>', head, re.S)
    meta = re.search(r'<(?:div|p) class="article-meta"[^>]*>(.*?)</(?:div|p)>', head, re.S)
    spans = []
    if meta:
        for chunk in re.findall(r"<(?:span|time)[^>]*>(.*?)</(?:span|time)>", meta.group(1), re.S):
            spans.append(chunk.strip())
    return {
        "kicker": kicker.group(1).strip() if kicker else "",
        "h1": h1.group(1).strip() if h1 else "",
        "standfirst": stand.group(1).strip() if stand else "",
        "meta_spans": spans,
    }


def topic_span(spans: list[str]) -> str:
    """Keep the hand-written topic label, drop the bits the template derives."""
    for value in spans:
        plain = strip_tags(value).strip()
        if not plain:
            continue
        if re.match(r"^\d+\s+min read$", plain):
            continue
        if plain in {"Sourced", "Joseph Bankole"}:
            continue
        if re.match(r"^\d+\s+sources?$", plain):
            continue
        if re.match(r"^(Updated\s+)?\d{1,2}\s+\w+\s+\d{4}$", plain):
            continue
        if re.match(r"^\w+\s+\d{4}$", plain):
            continue
        if plain.startswith("Last updated"):
            continue
        return value
    return ""


def existing_modified(src: str) -> str | None:
    match = re.search(r'"dateModified"\s*:\s*"([^"]+)"', src)
    return match.group(1) if match else None


def existing_published(src: str) -> str | None:
    match = re.search(r'"datePublished"\s*:\s*"([^"]+)"', src)
    return match.group(1) if match else None


def keep_time(raw: str | None, day: dt.date, default_hour: int) -> str:
    """The page's own publish time, kept as written when it can be trusted.

    Until 2026-09-30 the builder stamped every news edition 08:00 and every
    other article 09:00, overwriting the hour a desk had written (R18, R22).
    A full timestamp with an offset whose Montreal date is the page's own day
    is now kept byte for byte. A bare date, a time with no offset, or a stamp
    from another day (a template copied forward) falls back to the old hour.
    """
    moment = sitelib.parse_iso(raw or "")
    if moment is not None:
        local = moment.astimezone(sitelib.MONTREAL) if sitelib.MONTREAL else moment
        if local.date() == day:
            return raw.strip()
    return sitelib.local_iso(day, default_hour)


# ------------------------------------------------------------------ indexes

ROW_RE = re.compile(
    r'<a class="post-row" href="([^"]+)">\s*'
    r'<span class="date">(.*?)</span>\s*'
    r'<span class="ttl">(.*?)<span>(.*?)</span></span>',
    re.S,
)


def read_index_rows(path: pathlib.Path) -> dict:
    src = path.read_text(encoding="utf-8")
    rows = {}
    for href, date, title, dek in ROW_RE.findall(src):
        rows[href] = {
            "href": href,
            "date": date.strip(),
            "title": title.strip(),
            "dek": dek.strip(),
        }
    return rows


def post_row(entry: dict, iso: str | None = None) -> str:
    date = (
        '<time class="date" datetime="%s">%s</time>' % (iso, entry["date"])
        if iso
        else '<span class="date">%s</span>' % entry["date"]
    )
    return (
        '        <a class="post-row" href="%s">\n'
        "          %s\n"
        '          <span class="ttl">%s<span>%s</span></span>\n'
        '          <span class="arrow">&rarr;</span>\n'
        "        </a>\n" % (entry["href"], date, entry["title"], entry["dek"])
    )


# ------------------------------------------------------------ answer links

# Added 2026-09-30 (review 2026-09-26: SEO-4, RB-5, ANS-9). The answers pages
# were islands: no news edition, blog post or homepage row linked a single
# one. The news words belong to another desk, so the links are not written
# into anyone's prose. The build reads each page's own prose (div.prose only,
# never the tail, or the block would feed its own matching and the build would
# stop being idempotent), matches it against this map and emits a short
# "Related answers" block in the article tail. The rows are copied from the
# answers hub, so no row copy lives here.
#
# Order is rank. A term matches on its own pattern, or, where a second
# pattern is given, only when both fall in the same sentence ("stablecoin"
# alone is in most editions; "stablecoin" beside "yield" is the interest
# question). The last entry is a fallback, used only when the others leave
# room. Two answers are left out on purpose: what-is-agentic-commerce would
# match every page, and what-is-a-forward-deployed-engineer is a role page
# the 2026-09-23 order keeps out of this kind of promotion.
ANSWER_TERMS = [
    ("what-is-x402", r"\bx402\b", None, 0),
    ("what-is-mastercard-agent-pay", r"\bAgent Pay\b", None, 0),
    ("what-is-know-your-agent", r"\bKYA\b|\bKnow Your Agent\b", None, 0),
    ("what-is-universal-commerce-protocol", r"\bUCP\b|\bUniversal Commerce Protocol\b", None, 0),
    ("acp-vs-ap2", r"\bAP2\b|\bACP\b|\bAgent Payments Protocol\b|\bAgentic Commerce Protocol\b", None, 0),
    ("ai-agent-purchase-liability", r"\bliab(?:le|ility)\b|\bwrong thing\b|\bcarries the loss\b", None, re.I),
    ("ai-agent-spending-limits", r"\bspend(?:ing)? (?:limit|cap)s?\b", None, re.I),
    ("how-merchants-detect-ai-agents", r"\bWeb Bot Auth\b|\bTrusted Agent Protocol\b|\bbot detection\b", None, re.I),
    ("do-stablecoins-pay-interest", r"\bstablecoins?\b", r"\b(?:yield|interest)\b", re.I),
    # Amazon the shop, not Amazon Web Services: "Amazon Bedrock" and
    # CloudFront stories are about selling to agents, not agents buying there.
    ("can-ai-agents-shop-on-amazon", r"\bAmazon\b(?! (?:Bedrock|Web Services|Pay)\b)",
     r"\b(?:Muse|Buy for Me|robots\.txt|[Bb]lock(?:s|ed|ing)?|[Ss]hop(?:s|ping)?|Amazon\.com|Rufus|Conditions of Use)\b", 0),
]

# Answer pages also carry fixed sibling links, first in their block, for pairs
# the prose does not name but a reader of one needs the other (review ANS-9:
# Mastercard Agent Pay and KYA never pointed at each other). Editorial, and
# no new claim: each row is the hub's own title and dek.
ANSWER_SIBLINGS = {
    "what-is-agentic-commerce": ("ai-agent-spending-limits", "what-is-x402", "ai-agent-purchase-liability"),
    "what-is-x402": ("why-do-ai-agents-use-stablecoins", "acp-vs-ap2"),
    "why-do-ai-agents-use-stablecoins": ("do-stablecoins-pay-interest", "what-is-x402"),
    "do-stablecoins-pay-interest": ("why-do-ai-agents-use-stablecoins",),
    "what-is-mastercard-agent-pay": ("what-is-know-your-agent",),
    "what-is-know-your-agent": ("what-is-mastercard-agent-pay", "how-merchants-detect-ai-agents"),
    "how-merchants-detect-ai-agents": ("what-is-know-your-agent", "can-ai-agents-shop-on-amazon"),
    "can-ai-agents-shop-on-amazon": ("how-merchants-detect-ai-agents",),
    "acp-vs-ap2": ("what-is-universal-commerce-protocol", "ai-agent-purchase-liability"),
    "what-is-universal-commerce-protocol": ("acp-vs-ap2",),
    "ai-agent-purchase-liability": ("ai-agent-spending-limits", "acp-vs-ap2"),
    "ai-agent-spending-limits": ("ai-agent-purchase-liability", "acp-vs-ap2"),
}
ANSWER_FALLBACK = ("why-do-ai-agents-use-stablecoins", r"\bstablecoins?\b", r"\bagents?\b", re.I)
ANSWER_LINKS_MAX = 3
ANSWER_HREF_RE = re.compile(r'href="(/answers/[a-z0-9-]+/)"')
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def answer_match_at(text: str, sentences: list[tuple[int, str]], term) -> int | None:
    """Where in the text a term first matches, or None."""
    _slug, first, second, flags = term
    if second is None:
        found = re.search(first, text, flags)
        return found.start() if found else None
    for offset, sentence in sentences:
        found = re.search(first, sentence, flags)
        if found and re.search(second, sentence, flags):
            return offset + found.start()
    return None


def answer_links(prose: str, index_rows: dict, exclude: set[str], heading: str,
                 first: tuple[str, ...] = ()) -> str:
    """The generated answers block for one page, or "" when nothing matches.

    `exclude` holds hrefs the page already links (and its own), so a row never
    repeats a link the reader has just passed.
    """
    text = html.unescape(strip_tags(prose))
    text = re.sub(r"\s+", " ", text)
    sentences, offset = [], 0
    for sentence in SENTENCE_SPLIT_RE.split(text):
        start = text.find(sentence, offset)
        sentences.append((start, sentence))
        offset = start + len(sentence)
    exclude = set(exclude) | set(ANSWER_HREF_RE.findall(prose))

    def usable(slug):
        href = "/answers/%s/" % slug
        return href not in exclude and href in index_rows

    hits = []
    for term in ANSWER_TERMS:
        if not usable(term[0]):
            continue
        at = answer_match_at(text, sentences, term)
        if at is not None:
            hits.append((at, term[0]))
    picks = [slug for slug in first if usable(slug)]
    for _at, slug in sorted(hits):
        if slug not in picks:
            picks.append(slug)
    picks = picks[:ANSWER_LINKS_MAX]
    if len(picks) < ANSWER_LINKS_MAX and usable(ANSWER_FALLBACK[0]) and ANSWER_FALLBACK[0] not in picks:
        if answer_match_at(text, sentences, ANSWER_FALLBACK) is not None:
            picks.append(ANSWER_FALLBACK[0])
    if not picks:
        return ""
    rows = block_text("".join(post_row(index_rows["/answers/%s/" % slug]) for slug in picks))
    return "\n".join([
        '  <section class="answer-links" aria-labelledby="answers-h" data-generated="answers">',
        '    <h2 id="answers-h">%s</h2>' % heading,
        '    <div class="postlist">',
        rows,
        "    </div>",
        "  </section>",
    ])


# ------------------------------------------------------------- news editions

# D-2026-09-22c moved the news lane from daily to Tuesday and Friday. Editions
# from 23 September on still copy "Daily brief" from the 19 June structure, so
# the builder relabels their kicker "Brief", which states no cadence. Earlier
# editions keep "Daily brief": they were daily when they ran.
NEWS_CADENCE_CHANGE = dt.date(2026, 9, 23)
NEWS_DAILY_KICKER_RE = re.compile(r"^Daily brief\b")

NEWS_FILE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})-(.+)\.html$")


def news_editions() -> list[dict]:
    editions = []
    for path in sorted((REPO / "news").glob("*.html")):
        match = NEWS_FILE_RE.match(path.name)
        if not match:
            continue
        year, month, day = (int(part) for part in match.groups()[:3])
        editions.append(
            {
                "path": path,
                "date": dt.date(year, month, day),
                "iso": "%04d-%02d-%02d" % (year, month, day),
                "href": "/news/%s" % path.name,
            }
        )
    editions.sort(key=lambda e: e["date"])
    return editions


def human_date(day: dt.date) -> str:
    return "%d %s %d" % (day.day, MONTHS[day.month - 1], day.year)


def short_date(day: dt.date) -> str:
    return "%d %s %d" % (day.day, SHORT_MONTHS[day.month - 1], day.year)


# ------------------------------------------------------------------ renderers

def render_article(path: pathlib.Path, kind: str, ctx: dict) -> str:
    src = path.read_text(encoding="utf-8")
    page = parse_common(path, src)
    head = parse_article_head(src)
    prose = label_citations(promote_headings(block_text(inner(src, "div", "prose")) or ""))

    sources_block = inner(src, "div", "sources") or inner(src, "section", "sources")
    sources_ol = None
    source_count = 0
    if sources_block:
        found = find_block(sources_block, "ol")
        if found:
            sources_ol = sources_block[found[1]:found[2]]
            source_count = len(re.findall(r"<li\b", sources_ol))

    minutes = read_minutes(prose)
    words = word_count(prose)

    crumb_label, crumb_href = ctx["crumb"]
    location = kind

    # ---- dates
    published_iso = None
    date_display = None
    date_attr = None
    day = None
    if kind == "news":
        edition = ctx["edition"]
        day = edition["date"]
        date_attr = edition["iso"]
        date_display = human_date(edition["date"])
        published_iso = keep_time(existing_published(src), day, 8)
        if day >= NEWS_CADENCE_CHANGE:
            head["kicker"] = NEWS_DAILY_KICKER_RE.sub("Brief", head["kicker"])
    else:
        raw = existing_published(src)
        if raw and re.match(r"^\d{4}-\d{2}-\d{2}", raw):
            date_attr = raw[:10]
            day = dt.date.fromisoformat(date_attr)
            date_display = human_date(day)
            # Recipes keep the stamped 09:00: that lane's metadata is frozen.
            published_iso = (
                sitelib.local_iso(day, 9) if kind == "recipes" else keep_time(raw, day, 9)
            )

    # This script does not invent dates. It used to fall back to a hardcoded
    # BUILD_DATE, which pinned both answers pages to "Updated 9 August 2026"
    # for as long as the constant sat there. A page's own datePublished is the
    # only fallback, and a page carrying neither date is an error, not a guess.
    modified = existing_modified(src)
    if not modified:
        if not date_attr:
            try:
                where = path.relative_to(REPO)
            except ValueError:
                where = path
            raise SystemExit(
                "%s carries neither dateModified nor datePublished in its JSON-LD.\n"
                "Add both. This script will not invent a date for it." % where
            )
        modified = date_attr
    if re.match(r"^\d{4}-\d{2}-\d{2}$", modified):
        modified = sitelib.local_iso(dt.date.fromisoformat(modified), 9)

    # A page cannot be modified before it was published. A gate on the site
    # desk's own lanes; a warning on news, whose dates the news desk writes
    # (a red --check would stop its lane over one metadata field).
    moment_modified = sitelib.parse_iso(modified or "")
    moment_published = sitelib.parse_iso(published_iso or "")
    if moment_modified and moment_published and moment_modified < moment_published:
        line = "%s: dateModified %s is before datePublished %s" % (
            rel_name(path), modified, published_iso)
        if kind in ("blog", "answers", "film"):
            GATE_FAILURES.append(line)
        else:
            warn("%s pages modified before they were published" % kind, line)

    page["published_iso"] = published_iso
    page["modified_iso"] = modified
    page["location"] = location
    page["og_type"] = "article"

    # ---- share card
    if kind == "news" and page["og_image"] == DEFAULT_OG:
        warn("news pages falling back to the default share card", rel_name(path))
    if kind == "recipes" and page["og_image"] == DEFAULT_OG:
        # A payments card on a recipe is off-topic. Pages with their own photo
        # keep it; the rest get the food-neutral card.
        page["og_image"] = RECIPES_OG
    if kind == "recipes":
        # Live for Joseph, out of search. follow, so a crawler that lands on
        # one still reads the links. robots.txt must not block recipes/, or
        # the noindex is never read.
        page["robots"] = ROBOTS_NOINDEX

    if kind in ("news", "blog", "answers", "film"):
        # Not recipes/: that lane is frozen, words and metadata, and noindex.
        # News is included because the fit only ever removes branding, never
        # a word the news desk wrote, and without it a news title whose words
        # fit would fail today's gate on the suffix alone.
        page["title"] = fit_title(page["title"])
        page["og_title"] = share_title(page["title"])
        check_lengths(page, kind, day, ctx["today"])

    # ---- schema
    if kind in ("answers", "recipes"):
        # The answers @graph (DefinedTerm + FAQPage + BreadcrumbList) is the
        # best-built schema on the site. It is lifted through untouched.
        # Recipes joined it 2026-08-30: their @graph carries Recipe (or Article
        # where no photo exists) plus BreadcrumbList and FAQPage, generated per
        # page, and rebuilding it here would silently drop the FAQPage node.
        existing = re.search(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>', src, re.S
        )
        page["jsonld"] = (
            normalise_jsonld(existing.group(1), kind, page, head, crumb_label, crumb_href)
            if existing
            else ""
        )
    else:
        page["jsonld"] = article_jsonld(
            kind, page, head, published_iso, modified, words, crumb_label, crumb_href
        )

    # ---- article head
    meta_bits = ['<span class="byline">Joseph Bankole</span>']
    if kind == "answers":
        # An answers page shows when it was last revised, so the label is built
        # from dateModified. Building it from datePublished, as this did until
        # 2026-08-15, published a publication date under an "Updated" label.
        updated_attr = modified[:10]
        meta_bits.append(
            '<time datetime="%s">Updated %s</time>'
            % (updated_attr, human_date(dt.date.fromisoformat(updated_attr)))
        )
    elif date_attr and date_display:
        meta_bits.append('<time datetime="%s">%s</time>' % (date_attr, date_display))
    meta_bits.append("<span>%d min read</span>" % minutes)
    if source_count:
        meta_bits.append(
            "<span>%d source%s</span>" % (source_count, "" if source_count == 1 else "s")
        )
    topic = topic_span(head["meta_spans"])
    if topic:
        meta_bits.append("<span>%s</span>" % topic)

    parts = [
        '<main id="main">',
        '<article class="article">',
        '  <header class="article-head wrap">',
        '    <nav class="crumbs" aria-label="Breadcrumb">'
        '<a href="/">Home</a> <span aria-hidden="true">&rsaquo;</span> '
        '<a href="%s">%s</a></nav>' % (crumb_href, crumb_label),
    ]
    if head["kicker"]:
        parts.append('    <span class="index">%s</span>' % head["kicker"])
    parts.append("    <h1>%s</h1>" % head["h1"])
    if head["standfirst"]:
        parts.append('    <p class="standfirst">%s</p>' % head["standfirst"])
    parts.append('    <p class="article-meta">%s</p>' % "".join(meta_bits))
    parts.append("  </header>")
    parts.append("")
    parts.append('  <div class="article-body wrap">')
    parts.append('    <div class="prose">')
    parts.append(prose)
    parts.append("    </div>")
    if sources_ol:
        parts.append('    <section class="sources" aria-labelledby="sources-h">')
        parts.append('      <h2 id="sources-h">Sources</h2>')
        parts.append("      <ol>%s</ol>" % sources_ol)
        parts.append("    </section>")
    parts.append("  </div>")
    parts.append("</article>")
    parts.append("")
    parts.append('<div class="article-tail wrap">')

    # ---- pager: news editions and blog posts both read in both directions
    pager = ctx.get("pager")
    if pager and (pager["prev"] or pager["next"]):
        noun = "edition" if kind == "news" else "post"
        parts.append(
            '  <nav class="pager" aria-label="Neighbouring %ss">' % noun
        )
        if pager["prev"]:
            parts.append(
                '    <a class="pager-prev" href="%s"><span class="pager-dir">'
                "&larr; Earlier %s</span><span class=\"pager-ttl\">%s</span>"
                '<span class="pager-date">%s</span></a>'
                % (pager["prev"]["href"], noun, pager["prev"]["title"], pager["prev"]["date"])
            )
        if pager["next"]:
            parts.append(
                '    <a class="pager-next" href="%s"><span class="pager-dir">'
                "Later %s &rarr;</span><span class=\"pager-ttl\">%s</span>"
                '<span class="pager-date">%s</span></a>'
                % (pager["next"]["href"], noun, pager["next"]["title"], pager["next"]["date"])
            )
        parts.append("  </nav>")

    # ---- related
    # Rows a human picked are lifted and kept. Rows this script generated carry
    # data-generated, so the next run regenerates them rather than freezing
    # them as if someone had chosen them.
    related_rows = ctx.get("related_rows")
    related_heading = ctx["related_heading"]
    generated = related_rows is not None
    if related_rows is None:
        found = find_block(src, "section", "related") or find_block(src, "div", "related")
        block = src[found[0]:found[3]] if found else ""
        if block and "data-generated" not in block[: block.index(">") + 1]:
            related_rows = inner(block, "div", "postlist")
            if related_rows:
                related_rows = block_text(related_rows)
        if not related_rows and ctx.get("fallback_rows"):
            related_rows = ctx["fallback_rows"]
            related_heading = ctx["fallback_heading"]
            generated = True
    if related_rows:
        parts.append(
            '  <section class="related" aria-labelledby="related-h"%s>'
            % (' data-generated="latest"' if generated and kind != "news" else "")
        )
        parts.append('    <h2 id="related-h">%s</h2>' % related_heading)
        parts.append('    <div class="postlist">')
        parts.append(related_rows)
        parts.append("    </div>")
        parts.append("  </section>")

    # ---- related answers, generated from the page's own prose (never recipes)
    if kind in ("news", "blog", "answers") and ctx.get("answer_index"):
        own = {"/answers/%s/" % path.parent.name} if kind == "answers" else set()
        already = set(ANSWER_HREF_RE.findall(related_rows or ""))
        block = answer_links(
            prose, ctx["answer_index"], own | already,
            "More answers" if kind == "answers" else "Related answers",
            ANSWER_SIBLINGS.get(path.parent.name, ()) if kind == "answers" else (),
        )
        if block:
            parts.append(block)

    if kind == "recipes":
        # Founder, 2026-09-23: "recipes are for me to have access to". Decision
        # 6 of the 2026-09-22 review is settled: a recipe ends on the hubs it
        # sits in and the recipes index, with no newsletter band, no call to
        # action and no links out to the rest of the site.
        parts.append(indent(recipe_links(ctx.get("recipe_hubs", []), ctx.get("recipe_total", 0)), 2))
    else:
        parts.append(indent(subscribe_block("article", "%s-article" % kind, kind), 2))
        parts.append(indent(HUBLINKS, 2))
    parts.append("</div>")
    parts.append("</main>")

    return document(page, "\n".join(parts))


def label_citations(prose: str) -> str:
    """Give each [n] citation link an accessible name.

    The visible text is only "[1]", so a screen reader's link list read out a
    column of bracketed numbers. The author's text is untouched; the label is
    an attribute on the same anchor, added once.
    """
    return re.sub(
        r"<a\b((?:(?!aria-label=)[^>])*)>\[(\d+)\]</a>",
        r'<a\1 aria-label="Source \2">[\2]</a>',
        prose,
    )


def recipe_links(hubs: list[dict], total: int) -> str:
    rows = [
        '  <a href="%s"><span class="hl-t">%s</span><span class="hl-d">%d recipe%s</span></a>'
        % (hub["href"], hub["name"], hub["count"], "" if hub["count"] == 1 else "s")
        for hub in hubs
    ]
    rows.append(
        '  <a href="/recipes/"><span class="hl-t">All recipes</span>'
        '<span class="hl-d">%d recipes</span></a>' % total
    )
    return (
        '<nav class="hublinks" aria-label="More recipes">\n%s\n</nav>' % "\n".join(rows)
    )


def normalise_jsonld(raw: str, kind: str, page: dict, head: dict,
                     crumb_label: str, crumb_href: str) -> str:
    """Tidy a lifted answers or recipes @graph without rebuilding it.

    Four repairs, nothing else changes:
      - every bare author {"@id": ".../#person"} is written out in full;
      - recipeCategory comes off nodes typed Article (it is a Recipe property,
        and the pages without a photo are typed Article);
      - a graph with no BreadcrumbList gets one. The answers desk wrote
        what-is-mastercard-agent-pay with a FAQPage only, and this script
        lifted answers JSON-LD verbatim, so nothing ever added it;
      - a "What is X?" answers page with no DefinedTerm node gets one
        (2026-09-30, review ANS-14 / RB-27). Only two of the six had one, so
        the hub's DefinedTermSet listed two terms. The node is built from the
        page's own h1 and standfirst: the name is the h1 less "What is" and
        the question mark, a bracketed acronym becomes alternateName, and the
        description is the standfirst's opening definition, one or two
        sentences, stopping before the first sentence that carries a date so
        dated news never lands in the schema. Hand-written nodes are kept.
    """
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as err:
        warn("JSON-LD that does not parse (left as written)", "%s: %s" % (rel_name(page["path"]), err))
        return raw

    def fix(node):
        if isinstance(node, dict):
            author = node.get("author")
            if isinstance(author, dict) and author.get("@id") == PERSON_ID and set(author) <= {"@id", "@type", "name", "url"}:
                node["author"] = dict(PERSON)
            if node.get("@type") == "Article":
                node.pop("recipeCategory", None)
            for value in node.values():
                fix(value)
        elif isinstance(node, list):
            for value in node:
                fix(value)

    fix(data)
    graph = data.get("@graph") if isinstance(data, dict) else None
    if isinstance(graph, list) and not any(
        isinstance(node, dict) and node.get("@type") == "BreadcrumbList" for node in graph
    ):
        name = html.unescape(strip_tags(head["h1"])).strip() or html.unescape(page["og_title"])
        graph.append(
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Home", "item": "%s/" % SITE},
                    {"@type": "ListItem", "position": 2, "name": html.unescape(crumb_label), "item": SITE + crumb_href},
                    {"@type": "ListItem", "position": 3, "name": name, "item": page["canonical"]},
                ],
            }
        )
    if (
        isinstance(graph, list)
        and kind == "answers"
        and page["path"].parent.name.startswith("what-is-")
        and not any(isinstance(node, dict) and node.get("@type") == "DefinedTerm" for node in graph)
    ):
        term = defined_term_node(head, page)
        if term:
            graph.insert(0, term)
    return json.dumps(data, indent=2, ensure_ascii=False).replace("</", "<\\/")


DATED_SENTENCE_RE = re.compile(
    r"\b(?:19|20)\d{2}\b|\b(?:%s)\b" % "|".join(MONTHS)
)


def defined_term_node(head: dict, page: dict) -> dict | None:
    """A DefinedTerm for a "What is X?" answers page, from its h1 and standfirst."""
    h1 = html.unescape(strip_tags(head.get("h1") or "")).strip()
    found = re.match(r"^What is (?:(?:a|an|the) )?(.+?)\??$", h1, re.I)
    standfirst = html.unescape(strip_tags(head.get("standfirst") or "")).strip()
    if not found or not standfirst:
        return None
    name = found.group(1).strip()
    node = {"@type": "DefinedTerm", "name": name}
    acronym = re.match(r"^(.+?)\s*\(([A-Za-z0-9]+)\)$", name)
    if acronym:
        node["name"] = acronym.group(1).strip()
        node["alternateName"] = acronym.group(2)
    kept = []
    for sentence in SENTENCE_SPLIT_RE.split(standfirst)[:2]:
        if DATED_SENTENCE_RE.search(sentence):
            break
        kept.append(sentence)
    if not kept:
        return None
    node["description"] = " ".join(kept)
    node["inDefinedTermSet"] = "%s/answers/" % SITE
    node["url"] = page["canonical"]
    return node


def indent(block: str, spaces: int) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line for line in block.split("\n"))


def article_jsonld(kind, page, head, published, modified, words, crumb_label, crumb_href) -> str:
    schema_type = "NewsArticle" if kind == "news" else "BlogPosting"
    article = {
        "@type": schema_type,
        "headline": html.unescape(strip_tags(head["h1"])).rstrip("."),
        "description": html.unescape(page.get("og_description") or page.get("description") or ""),
        "image": [page["og_image"]],
        "author": {
            "@type": "Person",
            "name": "Joseph Bankole",
            "@id": "%s/#person" % SITE,
            "url": "%s/" % SITE,
        },
        "publisher": {
            "@type": "Organization",
            "name": "Joseph Bankole",
            "url": "%s/" % SITE,
            "logo": {"@type": "ImageObject", "url": "%s/apple-touch-icon.png" % SITE},
        },
        "wordCount": words,
        "inLanguage": "en",
        "isPartOf": {"@id": "%s/#website" % SITE},
        "mainEntityOfPage": {"@type": "WebPage", "@id": page["canonical"]},
    }
    if published:
        article["datePublished"] = published
    article["dateModified"] = modified
    article["articleSection"] = (
        "Agentic commerce" if kind == "news"
        else "Film and TV" if kind == "film"
        else "Payments and applied AI"
    )
    crumbs = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": "%s/" % SITE},
            {
                "@type": "ListItem",
                "position": 2,
                "name": html.unescape(crumb_label),
                "item": SITE + crumb_href,
            },
            {
                "@type": "ListItem",
                "position": 3,
                "name": html.unescape(strip_tags(head["h1"])).rstrip("."),
                "item": page["canonical"],
            },
        ],
    }
    graph = {"@context": "https://schema.org", "@graph": [article, crumbs]}
    return json.dumps(graph, indent=2, ensure_ascii=False)


def render_hub(path: pathlib.Path, kind: str, crumb: tuple[str, str],
               recipe_total: int = 0) -> str:
    src = path.read_text(encoding="utf-8")
    page = parse_common(path, src)
    head = parse_article_head(src)
    page["location"] = kind
    page["og_type"] = "website"
    if kind == "recipes" and page["og_image"] == DEFAULT_OG:
        page["og_image"] = RECIPES_OG
    if kind == "recipes":
        page["robots"] = ROBOTS_NOINDEX

    listing = None
    found = find_block(src, "div", "postlist")
    if found:
        listing = block_text(src[found[1]:found[2]])

    tail_note = re.search(
        r'<p style="margin-top:28px">(.*?)</p>|<p class="hub-note">(.*?)</p>', src, re.S
    )
    note = None
    if tail_note:
        note = (tail_note.group(1) or tail_note.group(2) or "").strip()

    # Machine-readable dates on every row of every index.
    if listing and kind == "news":
        def stamp(match):
            label = match.group(1).strip()
            iso = index_date_iso(label)
            return (
                '<time class="date" datetime="%s">%s</time>' % (iso, label)
                if iso
                else '<span class="date">%s</span>' % label
            )

        listing = re.sub(r'<(?:span|time)[^>]*class="date"[^>]*>(.*?)</(?:span|time)>',
                         stamp, listing)
        listing = group_by_month(listing)

    count = len(re.findall(r'class="post-row"', listing or ""))

    parts = [
        '<main id="main">',
        '  <header class="article-head wrap">',
        '    <nav class="crumbs" aria-label="Breadcrumb">'
        '<a href="/">Home</a> <span aria-hidden="true">&rsaquo;</span> '
        "<span aria-current=\"page\">%s</span></nav>" % crumb[0],
        '    <span class="index">%s</span>' % (head["kicker"] or crumb[0]),
        "    <h1>%s</h1>" % head["h1"],
    ]
    if head["standfirst"]:
        parts.append('    <p class="standfirst">%s</p>' % head["standfirst"])
    if count:
        parts.append(
            '    <p class="article-meta"><span>%d %s</span></p>'
            % (count, {"news": "editions", "blog": "posts", "answers": "definitions",
                       "recipes": "recipes"}[kind])
        )
    if kind == "news":
        # One link per month heading, so a phone reader can skip the 40-screen
        # scroll to reach July (UX-11). Built from the headings group_by_month
        # wrote, so the strip and the list cannot disagree.
        months = re.findall(r'<h2 class="listhead" id="(m-[\w-]+)">([^<]+)</h2>', listing or "")
        if len(months) > 1:
            parts.append(
                '    <nav class="monthjump" aria-label="Jump to a month">%s</nav>'
                % "".join('<a href="#%s">%s</a>' % (anchor, label) for anchor, label in months)
            )
    parts.append("  </header>")
    parts.append("")
    parts.append('  <div class="article-body wrap">')
    parts.append('    <div class="postlist">')
    parts.append(listing or "")
    parts.append("    </div>")
    if note:
        parts.append('    <p class="hub-note">%s</p>' % note)
    parts.append("  </div>")
    parts.append("")
    if kind == "recipes":
        # A recipe sub-hub links back to the recipes index and nothing else.
        # The index itself needs no tail: its breadcrumb already goes home.
        if path.parent.name != "recipes":
            parts.append('<div class="article-tail wrap">')
            parts.append(indent(recipe_links([], recipe_total), 2))
            parts.append("</div>")
    else:
        parts.append('<div class="article-tail wrap">')
        parts.append(indent(subscribe_block("hub", "%s-hub" % kind), 2))
        parts.append(indent(HUBLINKS, 2))
        parts.append("</div>")
    parts.append("</main>")

    page["jsonld"] = hub_jsonld(page, head, crumb, kind, listing)
    return document(page, "\n".join(parts))


HUB_TTL_RE = re.compile(r'<span class="ttl">(.*?)(?:<span>|</span>)', re.S)


def hub_items(listing: str | None) -> list[tuple[str, str]]:
    """(href, title) for every row on a hub, in the order the hub shows them.

    Row by row, so a row with no dek (the recipe hubs have none) cannot pair
    one row's href with the next row's title.
    """
    items = []
    for row in HUB_ROW_RE.finditer(listing or ""):
        href = re.search(r'href="([^"]+)"', row.group(0))
        ttl = HUB_TTL_RE.search(row.group(0))
        if href and ttl:
            items.append((href.group(1), html.unescape(strip_tags(ttl.group(1))).strip()))
    return items


def defined_terms() -> list[dict]:
    """The answers pages whose own JSON-LD defines a term, for the hub's set.

    Only these, not every answers row: most rows are questions ("Can AI agents
    shop on Amazon?"), and a question is not a defined term.
    """
    terms = []
    for path in sorted((REPO / "answers").glob("*/index.html")):
        found = re.search(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>',
            path.read_text(encoding="utf-8"), re.S,
        )
        try:
            data = json.loads(found.group(1)) if found else {}
        except json.JSONDecodeError:
            continue
        nodes = data.get("@graph", [data]) if isinstance(data, dict) else data
        for node in nodes if isinstance(nodes, list) else []:
            if isinstance(node, dict) and node.get("@type") == "DefinedTerm" and node.get("url"):
                terms.append({"@type": "DefinedTerm", "name": node.get("name", ""), "url": node["url"]})
    return terms


def hub_jsonld(page, head, crumb, kind, listing=None) -> str:
    """CollectionPage and BreadcrumbList for a hub, generated on every run.

    The answers hub used to keep its hand-written block, a DefinedTermSet
    listing 2 of 13 answers that nothing ever updated. It is now generated
    like the others: typed CollectionPage and DefinedTermSet under the same
    @id, so the two answers pages that point inDefinedTermSet at /answers/
    still resolve. The news, blog and answers hubs carry an ItemList of their
    rows. Recipe hubs do not: that lane is frozen and out of search.
    """
    collection = {
        "@type": ["CollectionPage", "DefinedTermSet"] if kind == "answers" else "CollectionPage",
        "@id": page["canonical"],
        "name": html.unescape(strip_tags(head["h1"])).rstrip("."),
        "description": html.unescape(page.get("description") or ""),
        "url": page["canonical"],
        "inLanguage": "en",
        "isPartOf": {"@id": "%s/#website" % SITE},
        "author": dict(PERSON),
    }
    if kind == "answers":
        terms = defined_terms()
        if terms:
            collection["hasDefinedTerm"] = terms
    items = hub_items(listing) if kind in ("news", "blog", "answers") else []
    if items:
        collection["mainEntity"] = {
            "@type": "ItemList",
            "numberOfItems": len(items),
            "itemListElement": [
                {"@type": "ListItem", "position": i + 1, "url": SITE + href, "name": name}
                for i, (href, name) in enumerate(items)
            ],
        }
    graph = {
        "@context": "https://schema.org",
        "@graph": [
            collection,
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Home", "item": "%s/" % SITE},
                    {"@type": "ListItem", "position": 2, "name": crumb[0], "item": page["canonical"]},
                ],
            },
        ],
    }
    return json.dumps(graph, indent=2, ensure_ascii=False)


HUB_ROW_RE = re.compile(r'[ \t]*<a class="post-row"[^>]*>.*?</a>', re.S)


def group_by_month(listing: str) -> str:
    """The news hub, newest month first, each month under its own h2.

    88 editions in one flat list ran to 40 phone screens with no heading
    between the h1 and the footer. Rows are re-sorted by their own datetime
    and re-grouped on every run, so a row the desk prepends anywhere in the
    list lands in the right month. h2.listhead is the class the recipe hubs
    already style for in-list headings.
    """
    rows = []
    for position, match in enumerate(HUB_ROW_RE.finditer(listing)):
        text = match.group(0).strip()
        stamp = re.search(r'datetime="(\d{4}-\d{2}-\d{2})"', text)
        if not stamp:
            href = re.search(r'href="/news/(\d{4}-\d{2}-\d{2})-', text)
            stamp = href
        rows.append((stamp.group(1) if stamp else "", position, text))
    if not rows:
        return listing
    rows.sort(key=lambda row: (row[0], -row[1]), reverse=True)
    out = []
    current = None
    for iso, _, text in rows:
        month = iso[:7]
        if month != current:
            current = month
            if iso:
                label = "%s %s" % (MONTHS[int(iso[5:7]) - 1], iso[:4])
                out.append('      <h2 class="listhead" id="m-%s">%s</h2>' % (month, label))
            else:
                out.append('      <h2 class="listhead" id="m-undated">Undated</h2>')
        out.append("      " + text)
    return block_text("\n".join(out))


INDEX_DATE_RE = re.compile(r"^(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})$")


def index_date_iso(label: str) -> str | None:
    match = INDEX_DATE_RE.match(label.strip())
    if not match:
        return None
    day, mon, year = match.groups()
    if mon not in SHORT_MONTHS:
        return None
    return "%s-%02d-%02d" % (year, SHORT_MONTHS.index(mon) + 1, int(day))


def render_doc(path: pathlib.Path, location: str) -> str:
    """Prose page with no conversion furniture (privacy)."""
    src = path.read_text(encoding="utf-8")
    page = parse_common(path, src)
    head = parse_article_head(src)
    page["location"] = location
    prose = promote_headings(block_text(inner(src, "div", "prose")) or "")
    page["jsonld"] = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "WebPage",
            "@id": page["canonical"],
            "name": html.unescape(strip_tags(head["h1"])).rstrip("."),
            "url": page["canonical"],
            "inLanguage": "en",
            "isPartOf": {"@id": "%s/#website" % SITE},
        },
        indent=2,
        ensure_ascii=False,
    )
    parts = [
        '<main id="main">',
        '<article class="article">',
        '  <header class="article-head wrap">',
        '    <nav class="crumbs" aria-label="Breadcrumb">'
        '<a href="/">Home</a> <span aria-hidden="true">&rsaquo;</span> '
        '<span aria-current="page">Privacy</span></nav>',
        '    <span class="index">%s</span>' % (head["kicker"] or "Privacy"),
        "    <h1>%s</h1>" % head["h1"],
    ]
    if head["standfirst"]:
        parts.append('    <p class="standfirst">%s</p>' % head["standfirst"])
    if head["meta_spans"]:
        parts.append(
            '    <p class="article-meta">%s</p>'
            % "".join("<span>%s</span>" % s for s in head["meta_spans"])
        )
    parts += [
        "  </header>",
        "",
        '  <div class="article-body wrap">',
        '    <div class="prose">',
        prose,
        "    </div>",
        "  </div>",
        "</article>",
        '<div class="article-tail wrap">',
        indent(HUBLINKS, 2),
        "</div>",
        "</main>",
    ]
    return document(page, "\n".join(parts))


def render_404(path: pathlib.Path, latest_rows: str) -> str:
    """The not-found page, in the same shell as everything else.

    It used to be a centred card with one link home: no nav, no <main>, no
    footer and no analytics.js, so a broken inbound link was a dead end and was
    never recorded. Its own copy (kicker, headline, line, button) is lifted and
    kept; the shell, the latest editions and the section links are added.
    It stays noindex and carries no share-card metadata.
    """
    src = path.read_text(encoding="utf-8")
    page = parse_common(path, src)
    page["location"] = "404"
    page["robots"] = meta_content(src, "name", "robots") or "noindex"
    page["social"] = False
    page["jsonld"] = ""

    body = src[src.find("<body"):] if "<body" in src else src
    kicker = re.search(r'<span class="index"[^>]*>(.*?)</span>', body, re.S)
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.S)
    after_h1 = body[h1.end():] if h1 else body
    line = re.search(r'<p class="standfirst">(.*?)</p>', after_h1, re.S) or re.search(
        r"<p\b[^>]*>(?!\s*<a)(.*?)</p>", after_h1, re.S
    )
    button = re.search(r'<a class="btn" href="/">(.*?)</a>', body, re.S)

    parts = [
        '<main id="main">',
        '  <header class="article-head wrap">',
        '    <span class="index">%s</span>' % (kicker.group(1).strip() if kicker else "Error 404"),
        "    <h1>%s</h1>" % (h1.group(1).strip() if h1 else "Not found"),
    ]
    if line:
        parts.append('    <p class="standfirst">%s</p>' % line.group(1).strip())
    parts += [
        "  </header>",
        "",
        '  <div class="article-body wrap">',
        '    <p><a class="btn" href="/">%s</a></p>' % (button.group(1).strip() if button else "Back to home"),
        "  </div>",
        "",
        '<div class="article-tail wrap">',
        '  <section class="related" aria-labelledby="related-h">',
        '    <h2 id="related-h">Latest from the desk</h2>',
        '    <div class="postlist">',
        latest_rows,
        "    </div>",
        "  </section>",
        indent(HUBLINKS, 2),
        "</div>",
        "</main>",
    ]
    return document(page, "\n".join(parts))


def cap_teaser(src: str) -> str:
    """Hold the homepage news teaser at TEASER_MAX rows, newest kept.

    It was cut from 36 rows to 6 on 2026-08-24 and grew back to 17, one row a
    day, because the daily desk prepends a row and nothing ever took one away.
    """
    section = find_block(src, "section")
    start = 0
    while section:
        opening = src[section[0]:section[1]]
        if 'id="news"' in opening:
            break
        start = section[3]
        section = find_block(src, "section", start=start)
    if not section:
        return src
    region = src[section[1]:section[2]]
    rows = list(re.finditer(r'[ \t]*<a class="post-row"[^>]*>.*?</a>\n?', region, re.S))
    if len(rows) <= TEASER_MAX:
        return src
    GATE_FAILURES.append(
        "index.html: homepage news teaser holds %d rows (max %d)" % (len(rows), TEASER_MAX)
    )

    def stamp(match):
        found = re.search(r'datetime="(\d{4}-\d{2}-\d{2})"', match.group(0)) or re.search(
            r'href="/news/(\d{4}-\d{2}-\d{2})-', match.group(0)
        )
        return found.group(1) if found else ""

    ranked = sorted(range(len(rows)), key=lambda i: (stamp(rows[i]), -i), reverse=True)
    drop = set(ranked[TEASER_MAX:])
    for i in sorted(drop, reverse=True):
        region = region[: rows[i].start()] + region[rows[i].end():]
    return src[: section[1]] + region + src[section[2]:]


# The homepage answers teaser (2026-09-30, review SEO-4 / ANS-9). Its heading
# is hand-written in index.html; its rows are rebuilt from the answers hub on
# every run, so a retitled answer never goes stale on the homepage. These are
# the picks, in order: the cornerstone definition, then the three answers the
# news brief raises most. A pick missing from the hub is skipped and the gap
# filled from the hub's own order, so the row count holds.
HOME_ANSWER_PICKS = (
    "/answers/what-is-agentic-commerce/",
    "/answers/ai-agent-purchase-liability/",
    "/answers/what-is-x402/",
    "/answers/can-ai-agents-shop-on-amazon/",
)
HOME_ANSWER_SKIP = {"/answers/what-is-a-forward-deployed-engineer/"}


def home_answers(src: str, index_rows: dict) -> str:
    """Rebuild the rows of the homepage's answers teaser, if it has one."""
    section = find_block(src, "section")
    while section and 'id="answers"' not in src[section[0]:section[1]]:
        section = find_block(src, "section", start=section[3])
    if not section or not index_rows:
        return src
    region = src[section[1]:section[2]]
    listing = find_block(region, "div", "postlist")
    if not listing:
        return src
    picks = [href for href in HOME_ANSWER_PICKS if href in index_rows]
    for href in index_rows:
        if len(picks) >= len(HOME_ANSWER_PICKS):
            break
        if href not in picks and href not in HOME_ANSWER_SKIP:
            picks.append(href)
    rows = "".join(post_row(index_rows[href]) for href in picks)
    # post_row indents for the article tail; the homepage sits two spaces out.
    rows = "\n".join(line[2:] if line.startswith("  ") else line for line in rows.split("\n"))
    region = region[: listing[1]] + "\n" + rows + "    " + region[listing[2]:]
    return src[: section[1]] + region + src[section[2]:]


def shell_pass(path: pathlib.Path, location: str, nav_root: str = "/",
               answer_index: dict | None = None) -> str:
    """Swap the nav and footer on a bespoke page without touching its body.

    Two exceptions, both on the homepage: the news teaser is capped, and the
    answers teaser's rows are rebuilt from the answers hub.
    """
    src = path.read_text(encoding="utf-8")
    if path.name == "index.html" and path.parent == REPO:
        src = cap_teaser(src)
        src = home_answers(src, answer_index or {})
    rel = path.relative_to(REPO).as_posix()
    if rel in VIDEO_PAGES:
        src = fill_videos(src)

    found = find_block(src, "nav", "nav")
    if found:
        src = src[: found[0]] + nav_block(location, nav_root) + src[found[3]:]

    found = find_block(src, "footer")
    if found:
        src = src[: found[0]] + footer_block(location) + src[found[3]:]

    if 'class="skip"' not in src:
        src = src.replace("<body>\n", '<body>\n<a class="skip" href="#main">Skip to content</a>\n', 1)

    src = re.sub(
        r'<meta name="theme-color" content="[^"]*" />',
        '<meta name="theme-color" content="#04123F" />',
        src,
    )
    if 'className+=" js"' not in src:
        src = src.replace(
            '<link rel="stylesheet" href="/assets/style.css" />',
            '<link rel="stylesheet" href="/assets/style.css" />\n'
            '<script>document.documentElement.className+=" js";</script>',
            1,
        )
    return with_csp(src, video=rel in VIDEO_PAGES)


# ------------------------------------------------------------ Film & TV videos
#
# The @jobankole channel on the Film & TV page (founder, 3 Dec 2026: "videos
# linking to his @jobankole YouTube channel, the same way thearchv.ca links to its
# YouTube"). tools/fetch-videos.py is the only step that touches the network; it
# writes tools/data/videos.json and mirrors thumbnails to assets/videos/. This
# renders that snapshot between the two markers below. A snapshot older than
# VIDEO_MAX_AGE_DAYS renders nothing (YouTube asks for stored data to be
# refreshed within 30 days), and no view count is ever shown.

VIDEO_SNAPSHOT = REPO / "tools" / "data" / "videos.json"
VIDEO_START = "<!--jb:videos-->"
VIDEO_END = "<!--/jb:videos-->"
VIDEO_SHOW = {"long": 6, "shorts": 8}
VIDEO_MAX_AGE_DAYS = 30


def video_card(v: dict, kind: str) -> str:
    try:
        day = dt.date.fromisoformat(v["published"][:10])
        date = '<time class="video-card__date" datetime="%s">%s</time>' % (day.isoformat(), short_date(day))
    except (KeyError, ValueError):
        date = ""
    title = html.escape(v["title"], quote=False)
    return (
        '<article class="video-card video-card--%s" data-video-id="%s">\n'
        '  <a class="video-card__link" data-video-play href="%s" target="_blank" rel="noopener">\n'
        '    <span class="video-card__media"><img src="%s" alt="" width="%d" height="%d" loading="lazy" decoding="async" />'
        '<span class="video-card__play" aria-hidden="true"></span></span>\n'
        '    <span class="video-card__body"><span class="video-card__title">%s</span>%s</span>\n'
        "  </a>\n"
        "</article>"
        % (kind, esc_attr(v["id"]), esc_attr(v["url"]), esc_attr(v["thumb"]),
           v.get("thumbWidth", 800), v.get("thumbHeight", 450), title, date)
    )


def render_videos() -> str:
    if not VIDEO_SNAPSHOT.exists():
        warn("video snapshot", "tools/data/videos.json is missing; run tools/fetch-videos.py")
        return ""
    data = json.loads(VIDEO_SNAPSHOT.read_text(encoding="utf-8"))
    try:
        fetched = dt.datetime.fromisoformat(data["fetchedAt"].replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return ""
    if (dt.datetime.now(dt.timezone.utc) - fetched).days > VIDEO_MAX_AGE_DAYS:
        warn("video snapshot", "tools/data/videos.json is older than %d days; the block is left out"
             % VIDEO_MAX_AGE_DAYS)
        return ""
    groups = []
    for kind, label in (("long", "Episodes"), ("shorts", "Shorts")):
        items = [v for v in data.get(kind, []) if (REPO / v["thumb"].lstrip("/")).exists()][:VIDEO_SHOW[kind]]
        if not items:
            continue
        cards = "\n".join(indent(video_card(v, kind), 6) for v in items)
        groups.append(
            '<div class="videos__group">\n'
            '    <h3 class="videos__label">%s</h3>\n'
            '    <div class="videos__list videos__list--%s">\n%s\n    </div>\n'
            "  </div>" % (label, kind, cards)
        )
    if not groups:
        return ""
    return (
        '<section class="videos" id="videos" aria-labelledby="videos-title" data-embed-origin="%s">\n'
        '  <div class="videos__head">\n'
        '    <h2 id="videos-title">Latest from the channel</h2>\n'
        '    <a class="videos__more" href="%s" target="_blank" rel="noopener">More on YouTube &rarr;</a>\n'
        "  </div>\n"
        "  %s\n"
        "</section>" % (FRAME_ORIGIN, JOBANKOLE_YT, "\n  ".join(groups))
    )


def fill_videos(src: str) -> str:
    start, end = src.find(VIDEO_START), src.find(VIDEO_END)
    if start == -1 or end == -1 or end < start:
        GATE_FAILURES.append("film-tv/index.html: the %s ... %s markers are missing" % (VIDEO_START, VIDEO_END))
        return src
    block = render_videos()
    inner = "\n" + indent(block, 4) + "\n    " if block else "\n    "
    return src[: start + len(VIDEO_START)] + inner + src[end:]


# ---------------------------------------------------------------------- main

def blog_posts(folder: str = "blog") -> list[dict]:
    """Every post in a folder (blog/, film-tv/) with its publication date, oldest first."""
    posts = []
    for path in sorted((REPO / folder).glob("*.html")):
        if path.name == "index.html":
            continue
        raw = existing_published(path.read_text(encoding="utf-8")) or ""
        day = dt.date.fromisoformat(raw[:10]) if re.match(r"^\d{4}-\d{2}-\d{2}", raw) else None
        posts.append({"path": path, "date": day, "href": "/%s/%s" % (folder, path.name)})
    posts.sort(key=lambda p: (p["date"] or dt.date.min, p["path"].name))
    return posts


def recipe_hub_map() -> tuple[dict[str, list[dict]], int]:
    """recipe href -> the hubs that list it, cuisine hubs before course hubs."""
    cuisine = ("trinidadian", "nigerian")
    order = [h for h in RECIPE_HUBS if h in cuisine] + [h for h in RECIPE_HUBS if h not in cuisine]
    membership: dict[str, list[dict]] = {}
    for slug in order:
        hub = REPO / "recipes" / slug / "index.html"
        if not hub.exists():
            continue
        src = hub.read_text(encoding="utf-8")
        name = tag_text(inner(src, "header", "article-head") or src, "h1") or slug
        hrefs = []
        for href in re.findall(r'<a class="post-row" href="([^"]+)"', src):
            if href not in hrefs:
                hrefs.append(href)
        entry = {"href": "/recipes/%s/" % slug, "name": strip_tags(name).strip(), "count": len(hrefs)}
        for href in hrefs:
            membership.setdefault(href, []).append(entry)
    total = sum(
        1 for path in (REPO / "recipes").glob("*/index.html") if path.parent.name not in RECIPE_HUBS
    )
    return membership, total


SITEMAP_RECIPE_RE = re.compile(
    r"\n[ \t]*<url>\s*<loc>https?://(?:www\.)?josephbankole\.ca/recipes(?:/[^<]*)?</loc>.*?</url>",
    re.S,
)


def prune_sitemap(src: str) -> str:
    """sitemap.xml without its /recipes/ entries.

    There is no sitemap generator: the daily desk appends to sitemap.xml by
    hand. So the build is where recipes are kept out of it, and a desk that
    adds one back has it removed on the next run and fails --check until then.
    """
    return SITEMAP_RECIPE_RE.sub("", src)


def in_recipes(rel: str) -> bool:
    return rel == "recipes" or rel.startswith("recipes/")


def gate_site(outputs: dict[str, str]) -> None:
    """The 2026-09-23 gates: no waitlist CTA, no way into recipes/.

    `outputs` holds every page this run wrote (or would write), keyed by path
    relative to the repo, so --check judges the rebuilt page, not the stale
    one on disk. Pages the script does not write (lab/) are read from disk for
    the recipes-link gate only; lab/ is outside the waitlist gate.
    """
    for rel, text in sorted(outputs.items()):
        if in_recipes(rel) or rel.startswith("lab/") or not rel.endswith(".html"):
            continue
        lowered = text.lower()
        found = [marker for marker in WAITLIST_MARKERS if marker in lowered]
        if found:
            GATE_FAILURES.append("%s: waitlist call to action (%s)" % (rel, ", ".join(found)))
        # Every link to the newsletter says where it sat. The homepage embed
        # (an iframe src ending /embed) is not a link and is not counted.
        bare = [
            href for href in re.findall(r'href="(https?://archvai\.substack\.com[^"]*)"', text)
            if "utm_source=josephbankole.ca" not in href or "utm_medium=" not in href
        ]
        if bare:
            GATE_FAILURES.append("%s: %d Substack link(s) without utm_source/utm_medium" % (rel, len(bare)))

    # Every JSON-LD block this script writes must parse. normalise_jsonld only
    # warned and shipped a broken block as written, and the homepage and the
    # hubs were never parsed at all.
    for rel, text in sorted(outputs.items()):
        if not rel.endswith(".html"):
            continue
        for block in re.findall(
            r'<script type="application/ld\+json">\s*(.*?)\s*</script>', text, re.S
        ):
            try:
                json.loads(block)
            except json.JSONDecodeError as err:
                GATE_FAILURES.append("%s: JSON-LD does not parse (%s)" % (rel, err))

    pages = dict(outputs)
    for path in REPO.rglob("*.html"):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith((".git/", "tools/")) or rel in pages:
            continue
        pages[rel] = path.read_text(encoding="utf-8")
    for rel, text in sorted(pages.items()):
        if in_recipes(rel) or not rel.endswith(".html"):
            continue
        # sitelib.recipe_links resolves each href against the page's own URL,
        # so a relative "recipes/", "../recipes/x/", a protocol-relative or an
        # unquoted href counts too. The old pattern only saw "/recipes" and
        # the absolute URL.
        hits = len(sitelib.recipe_links(rel, text))
        if hits:
            GATE_FAILURES.append("%s: %d link(s) into /recipes/" % (rel, hits))

    # CSP and active content: every page, written or not (lab/, salon/).
    for rel, text in sorted(pages.items()):
        if not rel.endswith(".html"):
            continue
        head_end = text.find("</head>")
        head = text[:head_end] if head_end != -1 else text
        want = CSP_VIDEO_META if rel in VIDEO_PAGES else CSP_META
        if want not in head:
            GATE_FAILURES.append("%s: missing or stale Content-Security-Policy meta" % rel)
        else:
            first = re.search(r"<script\b|<link\b[^>]*rel=\"stylesheet\"|<style\b", head)
            if first and first.start() < head.find(want):
                GATE_FAILURES.append("%s: CSP meta comes after a script or stylesheet" % rel)
        for breach in script_breaches(text):
            GATE_FAILURES.append("%s: %s" % (rel, breach))

    # Tenure: every page outside recipes/, lab/ included, plus llms.txt.
    tenure_sources = [(rel, text) for rel, text in sorted(pages.items())
                      if rel.endswith(".html") and not in_recipes(rel)]
    if (REPO / "llms.txt").exists():
        tenure_sources.append(("llms.txt", (REPO / "llms.txt").read_text(encoding="utf-8")))
    for rel, text in tenure_sources:
        for snippet in tenure_breaches(text):
            line = '%s: tenure without "%s" ("%s")' % (rel, TENURE_QUALIFIER, snippet)
            if TENURE_GATE_ENFORCE and rel not in TENURE_WARN_ONLY:
                GATE_FAILURES.append(line)
            else:
                warn("tenure claims without \"%s\" (TENURE_WARN_ONLY briefs, warn-only)"
                     % TENURE_QUALIFIER, line)

    # Root-cause fix count: same sources as the tenure gate, always enforced.
    # News briefs get only the 134 rule, since they quote third-party counts.
    for rel, text in tenure_sources:
        is_news = rel.startswith("news/")
        for snippet in fix_count_breaches(text, double_count_only=is_news):
            GATE_FAILURES.append(
                '%s: root-cause fix count is not %s ("%s")' % (rel, FIX_COUNT, snippet)
            )

    # Recipes are noindex,follow. A crawler reads the noindex only if it may
    # fetch the page, so robots.txt must never block recipes/ for any agent.
    robots = REPO / "robots.txt"
    if robots.exists():
        for pattern in sitelib.robots_blocks_recipes(robots.read_text(encoding="utf-8")):
            GATE_FAILURES.append(
                "robots.txt: Disallow '%s' blocks /recipes/ (the noindex must stay readable)" % pattern
            )

    llms = REPO / "llms.txt"
    if llms.exists() and re.search(r"josephbankole\.ca/recipes|\]\(/recipes", llms.read_text(encoding="utf-8")):
        GATE_FAILURES.append("llms.txt: lists a /recipes/ URL")

    sitemap = outputs.get("sitemap.xml")
    if sitemap is None and (REPO / "sitemap.xml").exists():
        sitemap = (REPO / "sitemap.xml").read_text(encoding="utf-8")
    if sitemap and re.search(r"<loc>https?://(?:www\.)?josephbankole\.ca/recipes", sitemap):
        GATE_FAILURES.append("sitemap.xml: lists a /recipes/ URL")
    if sitemap:
        # Pages on disk as well as pages this run writes: the hand-made Salon
        # pages were missing from the sitemap for weeks because the check only
        # saw what the script writes (audit gap7-2, 2026-11-15).
        gate_sitemap_parity(pages, sitemap)


SITEMAP_ROW_RE = re.compile(
    r"<loc>\s*([^<\s]+)\s*</loc>\s*(?:<lastmod>\s*([^<\s]+)\s*</lastmod>)?"
)


def gate_sitemap_parity(outputs: dict[str, str], sitemap: str) -> None:
    """Every indexable page is in sitemap.xml, with lastmod on its dateModified day.

    Nothing generates the sitemap: both desks edit it by hand, and on
    2026-09-23 a page's dateModified moved while its lastmod stayed put until
    someone spotted it by eye. `pages` holds every page, written or on disk
    (salon/ is hand-made). Pages carrying noindex (recipes/, the 404) and
    lab/ are skipped. Pages with no dateModified (hubs, the homepage, privacy)
    are checked for coverage only.
    """
    listed = {loc: lastmod for loc, lastmod in SITEMAP_ROW_RE.findall(sitemap)}
    for rel, text in sorted(outputs.items()):
        if not rel.endswith(".html") or in_recipes(rel) or rel.startswith("lab/") or rel == "404.html":
            continue
        robots = meta_content(text, "name", "robots") or ""
        if "noindex" in robots.lower():
            continue
        canonical = link_href(text, "canonical")
        if not canonical or canonical not in listed:
            GATE_FAILURES.append("sitemap.xml: missing %s (%s)" % (canonical or "<no canonical>", rel))
            continue
        modified = existing_modified(text)
        lastmod = listed[canonical]
        if modified and (lastmod or "")[:10] != modified[:10]:
            GATE_FAILURES.append(
                "sitemap.xml: lastmod %s for %s, page dateModified %s"
                % (lastmod or "(none)", canonical, modified[:10])
            )


FEED_BUILDERS = (
    ("build-blog-feed.py", "feed.xml", "site desk"),
    ("build-news-feed.py", "news-feed.xml", "archv-ai-desk"),
)


def gate_feeds() -> None:
    """Both feeds match what their builders would write from the pages on disk.

    Each feed carries its pages' full prose, so a page edit without a feed
    rebuild left the feed stale while --check stayed green. Run after the
    pages are written, so a normal build judges the pages it just wrote.
    """
    for script, feed, owner in FEED_BUILDERS:
        path = REPO / "tools" / script
        spec = importlib.util.spec_from_file_location(script.replace("-", "_")[:-3], path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if module.is_stale():
            GATE_FAILURES.append("%s is stale: run python3 tools/%s (%s)" % (feed, script, owner))


# Dotfiles this public repo may carry. On 2026-06-19 eight .fuse_hidden* page
# copies were swept into a commit, and later an agent's .sf/ state file; both
# stayed in public history after they were deleted (audit secrets-history-6).
# A hook in .git/hooks is not versioned, so the check lives here, in the
# --check every desk runs before it commits. It reads the index plus any
# untracked file that is not ignored, which is what "git add -A" would take.
DOTFILE_ALLOW = frozenset({".gitignore", ".nojekyll"})


def gate_dotfiles() -> None:
    """Fail on any tracked or addable path with a dot-named part not allowed."""
    try:
        listed = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, check=True,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.CalledProcessError) as err:
        warn("dotfile gate skipped (git unavailable)", str(err))
        return
    bad = sorted({
        rel for rel in listed.split("\0") if rel
        if any(part.startswith(".") and part not in DOTFILE_ALLOW for part in rel.split("/"))
    })
    for rel in bad:
        GATE_FAILURES.append(
            "%s: dotfile in the repo (add it to .gitignore, or to DOTFILE_ALLOW if it must ship)" % rel
        )


def build(check: bool, today: dt.date) -> int:
    changed = []
    outputs: dict[str, str] = {}

    def emit(path: pathlib.Path, text: str):
        outputs[path.relative_to(REPO).as_posix()] = text
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if current == text:
            return
        changed.append(path.relative_to(REPO).as_posix())
        if not check:
            path.write_text(text, encoding="utf-8")

    editions = news_editions()
    by_href = {e["href"]: e for e in editions}
    answer_index = read_index_rows(REPO / "answers" / "index.html")

    def row_for(edition):
        # Pager, "Latest from the desk" and 404 rows are built from the
        # edition's own <title> (60 or fewer) and meta description (155 or
        # fewer), the gated short forms. They used to look the edition up in
        # the news hub first, but read_index_rows expects <span class="date">
        # and the hub has carried <time class="date"> since 2026-08-09, so
        # that lookup never found a row. The hub keeps the desk's long
        # headline and dek; these rows are meant to be short.
        src = edition["path"].read_text(encoding="utf-8")
        return {
            "href": edition["href"],
            "date": short_date(edition["date"]),
            "title": title_body(tag_text(src, "title") or "")
            or meta_content(src, "property", "og:title") or "",
            "dek": meta_content(src, "name", "description") or "",
        }

    newest_first = list(reversed(editions))

    # ---- news editions
    for position, edition in enumerate(editions):
        prev_e = editions[position - 1] if position > 0 else None
        next_e = editions[position + 1] if position + 1 < len(editions) else None
        pager = {
            "prev": row_for(prev_e) if prev_e else None,
            "next": row_for(next_e) if next_e else None,
        }
        skip = {edition["href"]}
        if prev_e:
            skip.add(prev_e["href"])
        if next_e:
            skip.add(next_e["href"])
        picks = [e for e in newest_first if e["href"] not in skip][:3]
        rows = block_text("".join(post_row(row_for(e), e["iso"]) for e in picks))
        emit(
            edition["path"],
            render_article(
                edition["path"],
                "news",
                {
                    "crumb": ("News desk", "/news/"),
                    "edition": edition,
                    "pager": pager,
                    "related_rows": rows,
                    "related_heading": "Latest from the desk",
                    "answer_index": answer_index,
                    "today": today,
                },
            ),
        )

    # ---- blog posts: the same tail as a news edition. A pager both ways, then
    # the curated Related rows where a human picked them, else the newest three.
    blog_index_rows = read_index_rows(REPO / "blog" / "index.html")
    posts = blog_posts()

    def blog_row(post, full_date=False):
        row = blog_index_rows.get(post["href"])
        if row:
            row = dict(row)
        else:
            src = post["path"].read_text(encoding="utf-8")
            row = {
                "href": post["href"],
                "date": "%s %d" % (SHORT_MONTHS[post["date"].month - 1], post["date"].year)
                if post["date"] else "",
                "title": title_body(tag_text(src, "title") or ""),
                "dek": meta_content(src, "name", "description") or "",
            }
        if full_date and post["date"]:
            row["date"] = short_date(post["date"])
        return row

    newest_posts = list(reversed(posts))
    for position, post in enumerate(posts):
        prev_p = posts[position - 1] if position > 0 else None
        next_p = posts[position + 1] if position + 1 < len(posts) else None
        skip = {post["href"]} | {p["href"] for p in (prev_p, next_p) if p}
        picks = [p for p in newest_posts if p["href"] not in skip][:3]
        fallback = block_text(
            "".join(post_row(blog_row(p), p["date"].isoformat() if p["date"] else None) for p in picks)
        )
        emit(
            post["path"],
            render_article(
                post["path"],
                "blog",
                {
                    "crumb": ("Field notes", "/blog/"),
                    "pager": {
                        "prev": blog_row(prev_p, True) if prev_p else None,
                        "next": blog_row(next_p, True) if next_p else None,
                    },
                    "related_rows": None,
                    "related_heading": "Related",
                    "fallback_rows": fallback,
                    "fallback_heading": "Latest field notes",
                    "answer_index": answer_index,
                    "today": today,
                },
            ),
        )

    # ---- film and TV articles (3 Dec 2026): the blog's tail, under /film-tv/,
    # ending on the @jobankole channel. The hub's rows are hand-kept like the
    # blog index; pager and "Latest" rows read them.
    if (REPO / "film-tv" / "index.html").exists():
        film_index_rows = read_index_rows(REPO / "film-tv" / "index.html")
        films = blog_posts("film-tv")

        def film_row(post, full_date=False):
            row = dict(film_index_rows.get(post["href"]) or {})
            if not row:
                src = post["path"].read_text(encoding="utf-8")
                row = {
                    "href": post["href"],
                    "date": "%s %d" % (SHORT_MONTHS[post["date"].month - 1], post["date"].year)
                    if post["date"] else "",
                    "title": title_body(tag_text(src, "title") or ""),
                    "dek": meta_content(src, "name", "description") or "",
                }
            if full_date and post["date"]:
                row["date"] = short_date(post["date"])
            return row

        newest_films = list(reversed(films))
        for position, post in enumerate(films):
            prev_p = films[position - 1] if position > 0 else None
            next_p = films[position + 1] if position + 1 < len(films) else None
            skip = {post["href"]} | {f["href"] for f in (prev_p, next_p) if f}
            picks = [f for f in newest_films if f["href"] not in skip][:3]
            fallback = block_text(
                "".join(post_row(film_row(f), f["date"].isoformat() if f["date"] else None) for f in picks)
            )
            emit(
                post["path"],
                render_article(
                    post["path"],
                    "film",
                    {
                        "crumb": ("Film &amp; TV", "/film-tv/"),
                        "pager": {
                            "prev": film_row(prev_p, True) if prev_p else None,
                            "next": film_row(next_p, True) if next_p else None,
                        },
                        "related_rows": None,
                        "related_heading": "Related",
                        "fallback_rows": fallback,
                        "fallback_heading": "More on film and TV",
                        "today": today,
                    },
                ),
            )

    # ---- answers
    for path in sorted((REPO / "answers").glob("*/index.html")):
        emit(
            path,
            render_article(
                path,
                "answers",
                {
                    "crumb": ("Answers", "/answers/"),
                    "related_rows": None,
                    "related_heading": "Related",
                    "answer_index": answer_index,
                    "today": today,
                },
            ),
        )

    # ---- recipes
    membership, recipe_total = recipe_hub_map()
    if not (REPO / "assets" / "og" / "recipes.png").exists():
        warn(
            "missing share card",
            "assets/og/recipes.png is referenced by recipe pages without a photo but is not on disk",
        )
    for path in sorted((REPO / "recipes").glob("*/index.html")):
        if path.parent.name in RECIPE_HUBS:
            continue
        emit(
            path,
            render_article(
                path,
                "recipes",
                {
                    "crumb": ("Recipes", "/recipes/"),
                    "related_rows": None,
                    "related_heading": "Related recipes",
                    "recipe_hubs": membership.get("/recipes/%s/" % path.parent.name, []),
                    "recipe_total": recipe_total,
                    "today": today,
                },
            ),
        )

    # ---- hubs
    emit(REPO / "news" / "index.html", render_hub(REPO / "news" / "index.html", "news", ("News desk", "/news/")))
    emit(REPO / "blog" / "index.html", render_hub(REPO / "blog" / "index.html", "blog", ("Field notes", "/blog/")))
    emit(REPO / "answers" / "index.html", render_hub(REPO / "answers" / "index.html", "answers", ("Answers", "/answers/")))
    if (REPO / "recipes" / "index.html").exists():
        emit(REPO / "recipes" / "index.html",
             render_hub(REPO / "recipes" / "index.html", "recipes", ("Recipes", "/recipes/"), recipe_total))
    for slug in RECIPE_HUBS:
        hub = REPO / "recipes" / slug / "index.html"
        if hub.exists():
            emit(hub, render_hub(hub, "recipes", ("Recipes", "/recipes/"), recipe_total))

    # ---- prose page and bespoke pages
    emit(REPO / "privacy.html", render_doc(REPO / "privacy.html", "privacy"))
    for rel, location in (("about/index.html", "about"), ("film-tv/index.html", "film")):
        if (REPO / rel).exists():
            emit(REPO / rel, shell_pass(REPO / rel, location))
    home = shell_pass(REPO / "index.html", "home", "", answer_index)
    # The homepage title and description are held to the same caps as blog and
    # answers pages (audit jb-site-9, 2026-11-15: the title ran to 61 while the
    # gate that guards every other page stayed green).
    check_lengths(parse_common(REPO / "index.html", home), "home", None, today)
    emit(REPO / "index.html", home)
    if (REPO / "404.html").exists():
        latest = block_text("".join(post_row(row_for(e), e["iso"]) for e in newest_first[:3]))
        emit(REPO / "404.html", render_404(REPO / "404.html", latest))

    # ---- sitemap: recipes are noindex, so they are not listed
    sitemap_path = REPO / "sitemap.xml"
    if sitemap_path.exists():
        current_sitemap = sitemap_path.read_text(encoding="utf-8")
        pruned = prune_sitemap(current_sitemap)
        if pruned != current_sitemap:
            # Reported against the file as it stood, so --check names it even
            # though the rewritten sitemap below would pass.
            GATE_FAILURES.append(
                "sitemap.xml: listed %d /recipes/ URL(s); the build removes them"
                % len(SITEMAP_RECIPE_RE.findall(current_sitemap))
            )
        emit(sitemap_path, pruned)

    gate_site(outputs)
    gate_feeds()
    gate_dotfiles()

    print(("would rewrite " if check else "rewrote ") + "%d page(s)" % len(changed))
    for name in changed:
        print("  " + name)

    for kind, lines in WARNINGS.items():
        print("warning: %d %s" % (len(lines), kind), file=sys.stderr)
        for line in lines:
            print("  " + line, file=sys.stderr)
    if GATE_FAILURES:
        label = "gate failed" if check else "gate (enforced by --check)"
        print("%s: %d" % (label, len(GATE_FAILURES)), file=sys.stderr)
        for line in GATE_FAILURES:
            print("  " + line, file=sys.stderr)

    if check and (changed or GATE_FAILURES):
        return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="report drift without writing")
    parser.add_argument(
        "--today",
        type=dt.date.fromisoformat,
        default=None,
        help="date the news gate treats as today (YYYY-MM-DD, default: today in Montreal)",
    )
    args = parser.parse_args()
    sys.exit(build(args.check, args.today or sitelib.montreal_today()))
