#!/usr/bin/env python3
"""
AmiAmi checker for Dragon Quest metal figures.

Finds items from these two series that can currently be bought or pre-ordered
(i.e. not "Order Closed" / sold out):

  * メタリックモンスターズギャラリー  -> "Metallic Monsters"
  * メタリックアイテムズギャラリー    -> "Metallic Items"  (incl. "...Special")

For every item it reports the Eng#!/usr/bin/env python3
"""
AmiAmi checker for Dragon Quest metal figures.

Finds items from these two series that can currently be bought or pre-ordered
(i.e. not "Order Closed" / sold out):

  * メタリックモンスターズギャラリー  -> "Metallic Monsters"
  * メタリックアイテムズギャラリー    -> "Metallic Items"  (incl. "...Special")

For every item it reports the English name, the Japanese name, the status,
the price and a link to the order page.

Outputs:
  results/latest.md    – human readable report (also shown in the GitHub Actions summary)
  results/latest.json  – machine readable, used to flag items that are NEW since last run
  data/ja_names.json   – cache of Japanese names (gcode -> name); you can edit it by hand

Optional notifications (set as environment variables / GitHub secrets):
  TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
  DISCORD_WEBHOOK_URL
  NOTIFY_MODE = "all" (default, send the full list every run) or "changes" (only when the list changed)

Other settings:
  INCLUDE_PREOWNED = "1" to also list pre-owned stock (default: new items only)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

from curl_cffi import requests

# --------------------------------------------------------------------------- config

API_URL = "https://api.amiami.com/api/v1.0/items"
API_HEADERS = {"X-User-Key": "amiami_dev"}  # the same public key amiami.com's own web page sends
PER_PAGE = 30
IMPERSONATE = "chrome"

ORDER_URL_EN = "https://www.amiami.com/eng/detail/?gcode={gcode}"
DETAIL_URL_JP = "https://www.amiami.jp/top/detail/detail?gcode={gcode}"

# Category label -> (English search keyword, patterns an item name must match)
CATEGORIES = {
    "Metallic Monsters": (
        "Metallic Monsters Gallery",
        [r"metallic\s+monsters?\s+gallery", r"メタリックモンスターズギャラリー"],
    ),
    "Metallic Items": (
        "Metallic Items Gallery",
        [r"metallic\s+items?\s+gallery", r"メタリックアイテムズギャラリー"],
    ),
}

ROOT = Path(__file__).resolve().parent
RESULTS_DIR = ROOT / "results"
JA_CACHE_FILE = ROOT / "data" / "ja_names.json"

INCLUDE_PREOWNED = os.getenv("INCLUDE_PREOWNED", "0") == "1"
NOTIFY_MODE = os.getenv("NOTIFY_MODE", "all").lower()
BANGKOK = timezone(timedelta(hours=7))


class BlockedError(RuntimeError):
    """AmiAmi (Cloudflare) refused the request."""


@dataclass
class Item:
    category: str
    gcode: str
    name_en: str
    name_ja: str
    status: str
    price_jpy: int | None
    release: str
    url: str
    is_new: bool = False


# --------------------------------------------------------------------------- http

def _get(url: str, **kw):
    last_exc = None
    for attempt in range(3):
        try:
            r = requests.get(url, impersonate=IMPERSONATE, timeout=30, **kw)
            if r.status_code in (403, 429, 503):
                raise BlockedError(f"HTTP {r.status_code} from {url.split('?')[0]}")
            r.raise_for_status()
            return r
        except Exception as exc:  # network error or block: back off and retry
            last_exc = exc
            time.sleep(3 * (attempt + 1))
    raise last_exc


# --------------------------------------------------------------------------- amiami.com (English)

def _status(p: dict) -> str | None:
    """Return a status label, or None if the item cannot be ordered."""
    if p.get("order_closed_flg") == 1:
        return None
    if p.get("condition_flg") == 1:  # pre-owned
        return "Pre-owned" if INCLUDE_PREOWNED else None
    if p.get("preorderitem") == 1:
        return "Pre-order"
    if p.get("list_backorder_available") == 1:
        return "Back-order"
    return "In stock"


def search_en(keyword: str) -> list[dict]:
    items, page, total = [], 1, None
    while True:
        r = _get(
            API_URL,
            headers=API_HEADERS,
            params={"s_keywords": keyword, "pagecnt": page, "pagemax": PER_PAGE, "lang": "eng"},
        )
        try:
            data = r.json()
        except ValueError:
            raise BlockedError("amiami.com API did not return JSON (probably a Cloudflare challenge)")
        if total is None:
            total = int(data.get("search_result", {}).get("total_results", 0))
        batch = data.get("items") or []
        items.extend(batch)
        if not batch or len(items) >= total:
            return items
        page += 1
        time.sleep(1.5)


# --------------------------------------------------------------------------- amiami.jp (Japanese name)

_SITE_SUFFIX = re.compile(r"\s*[|｜\-–]\s*(あみあみ|amiami).*$", re.I)


def _decode(content: bytes) -> str:
    m = re.search(rb'charset=["\']?([\w\-]+)', content[:2000], re.I)
    for enc in ([m.group(1).decode()] if m else []) + ["utf-8", "cp932"]:
        try:
            return content.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return content.decode("utf-8", "replace")


def fetch_name_ja(gcode: str) -> str:
    """Read the Japanese product name from the amiami.jp product page."""
    html = _decode(_get(DETAIL_URL_JP.format(gcode=gcode)).content)
    if "Just a moment" in html[:3000]:
        raise BlockedError("amiami.jp Cloudflare challenge")
    for pat in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
        r'<h2[^>]*class=["\'][^"\']*heading_10[^"\']*["\'][^>]*>(.*?)</h2>',
        r"<title>(.*?)</title>",
    ):
        m = re.search(pat, html, re.S | re.I)
        if m:
            name = re.sub(r"<[^>]+>", "", unescape(m.group(1))).strip()
            name = _SITE_SUFFIX.sub("", name).strip()
            if name and re.search(r"[぀-ヿ一-鿿]", name):
                return name
    return ""


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


# --------------------------------------------------------------------------- main logic

def collect() -> list[Item]:
    ja_cache: dict[str, str] = load_json(JA_CACHE_FILE, {})
    found: dict[str, Item] = {}

    for category, (keyword, patterns) in CATEGORIES.items():
        rx = re.compile("|".join(patterns), re.I)
        for p in search_en(keyword):
            gcode, name_en = p.get("gcode", ""), (p.get("gname") or "").strip()
            if not gcode or gcode in found or not rx.search(name_en):
                continue
            status = _status(p)
            if status is None:
                continue
            found[gcode] = Item(
                category=category,
                gcode=gcode,
                name_en=name_en,
                name_ja=ja_cache.get(gcode, ""),
                status=status,
                price_jpy=p.get("c_price_taxed") or p.get("min_price"),
                release=(p.get("releasedate") or "")[:10],
                url=ORDER_URL_EN.format(gcode=gcode),
            )
        time.sleep(1.5)

    # Fill in missing Japanese names (only items not cached yet -> few requests)
    jp_blocked = False
    for it in found.values():
        if it.name_ja or jp_blocked:
            continue
        try:
            it.name_ja = fetch_name_ja(it.gcode)
            if it.name_ja:
                ja_cache[it.gcode] = it.name_ja
        except BlockedError as exc:
            print(f"[warn] Japanese names unavailable this run: {exc}", file=sys.stderr)
            jp_blocked = True
        except Exception as exc:
            print(f"[warn] {it.gcode}: could not read Japanese name ({exc})", file=sys.stderr)
        time.sleep(1.5)

    JA_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    JA_CACHE_FILE.write_text(json.dumps(ja_cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    order = list(CATEGORIES)
    return sorted(found.values(), key=lambda i: (order.index(i.category), i.name_en.lower()))


def render_markdown(items: list[Item], checked_at: str) -> str:
    lines = [f"# AmiAmi – Dragon Quest metal figures available", "", f"Checked: {checked_at} (Bangkok time)", ""]
    for category in CATEGORIES:
        group = [i for i in items if i.category == category]
        lines += [f"## {category} ({len(group)})", ""]
        if not group:
            lines += ["_Nothing available right now._", ""]
            continue
        for i in group:
            price = f"¥{i.price_jpy:,}" if isinstance(i.price_jpy, int) else "-"
            new = "🆕 " if i.is_new else ""
            lines.append(f"- {new}**{i.name_en}**")
            lines.append(f"  - 🇯🇵 {i.name_ja or '(Japanese name not found)'}")
            extra = f" · release {i.release}" if i.release else ""
            lines.append(f"  - {i.status} · {price}{extra}")
            lines.append(f"  - {i.url}")
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- notifications

def _chunks(text: str, limit: int) -> list[str]:
    out, buf = [], ""
    for line in text.splitlines(keepends=True):
        if len(buf) + len(line) > limit:
            out.append(buf)
            buf = ""
        buf += line
    return out + ([buf] if buf else [])


DISCORD_COLORS = {"Metallic Monsters": 0x3B82F6, "Metallic Items": 0xD4A017}
DISCORD_NAME = "AmiAmi Checker"
DISCORD_SILENT = 1 << 12  # SUPPRESS_NOTIFICATIONS: posted like "@silent", no push/sound


def _discord_mention() -> tuple[str, dict]:
    """Mention text + allowed_mentions for DISCORD_USER_ID (or DISCORD_ROLE_ID)."""
    uid = re.sub(r"\D", "", os.getenv("DISCORD_USER_ID", ""))
    rid = re.sub(r"\D", "", os.getenv("DISCORD_ROLE_ID", ""))
    if uid:
        return f"<@{uid}> ", {"parse": [], "users": [uid]}
    if rid:
        return f"<@&{rid}> ", {"parse": [], "roles": [rid]}
    return "", {"parse": []}


def _discord_post(payload: dict, ping: bool = False) -> None:
    """ping=True: mention you (notification). ping=False: silent message, no notification."""
    hook = os.getenv("DISCORD_WEBHOOK_URL")
    if not hook:
        return
    mention, allowed = _discord_mention() if ping else ("", {"parse": []})
    payload = {"username": DISCORD_NAME, "allowed_mentions": allowed, **payload}
    if ping:
        payload["content"] = (mention + payload.get("content", "")).strip()
    else:
        payload["flags"] = DISCORD_SILENT
    for attempt in range(3):
        r = requests.post(hook, json=payload, timeout=30)
        if r.status_code == 429:  # rate limited: wait as Discord asks
            time.sleep(float(r.json().get("retry_after", 2)))
            continue
        if r.status_code >= 400:
            print(f"[warn] Discord webhook HTTP {r.status_code}: {r.text[:200]}", file=sys.stderr)
        return


def _discord_line(i: Item) -> str:
    price = f"¥{i.price_jpy:,}" if isinstance(i.price_jpy, int) else "-"
    name = i.name_en.replace("[", "(").replace("]", ")")
    new = "🆕 " if i.is_new else ""
    release = f" · {i.release}" if i.release else ""
    ja = i.name_ja or "(Japanese name not found)"
    return f"{new}**[{name}]({i.url})**\n🇯🇵 {ja}\n`{i.status}` · {price}{release}\n"


def notify_discord(items: list[Item], checked_at: str) -> None:
    """One embed per category (split if long), sent in messages of <=10 embeds / ~5500 chars."""
    embeds = []
    for category in CATEGORIES:
        group = [i for i in items if i.category == category]
        title = f"{category} ({len(group)})"
        lines = [_discord_line(i) for i in group] or ["_Nothing available right now._\n"]
        for n, part in enumerate(_chunks("\n".join(lines), 3800)):
            embeds.append({
                "title": title if n == 0 else f"{title} (cont.)",
                "description": part,
                "color": DISCORD_COLORS.get(category, 0x888888),
            })
    new_count = sum(i.is_new for i in items)
    header = f"🛒 **AmiAmi Dragon Quest metal figures**, checked {checked_at} (Bangkok): **{len(items)}** available"
    header += f", **{new_count}** new 🆕" if new_count else ""
    ping = len(items) > 0  # notify only when something can be bought / pre-ordered

    batch, size, first = [], 0, True
    for e in embeds + [None]:
        esize = len(e["title"]) + len(e["description"]) if e else 0
        if e is None or len(batch) == 10 or size + esize > 5500:
            if batch:
                # Only the first message pings; continuation messages are silent.
                _discord_post({"content": header if first else "", "embeds": batch}, ping=ping and first)
                first = False
                time.sleep(1)
            batch, size = [], 0
        if e:
            batch.append(e)
            size += esize


def notify(text: str, items: list[Item], checked_at: str) -> None:
    tg_token, tg_chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tg_token and tg_chat:
        for part in _chunks(text, 3900):
            requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat, "text": part, "disable_web_page_preview": True},
                timeout=30,
            )
    notify_discord(items, checked_at)


# --------------------------------------------------------------------------- entry point

def main() -> int:
    checked_at = datetime.now(BANGKOK).strftime("%Y-%m-%d %H:%M")
    try:
        items = collect()
    except BlockedError as exc:
        msg = (f"AmiAmi blocked the request ({exc}). This usually means the runner's IP is "
               "a data-centre IP – see README 'If AmiAmi blocks GitHub' section.")
        print(f"::error::{msg}" if os.getenv("GITHUB_ACTIONS") else msg, file=sys.stderr)
        _discord_post({"embeds": [{
            "title": "⚠️ AmiAmi check failed",
            "description": f"{checked_at} (Bangkok)\nAmiAmi blocked the request: `{exc}`\n"
                           "The list could not be checked this time. If this keeps happening, "
                           "use a self-hosted runner (see README).",
            "color": 0xE11D48,
        }]}, ping=os.getenv("DISCORD_PING_ON_ERROR", "1") == "1")
        return 2

    previous = {d["gcode"] for d in load_json(RESULTS_DIR / "latest.json", {}).get("items", [])}
    for it in items:
        it.is_new = bool(previous) and it.gcode not in previous

    md = render_markdown(items, checked_at)
    print(md)

    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "latest.md").write_text(md, encoding="utf-8")
    (RESULTS_DIR / "latest.json").write_text(
        json.dumps({"checked_at": checked_at, "items": [asdict(i) for i in items]}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(md + "\n")

    changed = {i.gcode for i in items} != previous
    if NOTIFY_MODE == "all" or changed:
        notify(md.replace("**", ""), items, checked_at)
    return 0


if __name__ == "__main__":
    sys.exit(main())
lish name, the Japanese name, the status,
the price and a link to the order page.

Outputs:
  results/latest.md    – human readable report (also shown in the GitHub Actions summary)
  results/latest.json  – machine readable, used to flag items that are NEW since last run
  data/ja_names.json   – cache of Japanese names (gcode -> name); you can edit it by hand

Optional notifications (set as environment variables / GitHub secrets):
  TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID
  DISCORD_WEBHOOK_URL
  NOTIFY_MODE = "all" (default, send the full list every run) or "changes" (only when the list changed)

Other settings:
  INCLUDE_PREOWNED = "1" to also list pre-owned stock (default: new items only)
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from html import unescape
from pathlib import Path

from curl_cffi import requests

# --------------------------------------------------------------------------- config

API_URL = "https://api.amiami.com/api/v1.0/items"
API_HEADERS = {"X-User-Key": "amiami_dev"}  # the same public key amiami.com's own web page sends
PER_PAGE = 30
IMPERSONATE = "chrome"

ORDER_URL_EN = "https://www.amiami.com/eng/detail/?gcode={gcode}"
DETAIL_URL_JP = "https://www.amiami.jp/top/detail/detail?gcode={gcode}"

# Category label -> (English search keyword, patterns an item name must match)
CATEGORIES = {
    "Metallic Monsters": (
        "Metallic Monsters Gallery",
        [r"metallic\s+monsters?\s+gallery", r"メタリックモンスターズギャラリー"],
    ),
    "Metallic Items": (
        "Metallic Items Gallery",
        [r"metallic\s+items?\s+gallery", r"メタリックアイテムズギャラリー"],
    ),
}

ROOT = Path(__file__).resolve().parent
RESULTS_DIR = ROOT / "results"
JA_CACHE_FILE = ROOT / "data" / "ja_names.json"

INCLUDE_PREOWNED = os.getenv("INCLUDE_PREOWNED", "0") == "1"
NOTIFY_MODE = os.getenv("NOTIFY_MODE", "all").lower()
BANGKOK = timezone(timedelta(hours=7))


class BlockedError(RuntimeError):
    """AmiAmi (Cloudflare) refused the request."""


@dataclass
class Item:
    category: str
    gcode: str
    name_en: str
    name_ja: str
    status: str
    price_jpy: int | None
    release: str
    url: str
    is_new: bool = False


# --------------------------------------------------------------------------- http

def _get(url: str, **kw):
    last_exc = None
    for attempt in range(3):
        try:
            r = requests.get(url, impersonate=IMPERSONATE, timeout=30, **kw)
            if r.status_code in (403, 429, 503):
                raise BlockedError(f"HTTP {r.status_code} from {url.split('?')[0]}")
            r.raise_for_status()
            return r
        except Exception as exc:  # network error or block: back off and retry
            last_exc = exc
            time.sleep(3 * (attempt + 1))
    raise last_exc


# --------------------------------------------------------------------------- amiami.com (English)

def _status(p: dict) -> str | None:
    """Return a status label, or None if the item cannot be ordered."""
    if p.get("order_closed_flg") == 1:
        return None
    if p.get("condition_flg") == 1:  # pre-owned
        return "Pre-owned" if INCLUDE_PREOWNED else None
    if p.get("preorderitem") == 1:
        return "Pre-order"
    if p.get("list_backorder_available") == 1:
        return "Back-order"
    return "In stock"


def search_en(keyword: str) -> list[dict]:
    items, page, total = [], 1, None
    while True:
        r = _get(
            API_URL,
            headers=API_HEADERS,
            params={"s_keywords": keyword, "pagecnt": page, "pagemax": PER_PAGE, "lang": "eng"},
        )
        try:
            data = r.json()
        except ValueError:
            raise BlockedError("amiami.com API did not return JSON (probably a Cloudflare challenge)")
        if total is None:
            total = int(data.get("search_result", {}).get("total_results", 0))
        batch = data.get("items") or []
        items.extend(batch)
        if not batch or len(items) >= total:
            return items
        page += 1
        time.sleep(1.5)


# --------------------------------------------------------------------------- amiami.jp (Japanese name)

_SITE_SUFFIX = re.compile(r"\s*[|｜\-–]\s*(あみあみ|amiami).*$", re.I)


def _decode(content: bytes) -> str:
    m = re.search(rb'charset=["\']?([\w\-]+)', content[:2000], re.I)
    for enc in ([m.group(1).decode()] if m else []) + ["utf-8", "cp932"]:
        try:
            return content.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return content.decode("utf-8", "replace")


def fetch_name_ja(gcode: str) -> str:
    """Read the Japanese product name from the amiami.jp product page."""
    html = _decode(_get(DETAIL_URL_JP.format(gcode=gcode)).content)
    if "Just a moment" in html[:3000]:
        raise BlockedError("amiami.jp Cloudflare challenge")
    for pat in (
        r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)',
        r'<h2[^>]*class=["\'][^"\']*heading_10[^"\']*["\'][^>]*>(.*?)</h2>',
        r"<title>(.*?)</title>",
    ):
        m = re.search(pat, html, re.S | re.I)
        if m:
            name = re.sub(r"<[^>]+>", "", unescape(m.group(1))).strip()
            name = _SITE_SUFFIX.sub("", name).strip()
            if name and re.search(r"[぀-ヿ一-鿿]", name):
                return name
    return ""


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


# --------------------------------------------------------------------------- main logic

def collect() -> list[Item]:
    ja_cache: dict[str, str] = load_json(JA_CACHE_FILE, {})
    found: dict[str, Item] = {}

    for category, (keyword, patterns) in CATEGORIES.items():
        rx = re.compile("|".join(patterns), re.I)
        for p in search_en(keyword):
            gcode, name_en = p.get("gcode", ""), (p.get("gname") or "").strip()
            if not gcode or gcode in found or not rx.search(name_en):
                continue
            status = _status(p)
            if status is None:
                continue
            found[gcode] = Item(
                category=category,
                gcode=gcode,
                name_en=name_en,
                name_ja=ja_cache.get(gcode, ""),
                status=status,
                price_jpy=p.get("c_price_taxed") or p.get("min_price"),
                release=(p.get("releasedate") or "")[:10],
                url=ORDER_URL_EN.format(gcode=gcode),
            )
        time.sleep(1.5)

    # Fill in missing Japanese names (only items not cached yet -> few requests)
    jp_blocked = False
    for it in found.values():
        if it.name_ja or jp_blocked:
            continue
        try:
            it.name_ja = fetch_name_ja(it.gcode)
            if it.name_ja:
                ja_cache[it.gcode] = it.name_ja
        except BlockedError as exc:
            print(f"[warn] Japanese names unavailable this run: {exc}", file=sys.stderr)
            jp_blocked = True
        except Exception as exc:
            print(f"[warn] {it.gcode}: could not read Japanese name ({exc})", file=sys.stderr)
        time.sleep(1.5)

    JA_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    JA_CACHE_FILE.write_text(json.dumps(ja_cache, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    order = list(CATEGORIES)
    return sorted(found.values(), key=lambda i: (order.index(i.category), i.name_en.lower()))


def render_markdown(items: list[Item], checked_at: str) -> str:
    lines = [f"# AmiAmi – Dragon Quest metal figures available", "", f"Checked: {checked_at} (Bangkok time)", ""]
    for category in CATEGORIES:
        group = [i for i in items if i.category == category]
        lines += [f"## {category} ({len(group)})", ""]
        if not group:
            lines += ["_Nothing available right now._", ""]
            continue
        for i in group:
            price = f"¥{i.price_jpy:,}" if isinstance(i.price_jpy, int) else "-"
            new = "🆕 " if i.is_new else ""
            lines.append(f"- {new}**{i.name_en}**")
            lines.append(f"  - 🇯🇵 {i.name_ja or '(Japanese name not found)'}")
            extra = f" · release {i.release}" if i.release else ""
            lines.append(f"  - {i.status} · {price}{extra}")
            lines.append(f"  - {i.url}")
        lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------- notifications

def _chunks(text: str, limit: int) -> list[str]:
    out, buf = [], ""
    for line in text.splitlines(keepends=True):
        if len(buf) + len(line) > limit:
            out.append(buf)
            buf = ""
        buf += line
    return out + ([buf] if buf else [])


DISCORD_COLORS = {"Metallic Monsters": 0x3B82F6, "Metallic Items": 0xD4A017}
DISCORD_NAME = "AmiAmi Checker"


def _discord_post(payload: dict) -> None:
    hook = os.getenv("DISCORD_WEBHOOK_URL")
    if not hook:
        return
    payload = {"username": DISCORD_NAME, "allowed_mentions": {"parse": []}, **payload}
    for attempt in range(3):
        r = requests.post(hook, json=payload, timeout=30)
        if r.status_code == 429:  # rate limited: wait as Discord asks
            time.sleep(float(r.json().get("retry_after", 2)))
            continue
        if r.status_code >= 400:
            print(f"[warn] Discord webhook HTTP {r.status_code}: {r.text[:200]}", file=sys.stderr)
        return


def _discord_line(i: Item) -> str:
    price = f"¥{i.price_jpy:,}" if isinstance(i.price_jpy, int) else "-"
    name = i.name_en.replace("[", "(").replace("]", ")")
    new = "🆕 " if i.is_new else ""
    release = f" · {i.release}" if i.release else ""
    ja = i.name_ja or "(Japanese name not found)"
    return f"{new}**[{name}]({i.url})**\n🇯🇵 {ja}\n`{i.status}` · {price}{release}\n"


def notify_discord(items: list[Item], checked_at: str) -> None:
    """One embed per category (split if long), sent in messages of <=10 embeds / ~5500 chars."""
    embeds = []
    for category in CATEGORIES:
        group = [i for i in items if i.category == category]
        title = f"{category} ({len(group)})"
        lines = [_discord_line(i) for i in group] or ["_Nothing available right now._\n"]
        for n, part in enumerate(_chunks("\n".join(lines), 3800)):
            embeds.append({
                "title": title if n == 0 else f"{title} (cont.)",
                "description": part,
                "color": DISCORD_COLORS.get(category, 0x888888),
            })
    new_count = sum(i.is_new for i in items)
    header = f"🛒 **AmiAmi Dragon Quest metal figures**, checked {checked_at} (Bangkok): **{len(items)}** available"
    header += f", **{new_count}** new 🆕" if new_count else ""

    batch, size, first = [], 0, True
    for e in embeds + [None]:
        esize = len(e["title"]) + len(e["description"]) if e else 0
        if e is None or len(batch) == 10 or size + esize > 5500:
            if batch:
                _discord_post({"content": header if first else "", "embeds": batch})
                first = False
                time.sleep(1)
            batch, size = [], 0
        if e:
            batch.append(e)
            size += esize


def notify(text: str, items: list[Item], checked_at: str) -> None:
    tg_token, tg_chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if tg_token and tg_chat:
        for part in _chunks(text, 3900):
            requests.post(
                f"https://api.telegram.org/bot{tg_token}/sendMessage",
                json={"chat_id": tg_chat, "text": part, "disable_web_page_preview": True},
                timeout=30,
            )
    notify_discord(items, checked_at)


# --------------------------------------------------------------------------- entry point

def main() -> int:
    checked_at = datetime.now(BANGKOK).strftime("%Y-%m-%d %H:%M")
    try:
        items = collect()
    except BlockedError as exc:
        msg = (f"AmiAmi blocked the request ({exc}). This usually means the runner's IP is "
               "a data-centre IP – see README 'If AmiAmi blocks GitHub' section.")
        print(f"::error::{msg}" if os.getenv("GITHUB_ACTIONS") else msg, file=sys.stderr)
        _discord_post({"embeds": [{
            "title": "⚠️ AmiAmi check failed",
            "description": f"{checked_at} (Bangkok)\nAmiAmi blocked the request: `{exc}`\n"
                           "The list could not be checked this time. If this keeps happening, "
                           "use a self-hosted runner (see README).",
            "color": 0xE11D48,
        }]})
        return 2

    previous = {d["gcode"] for d in load_json(RESULTS_DIR / "latest.json", {}).get("items", [])}
    for it in items:
        it.is_new = bool(previous) and it.gcode not in previous

    md = render_markdown(items, checked_at)
    print(md)

    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "latest.md").write_text(md, encoding="utf-8")
    (RESULTS_DIR / "latest.json").write_text(
        json.dumps({"checked_at": checked_at, "items": [asdict(i) for i in items]}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(md + "\n")

    changed = {i.gcode for i in items} != previous
    if NOTIFY_MODE == "all" or changed:
        notify(md.replace("**", ""), items, checked_at)
    return 0


if __name__ == "__main__":
    sys.exit(main())
