#!/usr/bin/env python3
"""
LocoMotion Shorts Video Generator
Generates vertical (1080x1920) <= 60s YouTube Shorts summary videos for any route
using Pillow editorial overlays, ffmpeg Ken Burns motion, ambient travel audio,
and optional Turkish narration.
"""

from html import unescape
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

from PIL import Image, ImageDraw, ImageFont, ImageOps


BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.neural_tts import (
    get_last_gemini_status,
    NEURAL_CLARITY_AF,
    resolve_voice_preset,
    synthesize_gemini_tts,
    VOICE_PRESETS,
)
from scripts.pronunciation import analyze_and_prepare_narration, preview_route_pronunciations

CONTENT_DIR = BASE_DIR / "content"
ROUTES_DIR = CONTENT_DIR / "routes"
SHORTS_DIR = BASE_DIR / "exports" / "shorts"

VIDEO_WIDTH = 1080
VIDEO_HEIGHT = 1920
BG_WIDTH = 1200
BG_HEIGHT = 2134
FPS = 25
XFADE_DUR = 0.5
DEFAULT_MAX_DURATION = 58.0

SPEECH_LEAD_IN = 0.25
SCENE_TAIL_PAD = 1.15
SCENE_TAIL_PAD_TIGHT = 0.90
OUTRO_TAIL_PAD = 1.05
OUTRO_TAIL_PAD_TIGHT = 0.85

FONT_PATHS = {
    "serif_bold": "/usr/share/fonts/google-noto/NotoSerif-Bold.ttf",
    "serif_italic": "/usr/share/fonts/google-noto/NotoSerif-Italic.ttf",
    "sans_bold": "/usr/share/fonts/google-noto/NotoSans-Bold.ttf",
    "sans_semibold": "/usr/share/fonts/google-noto/NotoSans-SemiBold.ttf",
    "sans_regular": "/usr/share/fonts/google-noto/NotoSans-Regular.ttf",
}

FILLER_TAILS_RE = re.compile(
    r"(?:\s+ile\s+(?:zamanda\s+yolculuk|zaman\s+yolculuğu|norveç\s+masalı|"
    r"isviçre'?den\s+italya'?ya|kanada\s+kanyonları|alplerin\s+kalbine\s+yolculuk|"
    r"paris'?ten\s+istanbul'?a))+$",
    flags=re.IGNORECASE,
)


def tr_upper(text):
    """Uppercase text following Turkish dotted/dotless 'i' rules."""
    return (text or "").replace("i", "İ").replace("ı", "I").upper()


def tr_lower(text):
    """Lowercase text following Turkish dotted/dotless 'I' rules."""
    return (text or "").replace("İ", "i").replace("I", "ı").lower()


def load_font(role, size):
    """Load Noto font for given role/size with safe fallback."""
    path = FONT_PATHS.get(role)
    if path and Path(path).exists():
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            pass
    for fallback in FONT_PATHS.values():
        if Path(fallback).exists():
            try:
                return ImageFont.truetype(fallback, size)
            except Exception:
                pass
    return ImageFont.load_default()


def clean_text_for_font(text):
    """Normalize HTML entities, whitespace, arrows, and remove unsupported color emojis."""
    s = unescape(text or "")
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\*{1,3}|_{1,2}|`+", "", s)
    s = s.replace("\u2794", " — ").replace("\u2192", " — ")
    # Keep Basic Latin, Latin-1/Ext-A/Ext-B (Turkish chars) and supported typographic punctuation
    kept = []
    for ch in s:
        cp = ord(ch)
        if (
            0x0020 <= cp <= 0x024F
            or 0x1E00 <= cp <= 0x1EFF
            or cp in (0x2013, 0x2014, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2026)
        ):
            kept.append(ch)
        elif ch in ("\n", "\r", "\t"):
            kept.append(" ")
    cleaned = re.sub(r"\s+", " ", "".join(kept)).strip()
    return cleaned


def make_short_title_filename(title, fallback_id="rota-shorts", custom_name=None):
    """Build a clean UTF-8 .mp4 filename from the short article title (or custom override)."""
    raw = (custom_name or "").strip()
    if raw:
        if raw.lower().endswith(".mp4"):
            raw = raw[:-4].strip()
        core = raw
    else:
        src = clean_text_for_font(title)
        if ":" in src:
            after_colon = src.split(":", 1)[1].strip()
            core = after_colon if len(after_colon) >= 6 else src
        else:
            core = src
        stripped = FILLER_TAILS_RE.sub("", core).strip()
        if len(stripped) >= 8:
            core = stripped

    safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", core)
    safe = re.sub(r"\s+", " ", safe).strip(" .-_")
    if len(safe) > 45:
        cut = safe[:45]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        safe = cut.strip(" .-_")

    if not safe:
        safe = re.sub(r'[\\/:*?"<>|\r\n\t]+', "-", fallback_id or "rota-shorts").strip("-") or "rota-shorts"

    return f"{safe}.mp4"


def parse_frontmatter(content):
    """Extract YAML-style frontmatter dict and markdown body."""
    meta = {}
    body = content
    match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]*)$", content)
    if match:
        raw_meta = match.group(1)
        body = match.group(2)
        for line in raw_meta.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if v.startswith("[") and v.endswith("]"):
                meta[k] = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
            else:
                meta[k] = v
    return meta, body


def truncate_sentence(text, max_len=135):
    """Trim narrative text cleanly to the end of first sentence or word boundary."""
    t = clean_text_for_font(text)
    if not t:
        return ""
    if len(t) <= max_len:
        return t
    # Prefer ending cleanly at first sentence if reasonably informative
    for punct in (". ", "! ", "? "):
        idx = t.find(punct)
        if 35 <= idx <= max_len:
            return t[: idx + 1].strip()
    cut = t[:max_len]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(".,;:- ") + "..."


_DOT_PLACEHOLDER = "\x00"
_ROMAN_DOT_RE = re.compile(r"\b(I|II|III|IV|V|VI|VII|VIII|IX|X|XI|XII)\.(?=\s)")
_ABBR_DOT_RE = re.compile(
    r"\b(Dr|Prof|Doç|Yrd|St|Mr|Mrs|Ms|vb|vs|vd|bkz|örn|yy|km|dk|sn|no|No|sf)\.(?=\s)",
    flags=re.IGNORECASE,
)


def split_turkish_sentences(text):
    """
    Split narrative text into (segment, is_complete_sentence) pairs while protecting
    decimals (19.8, 05.30), ordinals (19. yüzyıl), Roman numerals (I. Carol), and abbreviations.
    """
    cleaned = clean_text_for_font(text).strip()
    if len(cleaned) >= 2 and cleaned[0] in "\"'“”«»" and cleaned[-1] in "\"'“”«»":
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return []

    protected = re.sub(r"(?<=\d)\.(?=\d)", _DOT_PLACEHOLDER, cleaned)
    protected = re.sub(r"\b(\d{1,3})\.(?=\s)", rf"\1{_DOT_PLACEHOLDER}", protected)
    protected = _ROMAN_DOT_RE.sub(rf"\1{_DOT_PLACEHOLDER}", protected)
    protected = _ABBR_DOT_RE.sub(rf"\1{_DOT_PLACEHOLDER}", protected)
    protected = re.sub(r"\.{3}|…", "\x01 ", protected)

    raw_parts = re.split(r"(?:\x01\s*|(?<=[.!?])\s+)", protected)
    results = []
    for raw in raw_parts:
        seg = raw.replace(_DOT_PLACEHOLDER, ".").strip(" \"'“”«»\t\r\n")
        if not seg:
            continue
        is_complete = bool(re.search(r"[.!?]$", seg)) and not seg.endswith(("..", "…", ":"))
        results.append((seg, is_complete))
    return results


def pick_complete_sentences(text, ideal_max=185, prefer_punchline=False):
    """
    Select 1 or 2 full, unchopped Turkish sentences. Never cuts mid-sentence or appends '...'.
    """
    parts = split_turkish_sentences(text)
    if not parts:
        return ""

    complete = [s for s, ok in parts if ok and len(s) >= 20]
    if complete:
        if prefer_punchline:
            if len(parts) > 1 and (not parts[0][1] or len(parts[0][0]) > ideal_max):
                bounded = [s for s in complete if 40 <= len(s) <= ideal_max]
                if bounded:
                    return bounded[-1]
                decent = [s for s in complete if len(s) >= 40]
                if decent:
                    return min(decent, key=len)
                return complete[-1]
            return complete[0]

        chosen = complete[0]
        if len(chosen) < 75 and len(complete) >= 2 and (len(chosen) + 1 + len(complete[1])) <= ideal_max:
            return f"{chosen} {complete[1]}"
        return chosen

    fallback = clean_text_for_font(text).strip().strip("\"'“”«»").rstrip(".:;,-… ")
    return f"{fallback}." if fallback else ""


def clean_full_headline(text):
    """Keep a section heading intact without chopping mid-word or mid-parenthesis."""
    h = clean_text_for_font(text).strip().rstrip(".")
    if len(h) > 95:
        stripped = re.sub(r"\s*\([^)]*\)\s*$", "", h).strip()
        if len(stripped) >= 20:
            h = stripped
    return h


def ensure_sentence_end(text, default_punct="."):
    """Ensure spoken text finishes cleanly on terminal punctuation."""
    s = (text or "").strip().rstrip(":;,-… ")
    if not s:
        return ""
    if s[-1] in ".!?":
        return s
    return f"{s}{default_punct}"


def _extract_passport_rows(body, meta):
    """Extract up to 4 crisp (label, value) rows from HTML/Markdown table + frontmatter fallback."""
    rows = []
    # 1. HTML table rows
    for tr_match in re.finditer(r"<tr[^>]*>([\s\S]*?)</tr>", body, flags=re.IGNORECASE):
        cells = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr_match.group(1), flags=re.IGNORECASE)
        if len(cells) >= 2:
            k = clean_text_for_font(cells[0]).rstrip(":")
            v = clean_text_for_font(cells[1])
            if k and v and k.lower() not in ("bilgi", "parametre", "özellik"):
                rows.append((k, truncate_sentence(v, 54)))

    # 2. Markdown table rows if no HTML rows found
    if not rows:
        for line in body.splitlines():
            stripped = line.strip()
            if stripped.startswith("|") and stripped.endswith("|"):
                parts = [clean_text_for_font(p).rstrip(":") for p in stripped.strip("|").split("|")]
                if len(parts) >= 2:
                    k, v = parts[0], parts[1]
                    if (
                        k
                        and v
                        and not set(k).issubset({"-", ":"})
                        and k.lower() not in ("bilgi", "parametre", "özellik")
                    ):
                        rows.append((k, truncate_sentence(v, 54)))

    # Frontmatter fallback if still sparse
    if len(rows) < 2:
        if meta.get("country"):
            rows.append(("Bölge", truncate_sentence(meta["country"], 54)))
        if meta.get("duration"):
            rows.append(("Mesafe & Süre", truncate_sentence(meta["duration"], 54)))
        if meta.get("locomotive"):
            rows.append(("Lokomotif", truncate_sentence(meta["locomotive"], 54)))

    # Keep concise labels and up to 4 most helpful rows
    compact = []
    for k, v in rows:
        k_short = truncate_sentence(k, 24).rstrip(".")
        v_short = truncate_sentence(v, 54)
        if k_short and v_short:
            compact.append((k_short, v_short))
        if len(compact) == 4:
            break
    return compact


_STOP_WORDS_TR = {
    "bir", "ve", "ile", "olan", "için", "gibi", "kadar", "daha", "çok", "sonra",
    "önce", "ama", "fakat", "ancak", "veya", "hem", "bu", "şu", "o", "de", "da",
    "ki", "mi", "mu", "mı", "mü", "her", "ilk", "son", "durak", "adım", "giriş",
    "varış", "yolculuk", "tren", "treni", "hattı", "rota", "rotası", "dünya",
    "manzara", "manzarası", "fotoğrafı", "gezisi", "demiryolu", "özel", "tam",
    "sadece", "artık", "burada", "oradan", "buradan", "büyük", "tarihi", "eski",
}

_VISUAL_SCENE_ROOTS = (
    "viyadü", "köprü", "kemer", "çukur", "yıldız", "gökyüz", "parılda", "otel",
    "kanyon", "vadi", "buzul", "kumsal", "liman", "fener", "kulübe", "sokak",
    "üzüm", "bağ", "kompartıman", "vagon", "maun", "kristal", "peron", "gar",
    "istasyon", "şelale", "nehir", "göl", "karlı", "zirve", "bazilika", "kilise",
    "kaktüs", "palmiye", "okyanus", "deniz", "duman", "buhar", "lokomotif",
)

_FILENAME_SEMANTIC_MAP = {
    "carriage": ["vagon", "kompartıman"],
    "interior": ["vagon", "kompartıman", "ahşap"],
    "viaduct": ["viyadük", "kemer"],
    "bridge": ["köprü", "kemer"],
    "harbour": ["liman", "okyanus"],
    "spiral": ["dairesel", "spiral"],
    "canyon": ["kanyon", "nehir"],
    "mountain": ["dağ", "zirve"],
    "mountains": ["dağ", "zirve"],
    "river": ["nehir"],
    "sunset": ["günbatımı", "savana"],
    "night": ["gece"],
    "morning": ["sabah", "gündoğum"],
    "waterfall": ["şelale"],
    "arrival": ["varış", "gar"],
    "departure": ["kalkış", "ayrılış"],
}


def _tokenize_keywords(text):
    """Extract lowercase meaningful Turkish/proper-noun tokens from text."""
    clean = clean_text_for_font(text)
    raw_words = re.findall(r"[0-9A-Za-zÇĞİÖŞÜçğıöşüÂÎÛâîû]{3,}", clean)
    out = []
    for w in raw_words:
        wl = tr_lower(w)
        if wl.isdigit() or wl in _STOP_WORDS_TR:
            continue
        if wl not in out:
            out.append(wl)
    return out


def _tokens_match(a, b):
    """Match two Turkish-inflected tokens via safe root/prefix overlap."""
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) >= 4 and len(b) >= 4:
        common = 0
        for ca, cb in zip(a, b):
            if ca == cb:
                common += 1
            else:
                break
        min_len = min(len(a), len(b))
        if common >= 5 or (common >= 4 and min_len <= 5):
            return True
    if len(a) >= 3 and len(b) >= 3 and (a in ("çay", "dağ", "kar", "göl", "bağ") or b in ("çay", "dağ", "kar", "göl", "bağ")):
        short, long_w = (a, b) if len(a) <= len(b) else (b, a)
        if len(short) == 3 and long_w.startswith(short):
            return True
    return False


def _is_credit_caption(text):
    low = tr_lower(text or "")
    return any(
        marker in low
        for marker in (
            "http://", "https://", "commons.wikimedia", "creativecommons",
            "cc by", "own work", "eigenes werk", "eie werk", "photo taken by",
            "flickr.com", "redirect/page",
        )
    )


def _is_generic_alt(text, route_title=""):
    low = tr_lower(text or "")
    if not low:
        return True
    if any(g in low for g in ("demiryolu gezisi fotoğrafı", "rota görseli", "scenic train", "35mm film")):
        return True
    if route_title and low == tr_lower(route_title):
        return True
    return False


def _extract_image_keywords(alt, caption, fname, route_title=""):
    """Collect semantic tokens from meaningful alt text, caption, and non-generated filename."""
    tokens = []

    def add_words(words):
        for w in words:
            if w not in tokens:
                tokens.append(w)

    if not _is_generic_alt(alt, route_title=route_title):
        add_words(_tokenize_keywords(alt))

    if caption and not _is_credit_caption(caption):
        add_words(_tokenize_keywords(caption))

    stem = Path(fname).stem.lower()
    if not stem.startswith("ai-ref"):
        for part in re.split(r"[-_.\s]+", stem):
            if len(part) < 3 or part.isdigit():
                continue
            if part in _FILENAME_SEMANTIC_MAP:
                add_words(_FILENAME_SEMANTIC_MAP[part])
            elif part not in ("train", "trains", "rail", "railway", "express", "view", "photo"):
                add_words([part])

    return tokens


def _normalize_markdown_body(body):
    """Strip HTML tables and unwrap heading-prefixed image tags left by visual edits."""
    cleaned = re.sub(r"<table[\s\S]*?</table>", "\n", body or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"^#{1,6}\s+(!\[[^\]]*\]\([^)]+\))", r"\1", cleaned, flags=re.MULTILINE)
    return cleaned


def _reassign_border_images(sections, route_title=""):
    """
    If an image has clear landmark/caption keywords that do not match its parent section
    at all, bind it to the image-less ### stop section whose heading explicitly names it.
    """
    for sec in sections:
        if not sec["images"]:
            continue
        kept = []
        for img_info in sec["images"]:
            kws = img_info.get("keywords") or []
            if not kws:
                kept.append(img_info)
                continue

            cur_tokens = _tokenize_keywords(sec["heading"] + " " + " ".join(sec["paras"]))
            overlaps_cur = any(_tokens_match(kw, ct) for kw in kws for ct in cur_tokens)
            if overlaps_cur:
                kept.append(img_info)
                continue

            best_target = None
            best_score = 0
            for cand in sections:
                if cand is sec or cand["images"] or cand["kind"] != "h3":
                    continue
                head_tokens = _tokenize_keywords(cand["heading"])
                score = sum(1 for kw in kws if any(_tokens_match(kw, ht) for ht in head_tokens))
                if score > best_score:
                    best_score = score
                    best_target = cand

            if best_target is not None and best_score >= 1:
                best_target["images"].append(img_info)
            else:
                kept.append(img_info)
        sec["images"] = kept


def _parse_sections_with_images(body, valid_images, route_title=""):
    """
    Parse markdown sections chronologically while binding each embedded article image
    and its preceding paragraph to the exact section containing it.
    Returns (sections, ordered_markdown_images).
    """
    normalized = _normalize_markdown_body(body)
    lines = normalized.splitlines()

    sections = []
    ordered_md_images = []
    cur_h2 = None
    cur_h3 = None
    in_skipped_h2 = False
    last_para = None

    skip_h2_keywords = ("pasaport", "heybesi", "pratik", "notlar", "ipuç", "vesikas")
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.strip()
        if not s or s == "---" or s.startswith(">") or s.startswith("|"):
            i += 1
            continue

        # Image line inside article
        img_m = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)", s)
        if img_m:
            alt_text = clean_text_for_font(img_m.group(1))
            src_raw = img_m.group(2).strip()
            fname = src_raw.split("/")[-1].split("?")[0]

            raw_caption = ""
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                nxt = lines[j].strip()
                cap_m = re.match(r"^\*(.+)\*$", nxt)
                if cap_m and not nxt.startswith("* **"):
                    raw_caption = cap_m.group(1).strip()
                    i = j

            clean_caption = "" if _is_credit_caption(raw_caption) else clean_text_for_font(raw_caption)
            img_path = valid_images.get(fname)
            if img_path is not None:
                if img_path not in ordered_md_images:
                    ordered_md_images.append(img_path)
                target_sec = cur_h3 if cur_h3 is not None else cur_h2
                if target_sec is not None and not in_skipped_h2:
                    target_sec["images"].append({
                        "path": img_path,
                        "fname": fname,
                        "alt": alt_text,
                        "caption": clean_caption,
                        "keywords": _extract_image_keywords(alt_text, clean_caption, fname, route_title=route_title),
                        "preceding_para": last_para or "",
                    })
                last_para = None
            i += 1
            continue

        # Standalone italic caption line (not already consumed above)
        if re.match(r"^\*[^*]+\*$", s):
            i += 1
            continue

        m1 = re.match(r"^#\s+(.+)$", s)
        if m1:
            i += 1
            continue

        m3 = re.match(r"^###\s+(.+)$", s)
        if m3:
            if not in_skipped_h2:
                heading = clean_text_for_font(m3.group(1))
                heading = re.sub(r"^\d+\.\s*", "", heading).strip()
                cur_h3 = {"kind": "h3", "heading": heading, "paras": [], "images": []}
                sections.append(cur_h3)
                last_para = None
            i += 1
            continue

        m2 = re.match(r"^##\s+(.+)$", s)
        if m2:
            cur_h3 = None
            last_para = None
            heading = clean_text_for_font(m2.group(1))
            if any(kw in tr_lower(heading) for kw in skip_h2_keywords):
                in_skipped_h2 = True
                cur_h2 = None
            else:
                in_skipped_h2 = False
                cur_h2 = {"kind": "h2", "heading": heading, "paras": [], "images": []}
                sections.append(cur_h2)
            i += 1
            continue

        # Short standalone bullet subheadings converted in WYSIWYG (e.g. '* Berekvam Kesişen Hatlar')
        if s.startswith("* ") or s.startswith("- "):
            raw_bullet = s[2:].strip()
            clean_bullet = clean_text_for_font(raw_bullet)
            if (
                not in_skipped_h2
                and cur_h2 is not None
                and "**" not in raw_bullet
                and 4 <= len(clean_bullet) <= 75
                and not clean_bullet.endswith((".", "!", "?", ";", ":"))
                and not _is_credit_caption(raw_bullet)
            ):
                cur_h3 = {"kind": "h3", "heading": clean_bullet, "paras": [], "images": []}
                sections.append(cur_h3)
                last_para = None
            i += 1
            continue

        if not in_skipped_h2:
            prose = clean_text_for_font(s)
            if len(prose) >= 25 and not _is_credit_caption(s):
                target_sec = cur_h3 if cur_h3 is not None else cur_h2
                if target_sec is not None:
                    target_sec["paras"].append(prose)
                    last_para = prose

        i += 1

    _reassign_border_images(sections, route_title=route_title)
    usable = [sec for sec in sections if sec["heading"] and sec["paras"]]
    return usable, ordered_md_images


def select_visually_aligned_sentences(section, img_info=None, ideal_max=185):
    """
    Pick 1 or 2 complete Turkish sentences from a section that best match its heading,
    embedded image semantics, visual landscape terms, and direct image proximity.
    """
    paras = section.get("paras") or []
    if not paras:
        return ""

    head_tokens = _tokenize_keywords(section.get("heading", ""))
    img_tokens = (img_info or {}).get("keywords") or []
    prec_para = (img_info or {}).get("preceding_para") or ""

    candidates = []
    for p_idx, p in enumerate(paras):
        sents = split_turkish_sentences(p)
        in_prec = bool(prec_para and p == prec_para)
        for s_idx, (sent, ok) in enumerate(sents):
            if ok and len(sent) >= 24:
                candidates.append({
                    "p_idx": p_idx,
                    "s_idx": s_idx,
                    "text": sent,
                    "tokens": _tokenize_keywords(sent),
                    "in_prec": in_prec,
                })

    if not candidates:
        return pick_complete_sentences(" ".join(paras[:2]), ideal_max=ideal_max, prefer_punchline=False)

    best_idx = 0
    best_score = -9999
    for idx, c in enumerate(candidates):
        stoks = c["tokens"]
        score = 0
        # Heading keyword overlap
        score += sum(4 for ht in head_tokens if any(_tokens_match(ht, st) for st in stoks))
        # Image alt/caption/filename keyword overlap (highest priority for visual-text harmony)
        score += sum(10 for it in img_tokens if any(_tokens_match(it, st) for st in stoks))
        # Concrete visual scenery cue density
        low_sent = tr_lower(c["text"])
        visual_hits = sum(1 for root in _VISUAL_SCENE_ROOTS if root in low_sent)
        score += min(4, visual_hits) * 3
        # Bonus if sentence belongs directly to paragraph immediately before image
        if c["in_prec"]:
            score += 4
        # Length comfort window
        slen = len(c["text"])
        if 48 <= slen <= ideal_max:
            score += 2
        elif slen > ideal_max + 45:
            score -= 5

        if score > best_score:
            best_score = score
            best_idx = idx

    chosen = candidates[best_idx]
    # If the best sentence is quite short, pair cleanly with an adjacent sentence in the same paragraph
    if len(chosen["text"]) < 72:
        if best_idx + 1 < len(candidates) and candidates[best_idx + 1]["p_idx"] == chosen["p_idx"]:
            combined = f"{chosen['text']} {candidates[best_idx + 1]['text']}"
            if len(combined) <= ideal_max:
                return combined
        if best_idx - 1 >= 0 and candidates[best_idx - 1]["p_idx"] == chosen["p_idx"]:
            combined = f"{candidates[best_idx - 1]['text']} {chosen['text']}"
            if len(combined) <= ideal_max:
                return combined

    return chosen["text"]


def _extract_tip(body):
    """Extract first practical tip bullet as a complete sentence if available."""
    for line in body.splitlines():
        s = line.strip()
        m = re.match(r"^(?:\*|-|\d+\.)\s+(.+)$", s)
        if m:
            txt = clean_text_for_font(m.group(1))
            if len(txt) >= 25:
                return pick_complete_sentences(txt, ideal_max=165, prefer_punchline=False)
    return ""


def parse_route_for_shorts(route_id):
    """Parse route markdown & images into visually-aligned Shorts story scenes with complete sentences."""
    route_dir = ROUTES_DIR / route_id
    index_file = route_dir / "index.md"
    if not index_file.exists():
        raise FileNotFoundError(f"'{route_id}' rotası diskte bulunamadı ({index_file}).")

    content = index_file.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(content)

    raw_title = meta.get("title") or meta.get("route_name") or route_id
    title = clean_text_for_font(raw_title)
    country = clean_text_for_font(meta.get("country") or "Dünya Demiryolları")

    # Collect valid image files on disk
    images_dir = route_dir / "images"
    valid_images = {}
    if images_dir.exists():
        for img in sorted(images_dir.iterdir()):
            if img.is_file() and not img.name.startswith(".") and img.stat().st_size > 500:
                valid_images[img.name] = img

    sections, markdown_images = _parse_sections_with_images(body, valid_images, route_title=title)

    # CRITICAL RULE: Never mix deleted/unreferenced directory images if the article has its own images
    ordered_images = list(markdown_images) if markdown_images else list(valid_images.values())

    # Opening blockquote epigraph (always complete, never chopped mid-sentence)
    epigraph = ""
    quote_lines = []
    for line in body.splitlines():
        s = line.strip()
        if s.startswith(">"):
            quote_lines.append(s.lstrip("> "))
        elif quote_lines:
            break
    if quote_lines:
        epigraph = pick_complete_sentences(" ".join(quote_lines), ideal_max=190, prefer_punchline=True)
    if not epigraph:
        for line in body.splitlines():
            s = clean_text_for_font(line)
            if len(s) >= 40 and not line.strip().startswith("#"):
                epigraph = pick_complete_sentences(s, ideal_max=185, prefer_punchline=False)
                break

    tip_text = _extract_tip(body)

    short_title = title
    if ":" in title:
        after = title.split(":", 1)[1].strip()
        if len(after) >= 6:
            short_title = after

    # Prioritize narrative sections that actually own a photograph in the article
    img_h3 = [s for s in sections if s["kind"] == "h3" and s["images"]]
    img_any = [s for s in sections if s["images"]]

    if len(img_h3) >= 3:
        highlight_candidates = img_h3[:4]
    elif len(img_any) >= 2:
        highlight_candidates = img_any[:3]
    else:
        h3_all = [s for s in sections if s["kind"] == "h3"]
        highlight_candidates = h3_all[:3] if len(h3_all) >= 2 else sections[:3]

    scenes = []

    # Scene 1: Intro (uses lead markdown image matching the opening station/train mood)
    intro_body = epigraph or "Rayların ötesinde unutulmaz bir demiryolu serüveni."
    if epigraph:
        intro_narration = ensure_sentence_end(f"Hazır mısınız? {short_title}! {epigraph}", ".")
    else:
        intro_narration = ensure_sentence_end(
            f"Hazır mısınız? {short_title}! Rayların ötesinde unutulmaz bir serüven!", "!"
        )
    intro_sec_imgs = next((s["images"] for s in sections if s["kind"] == "h2" and s["images"]), None)
    intro_img = intro_sec_imgs[0]["path"] if intro_sec_imgs else (ordered_images[0] if ordered_images else None)
    scenes.append({
        "kind": "intro",
        "badge": tr_upper(country),
        "headline": title,
        "body": intro_body,
        "rows": [],
        "narration": intro_narration,
        "base_duration": 5.5,
        "image_path": intro_img,
    })

    # Scenes 2-5: Highlight scenes paired 1-to-1 with their section's photograph & visually-aligned text
    summary_budget = 175 if len(highlight_candidates) >= 4 else 185
    used_highlight_imgs = []
    for idx, sec in enumerate(highlight_candidates, start=1):
        img_info = sec["images"][0] if sec["images"] else None
        if img_info:
            sc_img = img_info["path"]
        elif ordered_images:
            sc_img = ordered_images[idx % len(ordered_images)]
        else:
            sc_img = None
        if sc_img is not None:
            used_highlight_imgs.append(sc_img)

        headline = clean_full_headline(sec["heading"])
        summary = select_visually_aligned_sentences(sec, img_info=img_info, ideal_max=summary_budget)
        head_spoken = headline if headline.endswith(("!", "?", ".")) else f"{headline}!"
        spoken_text = f"{head_spoken} {summary}" if summary else head_spoken
        scenes.append({
            "kind": "highlight",
            "badge": f"0{idx} • ÖNE ÇIKAN DURAK",
            "headline": headline,
            "body": summary,
            "rows": [],
            "narration": ensure_sentence_end(spoken_text, "."),
            "base_duration": 7.0 if len(highlight_candidates) >= 4 else 7.5,
            "image_path": sc_img,
        })

    if not highlight_candidates and tip_text:
        scenes.append({
            "kind": "highlight",
            "badge": "01 • GEZGİN TÜYOSU",
            "headline": "Yolculuk İpucu",
            "body": tip_text,
            "rows": [],
            "narration": ensure_sentence_end(f"Küçük bir gezgin tüyosu! {tip_text}", "."),
            "base_duration": 7.0,
            "image_path": ordered_images[0] if ordered_images else None,
        })

    # Final Outro Scene: prefer any unused article photo, else route hero image (avoid repeating previous scene photo)
    last_scene_img = scenes[-1]["image_path"] if scenes else None
    unused_md_imgs = [p for p in ordered_images if p not in used_highlight_imgs and p != last_scene_img]
    if unused_md_imgs:
        outro_img = unused_md_imgs[-1]
    elif ordered_images:
        outro_img = ordered_images[0] if ordered_images[0] != last_scene_img else ordered_images[-1]
    else:
        outro_img = None

    scenes.append({
        "kind": "outro",
        "badge": "LOCOMOTION",
        "headline": "LOCOMOTION",
        "body": short_title,
        "rows": [],
        "narration": "Bu eşsiz tren yolculuğunun tüm detayları ve haritası için LocoMotion'ı mutlaka ziyaret edin!",
        "base_duration": 5.2,
        "image_path": outro_img,
    })

    return {
        "id": route_id,
        "title": title,
        "short_title": short_title,
        "country": country,
        "scenes": scenes,
    }


def _wrap_text(draw, text, font, max_width, max_lines=4):
    """Word-wrap text strictly inside max_width pixels using actual glyph measurements."""
    words = (text or "").split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        trial = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), trial, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = trial
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if len(lines) < max_lines and cur:
        lines.append(cur)

    # Ensure last line gets ellipsis if truncated by max_lines or a single giant word exceeds width
    if len(lines) == max_lines:
        consumed = sum(len(l.split()) for l in lines)
        if consumed < len(words):
            last = lines[-1]
            while last and (draw.textbbox((0, 0), last + "...", font=font)[2] > max_width):
                parts = last.split()
                if len(parts) > 1:
                    last = " ".join(parts[:-1])
                else:
                    last = last[:-1]
            lines[-1] = last.rstrip(".,;:- ") + "..."
    return lines


def _wrap_lines_untruncated(draw, text, font, max_width):
    """Word-wrap all words cleanly inside max_width without ever dropping words or adding ellipsis."""
    words = (text or "").split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        trial = f"{cur} {w}"
        bbox = draw.textbbox((0, 0), trial, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def _measure_lines_height(draw, lines, font, line_gap=10):
    """Compute exact rendered height in pixels for a list of wrapped lines."""
    if not lines:
        return 0
    total_h = 0
    for idx, line in enumerate(lines):
        bbox = draw.textbbox((0, 0), line, font=font)
        line_h = max(bbox[3] - bbox[1], font.size if hasattr(font, "size") else 24)
        total_h += line_h
        if idx < len(lines) - 1:
            total_h += line_gap
    return total_h


def _fit_text_block(draw, text, font_role, size_steps, max_width, max_lines):
    """Choose the largest font in size_steps where text fits within max_lines without any cutoff."""
    best = None
    for sz in size_steps:
        font = load_font(font_role, sz)
        lines = _wrap_lines_untruncated(draw, text, font, max_width)
        best = (font, lines)
        if len(lines) <= max_lines:
            return best
    return best


def _draw_lines(draw, lines, x, y, font, fill, line_gap=10):
    """Draw wrapped lines starting at (x, y) and return bottom Y coordinate."""
    cur_y = y
    for line in lines:
        bbox = draw.textbbox((0, 0), line, font=font)
        line_h = max(bbox[3] - bbox[1], font.size if hasattr(font, "size") else 24)
        draw.text((x, cur_y), line, font=font, fill=fill)
        cur_y += line_h + line_gap
    return cur_y


def _draw_pill(draw, x, y, text, font, bg_rgba, border_rgba, text_rgba):
    """Draw a rounded badge pill and return its bottom Y coordinate."""
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 22, 11
    rect = [x, y, x + tw + pad_x * 2, y + th + pad_y * 2]
    draw.rounded_rectangle(rect, radius=24, fill=bg_rgba, outline=border_rgba, width=2)
    draw.text((x + pad_x, y + pad_y - bbox[1]), text, font=font, fill=text_rgba)
    return rect[3]


def _measure_pill_height(draw, text, font):
    """Return total pixel height of a rounded badge pill."""
    bbox = draw.textbbox((0, 0), text, font=font)
    return (bbox[3] - bbox[1]) + 22


def prepare_scene_bg(img_path, out_jpg, target_size=(BG_WIDTH, BG_HEIGHT)):
    """Prepare 1200x2134 RGB aspect-filled photo (or rich emerald gradient fallback)."""
    tw, th = target_size
    if img_path and Path(img_path).exists():
        with Image.open(img_path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            fitted = ImageOps.fit(im, (tw, th), method=Image.Resampling.LANCZOS, centering=(0.5, 0.45))
            fitted.save(out_jpg, format="JPEG", quality=92)
            return

    # Synthetic fallback gradient if route has no photo on disk
    bg = Image.new("RGB", (tw, th), (21, 50, 48))
    draw = ImageDraw.Draw(bg)
    for y in range(th):
        ratio = y / max(th - 1, 1)
        r = int(21 * (1 - ratio) + 10 * ratio)
        g = int(56 * (1 - ratio) + 26 * ratio)
        b = int(52 * (1 - ratio) + 25 * ratio)
        draw.line([(0, y), (tw, y)], fill=(r, g, b))
    bg.save(out_jpg, format="JPEG", quality=92)


def render_scene_overlay(scene, scene_idx, total_scenes, out_png):
    """Render a crisp 1080x1920 RGBA editorial overlay staying within Shorts safe zones."""
    canvas = Image.new("RGBA", (VIDEO_WIDTH, VIDEO_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    # Top vignette gradient (y=0..340) & deep lower editorial vignette (y=680..1920)
    for y in range(340):
        alpha = int(175 * ((1 - y / 340) ** 1.4))
        draw.line([(0, y), (VIDEO_WIDTH, y)], fill=(12, 26, 25, alpha))

    grad_start = 680
    for y in range(grad_start, VIDEO_HEIGHT):
        t = (y - grad_start) / (VIDEO_HEIGHT - grad_start)
        alpha = int(min(232, 232 * (t ** 1.15)))
        draw.line([(0, y), (VIDEO_WIDTH, y)], fill=(11, 25, 24, alpha))

    # Segmented progress bar across top safe area (y=76)
    bar_x0, bar_x1, bar_y = 64, VIDEO_WIDTH - 64, 76
    gap = 12
    seg_w = (bar_x1 - bar_x0 - gap * (total_scenes - 1)) / max(total_scenes, 1)
    for i in range(total_scenes):
        sx0 = int(bar_x0 + i * (seg_w + gap))
        sx1 = int(sx0 + seg_w)
        fill_col = (200, 150, 62, 240) if i <= scene_idx else (255, 255, 255, 72)
        draw.rounded_rectangle([sx0, bar_y, sx1, bar_y + 7], radius=4, fill=fill_col)

    # Top brand header well inside top safe zone
    font_brand = load_font("sans_bold", 25)
    draw.text((64, 110), "LOCOMOTION  •  DEMİRYOLU KEŞİF", font=font_brand, fill=(244, 235, 217, 230))
    draw.rectangle([64, 152, 168, 156], fill=(200, 150, 62, 230))

    # Primary Safe Zone Card Bounds (avoiding bottom 330px & right 150px YouTube Shorts chrome)
    safe_x = 64
    safe_right = 920
    safe_w = safe_right - safe_x  # 856 px

    f_lbl = load_font("sans_bold", 23)

    gold = (200, 150, 62, 255)
    cream = (250, 247, 240, 255)
    muted_cream = (224, 218, 206, 245)
    card_bg = (16, 40, 38, 218)

    kind = scene["kind"]

    if kind == "intro":
        pill_text = clean_text_for_font(scene["badge"])
        pill_font = load_font("sans_bold", 26)
        for p_sz in (26, 23, 20):
            cand_font = load_font("sans_bold", p_sz)
            pb = draw.textbbox((0, 0), pill_text, font=cand_font)
            pill_font = cand_font
            if (pb[2] - pb[0]) + 48 <= safe_w:
                break

        title_font, title_lines = _fit_text_block(
            draw, scene["headline"], "serif_bold", (60, 52, 46, 40), safe_w, max_lines=4
        )
        quote_clean = (scene["body"] or "").strip(" \"'“”«»")
        quote_font, quote_lines = _fit_text_block(
            draw, f'"{quote_clean}"', "serif_italic", (34, 31, 28, 25), safe_w, max_lines=6
        )

        pill_h = _measure_pill_height(draw, pill_text, pill_font)
        title_h = _measure_lines_height(draw, title_lines, title_font, line_gap=10)
        quote_h = _measure_lines_height(draw, quote_lines, quote_font, line_gap=10)
        total_h = pill_h + 24 + title_h + 16 + 5 + 24 + quote_h

        cur_y = max(520, min(860, 1565 - total_h))
        cur_y = _draw_pill(
            draw, safe_x, cur_y, pill_text, pill_font,
            (200, 150, 62, 240), (244, 216, 158, 255), (17, 36, 34, 255),
        ) + 24
        cur_y = _draw_lines(draw, title_lines, safe_x, cur_y, title_font, cream, line_gap=10) + 16
        draw.rectangle([safe_x, cur_y, safe_x + 120, cur_y + 5], fill=gold)
        cur_y += 24
        _draw_lines(draw, quote_lines, safe_x, cur_y, quote_font, muted_cream, line_gap=10)

    elif kind == "highlight":
        inner_x = safe_x + 40
        inner_w = safe_w - 72
        head_font, head_lines = _fit_text_block(
            draw, scene["headline"], "serif_bold", (44, 38, 34, 30), inner_w, max_lines=3
        )
        body_font, body_lines = _fit_text_block(
            draw, scene["body"], "sans_regular", (33, 30, 27, 24), inner_w, max_lines=6
        )

        pill_h = _measure_pill_height(draw, scene["badge"], f_lbl)
        head_h = _measure_lines_height(draw, head_lines, head_font, line_gap=8)
        body_h = _measure_lines_height(draw, body_lines, body_font, line_gap=10)
        card_h = 34 + pill_h + 22 + head_h + 16 + body_h + 38

        card_bottom = 1565
        card_top = max(540, card_bottom - max(card_h, 340))

        draw.rounded_rectangle([safe_x, card_top, safe_right, card_bottom], radius=22, fill=card_bg, outline=(200, 150, 62, 150), width=2)
        draw.rounded_rectangle([safe_x, card_top, safe_x + 10, card_bottom], radius=6, fill=gold)

        cur_y = _draw_pill(
            draw, inner_x, card_top + 34, scene["badge"], f_lbl,
            (16, 40, 38, 240), gold, (244, 216, 158, 255),
        ) + 22
        cur_y = _draw_lines(draw, head_lines, inner_x, cur_y, head_font, cream, line_gap=8) + 16
        _draw_lines(draw, body_lines, inner_x, cur_y, body_font, muted_cream, line_gap=10)

    else:  # outro
        card_top = 700
        card_bottom = 1480
        draw.rounded_rectangle([safe_x, card_top, safe_right, card_bottom], radius=26, fill=(14, 34, 32, 224), outline=gold, width=3)

        cx = (safe_x + safe_right) // 2
        f_outro_big = load_font("serif_bold", 68)
        f_outro_sub = load_font("serif_italic", 36)
        f_cta = load_font("sans_bold", 28)

        # Gold ornamental line top
        draw.rectangle([cx - 90, card_top + 70, cx + 90, card_top + 75], fill=gold)

        b1 = draw.textbbox((0, 0), "LOCOMOTION", font=f_outro_big)
        draw.text((cx - (b1[2] - b1[0]) // 2, card_top + 115), "LOCOMOTION", font=f_outro_big, fill=cream)

        tag = "Rayların Ötesindeki Dünya"
        b2 = draw.textbbox((0, 0), tag, font=f_outro_sub)
        draw.text((cx - (b2[2] - b2[0]) // 2, card_top + 205), tag, font=f_outro_sub, fill=(230, 186, 102, 255))

        draw.line([(safe_x + 80, card_top + 285), (safe_right - 80, card_top + 285)], fill=(200, 150, 62, 120), width=2)

        f_outro_route, route_lines = _fit_text_block(
            draw, scene["body"], "sans_semibold", (34, 30, 26), safe_w - 100, max_lines=3
        )
        ry = card_top + 325
        for line in route_lines:
            bl = draw.textbbox((0, 0), line, font=f_outro_route)
            draw.text((cx - (bl[2] - bl[0]) // 2, ry), line, font=f_outro_route, fill=muted_cream)
            ry += 44

        cta_text = "Detaylı Rota Rehberi & Harita Sitede"
        bc = draw.textbbox((0, 0), cta_text, font=f_cta)
        cw = (bc[2] - bc[0]) + 56
        cy = card_bottom - 125
        draw.rounded_rectangle([cx - cw // 2, cy, cx + cw // 2, cy + 62], radius=31, fill=gold)
        draw.text((cx - (bc[2] - bc[0]) // 2, cy + 14), cta_text, font=f_cta, fill=(16, 36, 34, 255))

    canvas.save(out_png, format="PNG")


def _probe_media(file_path):
    """Inspect duration, width, height, size via ffprobe."""
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration,size:stream=codec_name,width,height",
        "-of", "json", str(file_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        return {}
    try:
        data = json.loads(res.stdout)
        fmt = data.get("format", {})
        streams = data.get("streams", [])
        vstream = next((s for s in streams if s.get("width")), {})
        return {
            "duration": float(fmt.get("duration", 0.0)),
            "size_bytes": int(fmt.get("size", 0) or Path(file_path).stat().st_size),
            "width": int(vstream.get("width", 0)),
            "height": int(vstream.get("height", 0)),
            "video_codec": vstream.get("codec_name", ""),
        }
    except Exception:
        return {}


def _fetch_google_tts_bytes(text, tl_code="tr"):
    """Fetch concatenated MP3 bytes from Google Translate TTS for a given language code."""
    q = clean_text_for_font(text)
    if not q:
        return None

    chunks = []
    while len(q) > 165:
        cut = q[:165]
        split_at = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "), cut.rfind(", "), cut.rfind(" "))
        if split_at < 40:
            split_at = 165
        chunks.append(q[: split_at + 1].strip())
        q = q[split_at + 1 :].strip()
    if q:
        chunks.append(q)

    raw_bytes = bytearray()
    for ch in chunks:
        url = (
            "https://translate.googleapis.com/translate_tts?"
            + urllib.parse.urlencode({"ie": "UTF-8", "tl": tl_code, "client": "tw-ob", "q": ch})
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)"})
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                part = resp.read()
                if len(part) < 400:
                    return None
                raw_bytes.extend(part)
        except Exception:
            return None

    return bytes(raw_bytes) if len(raw_bytes) >= 500 else None


def _master_vocal_mp3(raw_bytes, out_path, is_neural=True, fallback_filter=None):
    """Apply bright, lively vocal mastering via ffmpeg and write final MP3."""
    raw_file = out_path.parent / f"{out_path.stem}_raw.mp3"
    raw_file.write_bytes(raw_bytes)
    af = (
        NEURAL_CLARITY_AF
        if is_neural
        else (fallback_filter or VOICE_PRESETS["zephyr_cheerful"]["fallback_filter"])
    )
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", str(raw_file),
        "-af", af,
        "-c:a", "libmp3lame", "-b:a", "128k",
        str(out_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0 or not out_path.exists() or out_path.stat().st_size < 400:
        out_path.write_bytes(raw_bytes)
    return _probe_media(out_path).get("duration", 0.0)


def synthesize_scene_tts(
    text,
    out_mp3,
    country="",
    title="",
    pronunciation_mode="phonetic_tr",
    voice_preset="zephyr_cheerful",
):
    """Synthesize lively scene narration (Gemini Native Neural first, distinct preset fallback)."""
    voice_preset = resolve_voice_preset(voice_preset)
    cfg = VOICE_PRESETS[voice_preset]
    fb_filter = cfg["fallback_filter"]
    fb_label = cfg["fallback_label"]

    prep = analyze_and_prepare_narration(
        text,
        country=country,
        title=title,
        mode=pronunciation_mode,
        use_gemini=False,
    )

    out_path = Path(out_mp3)

    # Primary path: Gemini Native Neural TTS (natively multilingual & cheerful style-steered)
    ok_gemini, eng_label = synthesize_gemini_tts(
        prep["original"],
        out_path,
        preset=voice_preset,
        foreign_terms=prep.get("replacements", []),
        pronunciation_mode=pronunciation_mode,
    )
    if ok_gemini:
        dur = _probe_media(out_path).get("duration", 0.0)
        if dur > 0.2:
            return dur, prep, eng_label

    # Fallback path: Google Translate TTS + distinct vocal-tract/pitch preset mastering
    segments = prep.get("segments", [])
    if pronunciation_mode == "multilingual_tts" and len(segments) > 1:
        seg_files = []
        ok_multi = True
        for idx, seg in enumerate(segments):
            seg_bytes = _fetch_google_tts_bytes(seg["text"], tl_code=seg["lang"])
            if not seg_bytes:
                ok_multi = False
                break
            seg_path = out_path.parent / f"{out_path.stem}_seg_{idx}.mp3"
            _master_vocal_mp3(seg_bytes, seg_path, is_neural=False, fallback_filter=fb_filter)
            seg_files.append(seg_path)

        if ok_multi and len(seg_files) > 1:
            ff_in = []
            ff_filt = []
            concat_labels = []
            for idx, sp in enumerate(seg_files):
                ff_in.extend(["-i", str(sp)])
                ff_filt.append(
                    f"[{idx}:a]silenceremove=start_periods=1:start_silence=0.04:start_threshold=-50dB,"
                    f"areverse,silenceremove=start_periods=1:start_silence=0.04:start_threshold=-50dB,"
                    f"areverse,aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[s{idx}]"
                )
                concat_labels.append(f"[s{idx}]")
            ff_filt.append("".join(concat_labels) + f"concat=n={len(seg_files)}:v=0:a=1[outm]")
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                *ff_in,
                "-filter_complex", ";".join(ff_filt),
                "-map", "[outm]",
                "-c:a", "libmp3lame", "-b:a", "128k",
                str(out_path),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0:
                dur = _probe_media(out_path).get("duration", 0.0)
                if dur > 0.2:
                    return dur, prep, fb_label

    tr_bytes = _fetch_google_tts_bytes(prep["spoken_tr"], tl_code="tr")
    if not tr_bytes:
        return None, prep, None
    dur = _master_vocal_mp3(tr_bytes, out_path, is_neural=False, fallback_filter=fb_filter)
    return (dur if dur > 0.2 else None), prep, fb_label


def synthesize_voice_preview_mp3(voice_preset="zephyr_cheerful", pronunciation_mode="phonetic_tr"):
    """Synthesize a short MP3 voice sample so admins can audition each speaker preset."""
    voice_preset = resolve_voice_preset(voice_preset)
    sample = "Hazır mısınız? LocoMotion ile rayların ötesinde unutulmaz bir tren yolculuğuna çıkıyoruz!"
    with tempfile.TemporaryDirectory(prefix="locomotion_voice_preview_") as tmp_dir:
        tmp_mp3 = Path(tmp_dir) / "preview.mp3"
        dur, _, engine_used = synthesize_scene_tts(
            sample,
            tmp_mp3,
            country="İskoçya",
            title="LocoMotion",
            pronunciation_mode=pronunciation_mode,
            voice_preset=voice_preset,
        )
        if not dur or not tmp_mp3.exists():
            return None, None, "Ses önizlemesi üretilemedi."
        quota_note = None
        if engine_used and "(Yedek Motor)" in engine_used and get_last_gemini_status() == "quota_exceeded":
            quota_note = "Gemini TTS günlük ücretsiz kotası (10 istek/model) dolduğu için yedek ses profiliyle önizlendi."
        return tmp_mp3.read_bytes(), engine_used, quota_note


def generate_ambient_music(total_dur, out_wav, volume=0.18):
    """Synthesize bright, uplifting D-major travel underscore stereo WAV via ffmpeg."""
    pad_expr = (
        "0.22*sin(2*PI*146.83*t)*(0.55+0.45*cos(PI*t/4))"
        "+0.18*sin(2*PI*220.00*t)*(0.60+0.40*sin(2*PI*t/2))"
        "+0.16*sin(2*PI*293.66*t)*(0.65+0.35*sin(2*PI*2*t))"
        "+0.14*sin(2*PI*369.99*t)*(0.60+0.40*cos(PI*t/2))"
        "+0.11*sin(2*PI*440.00*t)*(0.55+0.45*sin(2*PI*t))"
        "+0.08*sin(2*PI*587.33*t)*(0.50+0.50*cos(2*PI*t))"
    )
    fade_out_start = max(0.5, total_dur - 2.0)
    af = f"highpass=f=220,lowpass=f=2400,afade=t=in:st=0:d=1.0,afade=t=out:st={fade_out_start:.2f}:d=2.0,volume={volume:.3f}"
    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"aevalsrc={pad_expr}:c=stereo:s=44100:d={total_dur:.2f}",
        "-af", af,
        str(out_wav),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Ortam müziği üretilemedi: {res.stderr.strip()}")


def build_mixed_audio(scenes, start_offsets, total_dur, audio_mode, tmp_dir):
    """Build final stereo AAC/WAV mix respecting audio_mode and strict duration."""
    out_audio = Path(tmp_dir) / "final_audio.wav"
    fallback_note = None

    if audio_mode == "silent":
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={total_dur:.2f}",
            str(out_audio),
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        return out_audio, "silent", fallback_note

    music_wav = Path(tmp_dir) / "ambient_music.wav"
    speech_clips = [sc.get("tts_path") for sc in scenes if sc.get("tts_path")]

    if audio_mode in ("voice_only", "voice_and_music") and speech_clips:
        last_speech_end = 0.0
        for i, sc in enumerate(scenes):
            if sc.get("tts_path") and sc.get("tts_dur"):
                eff_tts = sc["tts_dur"] / sc.get("atempo", 1.0)
                last_speech_end = max(last_speech_end, start_offsets[i] + SPEECH_LEAD_IN + eff_tts)
        audio_dur = max(total_dur, round(last_speech_end + 0.55, 3))

        if audio_mode == "voice_only":
            inputs = ["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={audio_dur:.3f}"]
            filter_parts = ["[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[base]"]
            mix_labels = ["[base]"]
            speech_vol = "1.15"
        else:
            generate_ambient_music(audio_dur, music_wav, volume=0.060)
            inputs = ["-i", str(music_wav)]
            filter_parts = ["[0:a]aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo[mus]"]
            mix_labels = ["[mus]"]
            speech_vol = "1.35"

        in_idx = 1
        for i, sc in enumerate(scenes):
            tpath = sc.get("tts_path")
            if not tpath:
                continue
            inputs.extend(["-i", str(tpath)])
            delay_ms = int(round((start_offsets[i] + SPEECH_LEAD_IN) * 1000))
            atempo = sc.get("atempo", 1.0)
            tempo_chain = f"atempo={atempo:.4f}," if atempo > 1.01 else ""
            lbl = f"[sp{i}]"
            filter_parts.append(
                f"[{in_idx}:a]{tempo_chain}aformat=sample_fmts=fltp:sample_rates=44100:channel_layouts=stereo,"
                f"volume={speech_vol},adelay={delay_ms}|{delay_ms}{lbl}"
            )
            mix_labels.append(lbl)
            in_idx += 1

        mix_str = "".join(mix_labels) + f"amix=inputs={len(mix_labels)}:duration=first:normalize=0,alimiter=limit=0.95[outa]"
        filter_parts.append(mix_str)
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            *inputs,
            "-filter_complex", ";".join(filter_parts),
            "-map", "[outa]",
            "-t", f"{audio_dur:.3f}",
            str(out_audio),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode == 0:
            return out_audio, audio_mode, fallback_note
        fallback_note = "Ses miksajı sırasında hata oluştu; fon müziği moduna geçildi."

    if audio_mode == "voice_only" and not speech_clips:
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={total_dur:.2f}",
            str(out_audio),
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        return out_audio, "silent", "Seslendirme servisine ulaşılamadığı için video sessiz üretildi."

    if audio_mode == "voice_and_music" and not speech_clips:
        fallback_note = "Türkçe seslendirme servisine ulaşılamadığı için sinematik fon müziği ile üretildi."

    generate_ambient_music(total_dur, music_wav, volume=0.20)
    return music_wav, "music", fallback_note


def get_route_shorts_preview(route_id):
    """Return detected languages, pronunciations, and aligned scene-image pairs for a route."""
    story = parse_route_for_shorts(route_id)
    result = preview_route_pronunciations(story)
    enriched_scenes = []
    for sp, sc in zip(result.get("scenes", []), story.get("scenes", [])):
        img_path = sc.get("image_path")
        img_name = img_path.name if img_path else None
        img_url = f"content/routes/{route_id}/images/{urllib.parse.quote(img_name)}" if img_name else None
        enriched_scenes.append({
            **sp,
            "badge": sc.get("badge", ""),
            "headline": sc.get("headline", ""),
            "body": sc.get("body", ""),
            "image_name": img_name,
            "image_url": img_url,
        })
    result["scenes"] = enriched_scenes
    return result


def generate_route_short(
    route_id,
    audio_mode="voice_only",
    custom_filename=None,
    max_duration=DEFAULT_MAX_DURATION,
    pronunciation_mode="phonetic_tr",
    voice_preset="zephyr_cheerful",
):
    """Generate a vertical 1080x1920 Shorts .mp4 video saved under exports/shorts/."""
    if audio_mode not in ("voice_only", "voice_and_music", "music", "silent"):
        audio_mode = "voice_only"
    if pronunciation_mode not in ("phonetic_tr", "multilingual_tts"):
        pronunciation_mode = "phonetic_tr"
    voice_preset = resolve_voice_preset(voice_preset)
    cap_dur = min(float(max_duration or DEFAULT_MAX_DURATION), 59.0)

    story = parse_route_for_shorts(route_id)
    scenes = story["scenes"]
    n_scenes = len(scenes)
    pron_summary = preview_route_pronunciations(story)
    voice_engines = []

    SHORTS_DIR.mkdir(parents=True, exist_ok=True)
    filename = make_short_title_filename(story["title"], fallback_id=route_id, custom_name=custom_filename)
    target_path = SHORTS_DIR / filename

    with tempfile.TemporaryDirectory(prefix="locomotion_shorts_") as tmp_dir:
        tmp = Path(tmp_dir)

        # 1. Optional lively Neural TTS synthesis per scene
        if audio_mode in ("voice_only", "voice_and_music"):
            for i, sc in enumerate(scenes):
                mp3_path = tmp / f"tts_{i}.mp3"
                tts_dur, _, engine_used = synthesize_scene_tts(
                    sc["narration"],
                    mp3_path,
                    country=story["country"],
                    title=story["title"],
                    pronunciation_mode=pronunciation_mode,
                    voice_preset=voice_preset,
                )
                if engine_used:
                    voice_engines.append(engine_used)
                if tts_dur:
                    sc["tts_path"] = mp3_path
                    sc["tts_dur"] = tts_dur
                else:
                    sc["tts_path"] = None
                    sc["tts_dur"] = 0.0
        else:
            for sc in scenes:
                sc["tts_path"] = None
                sc["tts_dur"] = 0.0

        def _compute_scene_timings(scene_list, tempo=1.0, tight=False):
            """Snap each scene to integer frames with guaranteed silence padding after speech."""
            last_idx = len(scene_list) - 1
            for idx_s, s in enumerate(scene_list):
                is_last = idx_s == last_idx
                if s.get("tts_path") and s.get("tts_dur"):
                    s["atempo"] = tempo
                    eff_tts = s["tts_dur"] / tempo
                    pad = (
                        (OUTRO_TAIL_PAD_TIGHT if tight else OUTRO_TAIL_PAD)
                        if is_last
                        else (SCENE_TAIL_PAD_TIGHT if tight else SCENE_TAIL_PAD)
                    )
                    raw_d = max(s["base_duration"], eff_tts + pad)
                else:
                    s["atempo"] = 1.0
                    raw_d = s["base_duration"]
                frames = max(int(math.ceil(raw_d * FPS)), 25)
                s["frames"] = frames
                s["duration"] = frames / FPS
            return round(sum(s["duration"] for s in scene_list) - max(len(scene_list) - 1, 0) * XFADE_DUR, 3)

        # 2. Enforce strict <= cap_dur WITHOUT ever truncating any spoken sentence
        def _solve_within_cap():
            dur_val = _compute_scene_timings(scenes, tempo=1.0, tight=False)
            if dur_val > cap_dur:
                dur_val = _compute_scene_timings(scenes, tempo=1.0, tight=True)
            if dur_val > cap_dur:
                speech_sum = sum(s.get("tts_dur", 0.0) for s in scenes if s.get("tts_path"))
                overhead = max(len(scenes) - 1, 0) * (SCENE_TAIL_PAD_TIGHT - XFADE_DUR) + OUTRO_TAIL_PAD_TIGHT + 0.25
                if speech_sum > 0 and cap_dur > overhead:
                    needed_tempo = min(1.22, max(1.0, speech_sum / (cap_dur - overhead)))
                    dur_val = _compute_scene_timings(scenes, tempo=needed_tempo, tight=True)
            return dur_val

        total_dur = _solve_within_cap()
        while total_dur > cap_dur and sum(1 for s in scenes if s["kind"] == "highlight") > 1:
            # Drop a middle highlight cleanly when >=3 exist so the climactic arrival photo/scene stays
            hl_indices = [i for i, s in enumerate(scenes) if s["kind"] == "highlight"]
            drop_idx = hl_indices[-2] if len(hl_indices) >= 3 else hl_indices[-1]
            scenes.pop(drop_idx)
            hl_num = 1
            for s in scenes:
                if s["kind"] == "highlight":
                    s["badge"] = f"0{hl_num} • ÖNE ÇIKAN DURAK"
                    hl_num += 1
            n_scenes = len(scenes)
            total_dur = _solve_within_cap()

        # Scene start timestamps considering xfade overlap
        start_offsets = []
        cursor = 0.0
        for sc in scenes:
            start_offsets.append(cursor)
            cursor += sc["duration"] - XFADE_DUR

        # 3. Prepare visuals (resized photos + Pillow editorial overlays)
        ff_inputs = []
        filter_chains = []
        for i, sc in enumerate(scenes):
            bg_jpg = tmp / f"bg_{i}.jpg"
            ov_png = tmp / f"ov_{i}.png"
            prepare_scene_bg(sc["image_path"], bg_jpg)
            render_scene_overlay(sc, i, n_scenes, ov_png)

            frames = sc["frames"]
            ff_inputs.extend(["-i", str(bg_jpg), "-i", str(ov_png)])
            bg_idx = i * 2
            ov_idx = i * 2 + 1

            # Alternate smooth zoom-in and zoom-out Ken Burns motion
            if i % 2 == 0:
                z_expr = f"min(1.10,1+0.10*on/{frames})"
            else:
                z_expr = f"max(1.0,1.10-0.10*on/{frames})"

            filter_chains.append(
                f"[{bg_idx}:v]zoompan=z='{z_expr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={frames}:s={VIDEO_WIDTH}x{VIDEO_HEIGHT}:fps={FPS},format=rgba[zb{i}];"
                f"[{ov_idx}:v]format=rgba[ov{i}];"
                f"[zb{i}][ov{i}]overlay=0:0:eof_action=repeat,settb=AVTB,fps={FPS},format=yuv420p[sc{i}]"
            )

        # Chain xfade across scenes
        if n_scenes == 1:
            filter_chains.append("[sc0]copy[vout]")
        else:
            prev = "[sc0]"
            offset_acc = 0.0
            for i in range(1, n_scenes):
                offset_acc += scenes[i - 1]["duration"] - XFADE_DUR
                out_lbl = "[vout]" if i == (n_scenes - 1) else f"[xf{i}]"
                filter_chains.append(
                    f"{prev}[sc{i}]xfade=transition=fade:duration={XFADE_DUR:.2f}:offset={offset_acc:.2f}{out_lbl}"
                )
                prev = out_lbl

        # 4. Build mixed audio
        audio_path, effective_audio_mode, fallback_note = build_mixed_audio(
            scenes, start_offsets, total_dur, audio_mode, tmp
        )
        audio_input_idx = n_scenes * 2
        ff_inputs.extend(["-i", str(audio_path)])

        # 5. Render final vertical H.264 + AAC .mp4 atomically (no -shortest to preserve complete audio tail)
        tmp_mp4 = SHORTS_DIR / f".tmp-{int(time.time())}-{route_id}.mp4"
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            *ff_inputs,
            "-filter_complex", ";".join(filter_chains),
            "-map", "[vout]",
            "-map", f"{audio_input_idx}:a",
            "-t", f"{total_dur:.3f}",
            "-c:v", "libopenh264", "-b:v", "3.5M", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            str(tmp_mp4),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            if tmp_mp4.exists():
                tmp_mp4.unlink()
            raise RuntimeError(f"FFmpeg video oluşturma hatası: {res.stderr.strip()}")

        probe = _probe_media(tmp_mp4)
        if probe.get("width", 0) <= 0 or probe.get("duration", 0.0) < 2.0:
            if tmp_mp4.exists():
                tmp_mp4.unlink()
            raise RuntimeError("Video akışı doğrulanamadı; üretilen MP4 boş görünüyor.")

        tmp_mp4.replace(target_path)

    probe = _probe_media(target_path)
    actual_dur = round(probe.get("duration") or total_dur, 2)
    size_bytes = probe.get("size_bytes") or target_path.stat().st_size
    chosen_engine = (
        max(set(voice_engines), key=voice_engines.count)
        if voice_engines
        else ("Fon Müziği" if effective_audio_mode == "music" else "Sessiz")
    )
    if (
        audio_mode in ("voice_only", "voice_and_music")
        and "(Yedek Motor)" in chosen_engine
        and get_last_gemini_status() == "quota_exceeded"
        and not fallback_note
    ):
        fallback_note = (
            "Gemini TTS günlük ücretsiz kotası (10 istek/model) dolduğu için "
            "seçilen konuşmacı profili yedek ses motoruyla uygulandı."
        )

    return {
        "success": True,
        "route_id": route_id,
        "title": story["title"],
        "short_title": story["short_title"],
        "filename": filename,
        "file_path": str(target_path),
        "relative_path": f"exports/shorts/{filename}",
        "stream_url": f"/api/shorts/file/{urllib.parse.quote(filename)}",
        "duration": actual_dur,
        "width": probe.get("width", VIDEO_WIDTH),
        "height": probe.get("height", VIDEO_HEIGHT),
        "size_bytes": size_bytes,
        "scene_count": n_scenes,
        "audio_mode_used": effective_audio_mode,
        "audio_fallback_note": fallback_note,
        "pronunciation_mode": pronunciation_mode,
        "voice_preset": voice_preset,
        "voice_engine_used": chosen_engine,
        "detected_languages": pron_summary.get("detected_languages", []),
        "pronunciation_replacements": pron_summary.get("replacements", []),
    }


def list_generated_shorts():
    """Return metadata list of locally saved .mp4 Shorts videos sorted newest-first."""
    items = []
    if not SHORTS_DIR.exists():
        return items
    files = [f for f in SHORTS_DIR.iterdir() if f.is_file() and f.suffix.lower() == ".mp4" and not f.name.startswith(".")]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    for f in files:
        st = f.stat()
        probe = _probe_media(f)
        items.append({
            "filename": f.name,
            "file_path": str(f),
            "relative_path": f"exports/shorts/{f.name}",
            "stream_url": f"/api/shorts/file/{urllib.parse.quote(f.name)}",
            "size_bytes": st.st_size,
            "updated_at": int(st.st_mtime),
            "duration": round(probe.get("duration", 0.0), 2),
            "width": probe.get("width", VIDEO_WIDTH),
            "height": probe.get("height", VIDEO_HEIGHT),
        })
    return items


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="LocoMotion Rota Shorts Video Üretici")
    parser.add_argument("route_id", help="content/routes/ altındaki rota klasör adı")
    parser.add_argument("--audio", default="voice_only", choices=["voice_only", "voice_and_music", "music", "silent"])
    parser.add_argument("--pronunciation", default="phonetic_tr", choices=["phonetic_tr", "multilingual_tts"])
    parser.add_argument("--voice", default="zephyr_cheerful", choices=list(VOICE_PRESETS.keys()))
    parser.add_argument("--name", default=None, help="Özel dosya adı")
    parser.add_argument("--max-duration", type=float, default=DEFAULT_MAX_DURATION)
    args = parser.parse_args()

    result = generate_route_short(
        args.route_id,
        audio_mode=args.audio,
        custom_filename=args.name,
        max_duration=args.max_duration,
        pronunciation_mode=args.pronunciation,
        voice_preset=args.voice,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
