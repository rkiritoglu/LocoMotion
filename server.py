#!/usr/bin/env python3
"""
LocoMotion Backend Server & Content Management API
Standard Python 3 library only - zero external dependencies required.
"""

import http.server
import socket
import socketserver
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import subprocess
import base64
import time
import random
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.shorts_generator import (
    generate_route_short,
    get_route_shorts_preview,
    list_generated_shorts,
    SHORTS_DIR,
    synthesize_voice_preview_mp3,
)

CONTENT_DIR = BASE_DIR / "content"
ROUTES_DIR = CONTENT_DIR / "routes"
CONFIG_FILE = BASE_DIR / "config.json"
SUGGESTIONS_FILE = CONTENT_DIR / "suggestions.json"
ROUTES_MANIFEST_FILE = CONTENT_DIR / "routes.json"
PORT = 8080

INITIAL_ROUTE_CREATED_AT = {
    "jacobite-steam-train": 1794856125,
    "bernina-express": 1794912999,
    "orient-express": 1794913000,
    "flam-railway": 1794918431,
    "tren-a-las-nubes": 1794918432,
    "kandy-ella": 1794918433,
    "sunrise-izumo": 1794918434,
    "rovos-rail": 1794918435,
    "rocky-mountaineer": 1794918436,
    "centovalli-express": 1795094421,
    "california-zephyr-1795090986": 1795097820,
}

def read_json_file(file_path, default_val=None):
    if not file_path.exists():
        return default_val if default_val is not None else {}
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default_val if default_val is not None else {}

def write_json_file(file_path, data):
    file_path.parent.mkdir(parents=True, exist_ok=True)
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def parse_frontmatter(content):
    meta = {}
    body = content
    match = re.match(r"^---\r?\n([\s\S]*?)\r?\n---\r?\n([\s\S]*)$", content)
    if match:
        raw_meta = match.group(1)
        body = match.group(2)
        for line in raw_meta.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" in line:
                k, v = line.split(":", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                # Handle simple list format: ["a", "b"]
                if v.startswith("[") and v.endswith("]"):
                    items = [x.strip().strip('"').strip("'") for x in v[1:-1].split(",") if x.strip()]
                    meta[k] = items
                else:
                    meta[k] = v
    return meta, body


def extract_clean_excerpt(body, max_len=190):
    text = re.sub(r"<table[\s\S]*?</table>", " ", body, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"^#{1,6}\s+.*$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*---+\s*$", " ", text, flags=re.MULTILINE)
    text = re.sub(r"^\s*>\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"[*_`\"]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        cut = text[:max_len]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        text = cut.rstrip(".,;:- ") + "..."
    return text


def extract_markdown_images(route_id, body, valid_images_set):
    found = []
    for match in re.finditer(r"!\[[^\]]*\]\(([^)]+)\)", body):
        raw_src = match.group(1).strip()
        fname = raw_src.split("/")[-1].split("?")[0]
        if fname in valid_images_set:
            rel_path = f"content/routes/{route_id}/images/{fname}"
            if rel_path not in found:
                found.append(rel_path)
    return found


def split_distance_duration(raw_duration, raw_distance=""):
    raw_duration = (raw_duration or "").strip()
    raw_distance = (raw_distance or "").strip()
    if "•" in raw_duration:
        left, right = raw_duration.split("•", 1)
        return (left.strip() or raw_distance or "Demiryolu Hattı", right.strip() or "Özel Rota")
    return (raw_distance or "Demiryolu Hattı", raw_duration or "Özel Rota")


def extract_passport_distance_duration(body, meta):
    distance, duration = split_distance_duration(meta.get("duration", ""), meta.get("distance", ""))
    need_dist = not distance or distance == "Demiryolu Hattı"
    need_dur = not duration or duration == "Özel Rota"
    if not need_dist and not need_dur:
        return distance, duration

    table_rows = []
    for tr_match in re.finditer(r"<tr[^>]*>([\s\S]*?)</tr>", body, flags=re.IGNORECASE):
        cells = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr_match.group(1), flags=re.IGNORECASE)
        if len(cells) >= 2:
            k = re.sub(r"<[^>]+>", "", cells[0]).strip().lower()
            v = re.sub(r"<[^>]+>", "", cells[1]).strip()
            table_rows.append((k, v))

    if not table_rows:
        for line in body.splitlines():
            s = line.strip()
            if s.startswith("|") and s.endswith("|"):
                parts = [re.sub(r"[*_`]+", "", p).strip() for p in s.strip("|").split("|")]
                if len(parts) >= 2 and not set(parts[0]).issubset({"-", ":"}):
                    table_rows.append((parts[0].lower(), parts[1]))

    for k, v in table_rows:
        if need_dist and "mesafe" in k:
            m_km = re.search(r"(\d[\d.,]*\s*km)\b", v, flags=re.IGNORECASE)
            if m_km:
                distance = re.sub(r"\s+", " ", m_km.group(1)).strip()
                need_dist = False
            else:
                m_mil = re.search(r"(\d[\d.,]*\s*mil)\b", v, flags=re.IGNORECASE)
                if m_mil:
                    distance = re.sub(r"\s+", " ", m_mil.group(1)).strip()
                    need_dist = False
        if need_dur and "süre" in k:
            clean_dur = re.sub(r"\s*\([^)]*\)", "", v).strip()
            if clean_dur:
                duration = clean_dur
                need_dur = False

    return distance, duration


def build_routes_catalog(include_markdown=False):
    existing_manifest = read_json_file(ROUTES_MANIFEST_FILE, {})
    existing_created = {
        r.get("id"): r.get("createdAt")
        for r in existing_manifest.get("routes", [])
        if isinstance(r, dict) and r.get("id") and r.get("createdAt") is not None
    }

    routes = []
    if not ROUTES_DIR.exists():
        return routes

    for entry in sorted(ROUTES_DIR.iterdir()):
        if not entry.is_dir():
            continue
        index_file = entry / "index.md"
        if not index_file.exists():
            continue

        images_dir = entry / "images"
        images = []
        if images_dir.exists():
            images = sorted([
                img.name for img in images_dir.iterdir()
                if img.is_file() and not img.name.startswith(".") and img.stat().st_size > 500
            ])

        content = index_file.read_text(encoding="utf-8")
        meta, body = parse_frontmatter(content)
        markdown_images = extract_markdown_images(entry.name, body, set(images))
        hero_image = markdown_images[0] if markdown_images else (
            f"content/routes/{entry.name}/images/{images[0]}" if images else ""
        )

        updated_at = int(index_file.stat().st_mtime)
        if entry.name in INITIAL_ROUTE_CREATED_AT:
            created_at = int(INITIAL_ROUTE_CREATED_AT[entry.name])
        elif entry.name in existing_created:
            created_at = int(existing_created[entry.name])
        else:
            created_at = updated_at

        raw_tags = meta.get("tags", [])
        if isinstance(raw_tags, str):
            tags = [raw_tags] if raw_tags else ["Demiryolu Rotası"]
        elif isinstance(raw_tags, list):
            tags = [str(t) for t in raw_tags if str(t).strip()] or ["Demiryolu Rotası"]
        else:
            tags = ["Demiryolu Rotası"]

        category = tags[0]
        distance, duration = extract_passport_distance_duration(body, meta)

        route_data = {
            "id": entry.name,
            "title": meta.get("title") or entry.name,
            "routeName": meta.get("route_name") or meta.get("title") or entry.name,
            "country": meta.get("country") or "Demiryolu Rotası",
            "category": category,
            "tags": tags,
            "distance": distance,
            "duration": duration,
            "locomotive": meta.get("locomotive") or "Lokomotif",
            "excerpt": extract_clean_excerpt(body),
            "images": images,
            "markdownImages": markdown_images,
            "heroImage": hero_image,
            "markdownPath": f"content/routes/{entry.name}/index.md",
            "has_content": True,
            "metadata": meta,
            "createdAt": created_at,
            "updatedAt": updated_at,
        }
        if include_markdown:
            route_data["markdown"] = content
        routes.append(route_data)

    routes.sort(key=lambda r: (r.get("createdAt", 0), r.get("updatedAt", 0)), reverse=True)
    return routes


def sync_routes_manifest():
    catalog = build_routes_catalog(include_markdown=False)
    write_json_file(ROUTES_MANIFEST_FILE, {
        "generated_at": int(time.time()),
        "routes": catalog
    })
    return catalog

class LocoMotionHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_cors_headers()
        self.end_headers()

    def send_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def send_json(self, data, status=200):
        self.send_response(status)
        self.send_cors_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.end_headers()
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.wfile.write(payload)

    def read_json_body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length == 0:
                return {}
            raw = self.rfile.read(length).decode("utf-8")
            return json.loads(raw)
        except Exception as e:
            return None

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/api/routes":
            self.send_json({"routes": build_routes_catalog(include_markdown=True)})
            return

        elif path == "/api/shorts":
            self.send_json({"shorts": list_generated_shorts(), "shorts_dir": str(SHORTS_DIR)})
            return

        elif path.startswith("/api/shorts/file/"):
            encoded_name = path[len("/api/shorts/file/"):]
            filename = urllib.parse.unquote(encoded_name).strip("/")
            shorts_root = SHORTS_DIR.resolve()
            target_file = (shorts_root / filename).resolve()
            if not filename or target_file.parent != shorts_root or not target_file.is_file():
                self.send_json({"error": "Shorts videosu bulunamadı"}, 404)
                return

            file_size = target_file.stat().st_size
            range_header = self.headers.get("Range")
            start, end = 0, file_size - 1
            status = 200

            if range_header and range_header.startswith("bytes="):
                spec = range_header.replace("bytes=", "", 1).split(",")[0].strip()
                if "-" in spec:
                    s_part, e_part = spec.split("-", 1)
                    if s_part.strip():
                        start = max(0, int(s_part.strip()))
                    elif e_part.strip():
                        suffix_len = int(e_part.strip())
                        start = max(0, file_size - suffix_len)
                    if s_part.strip() and e_part.strip():
                        end = min(file_size - 1, int(e_part.strip()))
                    if start > end or start >= file_size:
                        self.send_response(416)
                        self.send_cors_headers()
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.end_headers()
                        return
                    status = 206

            chunk_len = (end - start) + 1
            self.send_response(status)
            self.send_cors_headers()
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(chunk_len))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("download"):
                self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(target_file.name)}")
            self.end_headers()

            try:
                with open(target_file, "rb") as f:
                    f.seek(start)
                    remaining = chunk_len
                    while remaining > 0:
                        buf = f.read(min(65536, remaining))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        remaining -= len(buf)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        elif path.startswith("/api/routes/") and path.endswith("/images"):
            route_id = path.split("/")[3]
            img_dir = ROUTES_DIR / route_id / "images"
            images = []
            if img_dir.exists():
                images = [f.name for f in img_dir.iterdir() if f.is_file() and not f.name.startswith(".")]
            self.send_json({"images": sorted(images)})
            return

        elif path.startswith("/api/routes/") and path.endswith("/shorts-preview"):
            route_id = path.split("/")[3]
            try:
                preview = get_route_shorts_preview(route_id)
                self.send_json(preview)
            except FileNotFoundError as e:
                self.send_json({"success": False, "error": str(e)}, 404)
            except Exception as e:
                self.send_json({"success": False, "error": str(e)}, 500)
            return

        elif path.startswith("/api/routes/"):
            parts = path.split("/")
            route_id = parts[3]
            index_file = ROUTES_DIR / route_id / "index.md"
            if not index_file.exists():
                self.send_json({"error": "Route not found"}, 404)
                return
            content = index_file.read_text(encoding="utf-8")
            meta, body = parse_frontmatter(content)
            images_dir = ROUTES_DIR / route_id / "images"
            images = [f.name for f in images_dir.iterdir() if f.is_file()] if images_dir.exists() else []
            self.send_json({
                "id": route_id,
                "metadata": meta,
                "markdown": content,
                "body": body,
                "images": sorted(images)
            })
            return

        elif path == "/api/suggestions":
            data = read_json_file(SUGGESTIONS_FILE, {"suggestions": []})
            self.send_json(data)
            return

        elif path == "/api/settings":
            cfg = read_json_file(CONFIG_FILE, {})
            self.send_json({
                "gemini_api_key": cfg.get("gemini_api_key", ""),
                "has_gemini_key": bool(cfg.get("gemini_api_key")),
                "unsplash_api_key": cfg.get("unsplash_api_key", ""),
                "has_unsplash_key": bool(cfg.get("unsplash_api_key")),
                "github_repo": cfg.get("github_repo", "rkiritoglu/LocoMotion"),
                "github_username": cfg.get("github_username", "rkiritoglu"),
                "github_token": cfg.get("github_token", ""),
                "has_github_token": bool(cfg.get("github_token"))
            })
            return

        elif path == "/api/git/status":
            try:
                # git status
                proc = subprocess.run(["git", "status", "--porcelain"], cwd=BASE_DIR, capture_output=True, text=True)
                proc_branch = subprocess.run(["git", "branch", "--show-current"], cwd=BASE_DIR, capture_output=True, text=True)
                proc_remote = subprocess.run(["git", "remote", "-v"], cwd=BASE_DIR, capture_output=True, text=True)
                proc_log = subprocess.run(["git", "log", "-1", "--oneline"], cwd=BASE_DIR, capture_output=True, text=True)

                self.send_json({
                    "branch": proc_branch.stdout.strip() or "main",
                    "changed_files": [line.strip() for line in proc.stdout.splitlines() if line.strip()],
                    "remotes": proc_remote.stdout.strip(),
                    "last_commit": proc_log.stdout.strip(),
                    "clean": len(proc.stdout.strip()) == 0
                })
            except Exception as e:
                self.send_json({"error": str(e)}, 500)
            return

        elif path == "/api/topics/generate":
            cfg = read_json_file(CONFIG_FILE, {})
            gemini_key = cfg.get("gemini_api_key", "").strip()
            new_topics = []
            if gemini_key:
                try:
                    gemini_url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={gemini_key}"
                    prompt_text = (
                        "Bana dunya capinda unlu, farkli cografyalardan 3 yeni ikonik demiryolu gezi rotasi oner. "
                        "Sadece su JSON formatinda bir liste dondur (baska metin yazma): "
                        '[{"id":"rota-id","title":"Baslik","region":"Ulke/Bolge","tag":"Kategori","desc":"Detayli seyahatname aciklamasi","distTime":"Mesafe ve sure","engine":"Lokomotif sinifi","notes":"One cikan duraklar ve viyadukler"}]'
                    )
                    payload = {"contents": [{"parts": [{"text": prompt_text}]}]}
                    g_req = urllib.request.Request(gemini_url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"})
                    with urllib.request.urlopen(g_req, timeout=12) as g_resp:
                        g_data = json.loads(g_resp.read().decode("utf-8"))
                        text_res = g_data["candidates"][0]["content"]["parts"][0]["text"].strip()
                        if text_res.startswith("```"):
                            text_res = re.sub(r'^```(?:json)?\n', '', text_res)
                            text_res = re.sub(r'\n```$', '', text_res)
                        parsed_topics = json.loads(text_res)
                        if isinstance(parsed_topics, list) and len(parsed_topics) > 0:
                            new_topics = parsed_topics
                except Exception as e:
                    print("Gemini topic generator note:", e)

            if not new_topics:
                pool = [
                    {
                        "id": f"glacier-express-{int(time.time())}",
                        "title": "Alplerin En Yavaş Hızlı Treni: Glacier Express (İsviçre)",
                        "region": "İsviçre Alpleri",
                        "tag": "Buzul & Viyadük",
                        "desc": "Zermatt'tan St. Moritz'e uzanan 8 saatlik panoramik masal; 291 köprü, 91 tünel ve 2033 metre rakımlı Oberalp Geçidi'ni aşan cam tavanlı İsviçre mühendislik zaferi.",
                        "distTime": "291 km • 8 Saat",
                        "engine": "Ge 4/4 III Panoramik Elektrikli Tren",
                        "notes": "Oberalp Geçidi zirve gölü, Rhine Kanyonu ve Landwasser Viyadüğü."
                    },
                    {
                        "id": f"hiram-bingham-{int(time.time())}",
                        "title": "İnka Gizemine Yolculuk: Belmond Hiram Bingham (Peru)",
                        "region": "Kutsal Vadi & And Dağları, Peru",
                        "tag": "Antik Medeniyet",
                        "desc": "Cusco'dan Urubamba Nehri vadisi boyunca kayıp İnka kenti Machu Picchu'ya uzanan, 1920'lerin Pullman zarafeti ve canlı Peru müziği eşliğinde baş döndürücü tren serüveni.",
                        "distTime": "92 km • 3.5 Saat",
                        "engine": "Özel Pullman Klasik And Lokomotifi",
                        "notes": "Urubamba Kanyonu, Aguas Calientes son durağı, sisli bulut ormanları ve teraslı İnka kalıntıları."
                    },
                    {
                        "id": f"darjeeling-himalayan-{int(time.time())}",
                        "title": "Himalayalar'ın Buharlı Oyuncağı: Darjeeling Himalayan Railway",
                        "region": "Batı Bengal & Himalayalar, Hindistan",
                        "tag": "UNESCO Buharlı Oyuncak",
                        "desc": "1881'den bu yana 2 fitlik dar hatta tüten D-Class buharlı lokomotifler; Kanchenjunga zirveleri ve sisli çay bahçeleri arasında spiral zikzaklarla 2200 metreye tırmanıyor.",
                        "distTime": "88 km • 7 Saat",
                        "engine": "Tarihi D-Class 0-4-0ST Buharlı Lokomotif",
                        "notes": "Batasia Loop 360 derece dönüş noktası, Ghum İstasyonu ve el yapımı çay plantasyonları."
                    },
                    {
                        "id": f"california-zephyr-{int(time.time())}",
                        "title": "Vahşi Amerika'nın Kalbine: California Zephyr (ABD)",
                        "region": "Kayalık Dağlar & Sierra Nevada, ABD",
                        "tag": "Kanyon & Vahşi Batı",
                        "desc": "Chicago'dan San Francisco Körfezi'ne uzanan kıtalararası demiryolu destanı; Colorado Nehri kanyonları, Moffat Tüneli ve karla kaplı Donner Geçidi manzaraları.",
                        "distTime": "3,924 km • 51 Saat",
                        "engine": "GE Genesis P42DC Çift Lokomotif & Superliner",
                        "notes": "Ruby Kanyonu kızıl kayalıkları, Sierra Nevada karlı zirveleri ve çift katlı Sightseer Lounge cam kubbeli vagon."
                    },
                    {
                        "id": f"transkantara-indian-pacific-{int(time.time())}",
                        "title": "Kızıl Çölün Sonsuzluğu: Indian Pacific (Avustralya)",
                        "region": "Nullarbor Ovası, Avustralya",
                        "tag": "Çöl & Dünyanın En Uzun Düz Rayı",
                        "desc": "Hint Okyanusu'ndan Büyük Okyanus'a tüm kıtayı boydan boya geçen; Nullarbor Çölü'nde 478 kilometre boyunca hiç viraj yapmayan dünyanın en uzun kesintisiz düz ray hattı.",
                        "distTime": "4,352 km • 4 Gün",
                        "engine": "NR Class Dizel-Elektrik Ağır Yük & Yolcu",
                        "notes": "Cook hayalet maden kasabası molası, Nullarbor yıldızlı çöl geceleri ve Mavi Dağlar geçidi."
                    }
                ]
                random.shuffle(pool)
                new_topics = pool[:3]

            self.send_json({"success": True, "topics": new_topics})
            return

        # Fallback to standard static file serving
        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        body = self.read_json_body()

        if body is None:
            self.send_json({"error": "Invalid JSON payload"}, 400)
            return

        if path.startswith("/api/routes/") and path.endswith("/upload-image"):
            route_id = path.split("/")[3]
            filename = body.get("filename")
            data_b64 = body.get("data")
            if not filename or not data_b64:
                self.send_json({"error": "filename and data are required"}, 400)
                return
            img_dir = ROUTES_DIR / route_id / "images"
            img_dir.mkdir(parents=True, exist_ok=True)
            if "," in data_b64:
                data_b64 = data_b64.split(",", 1)[1]
            try:
                img_bytes = base64.b64decode(data_b64)
                target_file = img_dir / filename
                target_file.write_bytes(img_bytes)
                sync_routes_manifest()
                self.send_json({"success": True, "filename": filename, "path": f"content/routes/{route_id}/images/{filename}"})
            except Exception as e:
                self.send_json({"error": f"Failed to save image: {e}"}, 500)
            return

        elif path.startswith("/api/routes/") and path.endswith("/generate-from-reference"):
            route_id = path.split("/")[3]
            prompt = body.get("prompt", "").strip()
            ref_b64 = body.get("reference_base64", "")
            user_notes = body.get("notes", "").strip()

            timestamp = int(time.time())
            filename = f"ai-ref-{timestamp}.jpg"
            img_dir = ROUTES_DIR / route_id / "images"
            img_dir.mkdir(parents=True, exist_ok=True)
            target_path = img_dir / filename

            saved = False

            # 1. Kullanıcı bir referans görsel sağladıysa (panodan yapıştırma, dosya veya URL):
            if ref_b64:
                try:
                    if ref_b64.startswith("data:image/"):
                        raw_data = ref_b64.split(";base64,", 1)[1] if ";base64," in ref_b64 else ref_b64
                        raw_data = raw_data.strip()
                        missing_padding = len(raw_data) % 4
                        if missing_padding:
                            raw_data += "=" * (4 - missing_padding)
                        decoded_bytes = base64.b64decode(raw_data)
                        if len(decoded_bytes) > 200:
                            target_path.write_bytes(decoded_bytes)
                            saved = True
                    elif ref_b64.startswith("http://") or ref_b64.startswith("https://"):
                        req_ref = urllib.request.Request(ref_b64, headers={"User-Agent": "Mozilla/5.0"})
                        with urllib.request.urlopen(req_ref, timeout=6) as ref_res:
                            ref_bytes = ref_res.read()
                            if len(ref_bytes) > 200:
                                target_path.write_bytes(ref_bytes)
                                saved = True
                    else:
                        # Yerel dosya yolu olabilir mi?
                        local_path = (BASE_DIR / ref_b64).resolve()
                        if local_path.is_file() and str(local_path).startswith(str(BASE_DIR)):
                            target_path.write_bytes(local_path.read_bytes())
                            saved = True
                        else:
                            # Ham base64 denemesi
                            raw_data = ref_b64.strip()
                            missing_padding = len(raw_data) % 4
                            if missing_padding:
                                raw_data += "=" * (4 - missing_padding)
                            decoded_bytes = base64.b64decode(raw_data)
                            if len(decoded_bytes) > 200:
                                target_path.write_bytes(decoded_bytes)
                                saved = True
                except Exception as e_save:
                    print("Ref direct save note:", e_save)

            # 2. Eğer referans yoksa veya sadece metin istemi girildiyse (kısa zaman aşımlı deneme):
            if not saved:
                clean_prompt = prompt or f"{route_id} scenic railway travel train landscape 35mm photography"
                clean_prompt = re.sub(r'[^a-zA-Z0-9\s,]', ' ', clean_prompt)
                clean_prompt = ' '.join(clean_prompt.split()[:30])
                try:
                    encoded = urllib.parse.quote(clean_prompt)
                    seed = random.randint(1000, 999999)
                    gen_url = f"https://image.pollinations.ai/prompt/{encoded}?width=1280&height=720&nologo=true&seed={seed}"
                    req = urllib.request.Request(gen_url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        img_data = resp.read()
                        if len(img_data) > 1000:
                            target_path.write_bytes(img_data)
                            saved = True
                except Exception as e_gen:
                    print("External generation note:", e_gen)

            # 3. Son çare: Rota klasöründeki mevcut görsellerden bir kopya oluştur
            if not saved:
                existing_imgs = [f for f in img_dir.iterdir() if f.is_file() and not f.name.startswith(".")]
                if existing_imgs:
                    target_path.write_bytes(existing_imgs[0].read_bytes())
                    saved = True

            if saved:
                sync_routes_manifest()
                self.send_json({
                    "success": True,
                    "filename": filename,
                    "path": f"content/routes/{route_id}/images/{filename}",
                    "prompt_used": prompt,
                    "message": "Referans görsel başarıyla işlendi ve kaydedildi."
                })
            else:
                self.send_json({"error": "Görsel kaydedilemedi. Lütfen geçerli bir resim yapıştırın veya yükleyin."}, 400)
            return

        elif path == "/api/shorts/voice-preview":
            voice_preset = body.get("voice_preset", "zephyr_cheerful")
            pronunciation_mode = body.get("pronunciation_mode", "phonetic_tr")
            try:
                mp3_bytes, engine_used, note = synthesize_voice_preview_mp3(
                    voice_preset=voice_preset,
                    pronunciation_mode=pronunciation_mode,
                )
                if not mp3_bytes:
                    self.send_json({"success": False, "error": note or "Ses önizlemesi üretilemedi."}, 500)
                    return
                data_url = "data:audio/mpeg;base64," + base64.b64encode(mp3_bytes).decode("ascii")
                self.send_json({
                    "success": True,
                    "audio_data_url": data_url,
                    "voice_preset": voice_preset,
                    "voice_engine_used": engine_used,
                    "note": note,
                })
            except Exception as e:
                self.send_json({"success": False, "error": f"Ses önizleme hatası: {e}"}, 500)
            return

        elif path.startswith("/api/routes/") and path.endswith("/generate-short"):
            route_id = path.split("/")[3]
            audio_mode = body.get("audio_mode", "voice_only")
            custom_filename = body.get("custom_filename")
            max_duration = body.get("max_duration", 58.0)
            pronunciation_mode = body.get("pronunciation_mode", "phonetic_tr")
            voice_preset = body.get("voice_preset", "zephyr_cheerful")
            try:
                res = generate_route_short(
                    route_id,
                    audio_mode=audio_mode,
                    custom_filename=custom_filename,
                    max_duration=max_duration,
                    pronunciation_mode=pronunciation_mode,
                    voice_preset=voice_preset,
                )
                print(
                    f"[Shorts] route={route_id} audio={audio_mode} voice={voice_preset} "
                    f"pron={pronunciation_mode} -> engine={res.get('voice_engine_used')}",
                    flush=True,
                )
                self.send_json(res)
            except FileNotFoundError as e:
                self.send_json({"success": False, "error": str(e)}, 404)
            except Exception as e:
                self.send_json({"success": False, "error": f"Shorts videosu oluşturulamadı: {e}"}, 500)
            return

        elif path.startswith("/api/routes/"):
            parts = path.split("/")
            route_id = parts[3]
            markdown = body.get("markdown")
            if markdown is None:
                self.send_json({"error": "markdown content is required"}, 400)
                return
            route_dir = ROUTES_DIR / route_id
            route_dir.mkdir(parents=True, exist_ok=True)
            index_file = route_dir / "index.md"
            index_file.write_text(markdown, encoding="utf-8")
            sync_routes_manifest()
            self.send_json({"success": True, "message": f"Route '{route_id}' updated successfully"})
            return

        elif path == "/api/suggestions":
            title = body.get("title", "").strip()
            if not title:
                self.send_json({"error": "Title is required"}, 400)
                return
            data = read_json_file(SUGGESTIONS_FILE, {"suggestions": []})
            new_item = {
                "id": f"sug-{int(time.time())}",
                "title": title,
                "region": body.get("region", "Belirtilmedi"),
                "notes": body.get("notes", ""),
                "status": "pending",  # pending, researching, completed
                "created_at": time.strftime("%Y-%m-%d %H:%M:%S")
            }
            data.setdefault("suggestions", []).insert(0, new_item)
            write_json_file(SUGGESTIONS_FILE, data)
            self.send_json({"success": True, "suggestion": new_item})
            return

        elif path == "/api/settings":
            cfg = read_json_file(CONFIG_FILE, {})
            # Only update keys that were passed non-masked
            if body.get("gemini_api_key") and not body.get("gemini_api_key").startswith("***"):
                cfg["gemini_api_key"] = body.get("gemini_api_key").strip()
            if body.get("unsplash_api_key") and not body.get("unsplash_api_key").startswith("***"):
                cfg["unsplash_api_key"] = body.get("unsplash_api_key").strip()
            if "github_repo" in body:
                cfg["github_repo"] = body.get("github_repo", "").strip()
            if "github_username" in body:
                cfg["github_username"] = body.get("github_username", "").strip()
            if body.get("github_token") and not body.get("github_token").startswith("***"):
                cfg["github_token"] = body.get("github_token").strip()

            write_json_file(CONFIG_FILE, cfg)
            self.send_json({"success": True, "message": "Settings updated"})
            return

        elif path == "/api/git/publish":
            commit_msg = body.get("commit_message", "docs: update content via LocoMotion panel").strip()
            remote_repo = body.get("github_repo", "").strip()
            token = body.get("github_token", "").strip()

            cfg = read_json_file(CONFIG_FILE, {})
            if not remote_repo:
                remote_repo = cfg.get("github_repo", "")
            if not token:
                token = cfg.get("github_token", "")

            logs = []
            try:
                # 0. Statik site (GitHub Pages) için content/routes.json manifestosunu güncelle
                sync_routes_manifest()

                # 1. git add .
                add_res = subprocess.run(["git", "add", "."], cwd=BASE_DIR, capture_output=True, text=True)
                logs.append(f"Git Add: {add_res.returncode}")

                # 2. git commit
                commit_res = subprocess.run(["git", "commit", "-m", commit_msg], cwd=BASE_DIR, capture_output=True, text=True)
                logs.append(f"Git Commit: {commit_res.stdout.strip() or commit_res.stderr.strip()}")

                # 3. Handle remote
                if remote_repo:
                    # Clean remote URL format: https://github.com/user/repo or user/repo
                    if "github.com" not in remote_repo:
                        clean_repo = remote_repo.strip("/")
                    else:
                        clean_repo = re.sub(r"^https?://github\.com/", "", remote_repo).rstrip("/")

                    if token:
                        remote_url = f"https://{token}@github.com/{clean_repo}.git"
                    else:
                        remote_url = f"https://github.com/{clean_repo}.git"

                    # Check if origin exists
                    remotes = subprocess.run(["git", "remote"], cwd=BASE_DIR, capture_output=True, text=True).stdout
                    if "origin" in remotes.split():
                        subprocess.run(["git", "remote", "set-url", "origin", remote_url], cwd=BASE_DIR)
                    else:
                        subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=BASE_DIR)

                    # Push
                    push_res = subprocess.run(["git", "push", "-u", "origin", "main"], cwd=BASE_DIR, capture_output=True, text=True)
                    logs.append(f"Git Push: {push_res.stdout.strip() or push_res.stderr.strip()}")
                    if push_res.returncode != 0:
                        self.send_json({"success": False, "logs": logs, "error": push_res.stderr.strip()}, 500)
                        return

                self.send_json({"success": True, "logs": logs, "message": "Changes committed & published successfully"})
            except Exception as e:
                self.send_json({"success": False, "error": str(e), "logs": logs}, 500)
            return

        elif path == "/api/reset":
            write_json_file(SUGGESTIONS_FILE, {"suggestions": []})
            self.send_json({"success": True, "message": "Sistem verileri ve öneri havuzu başarıyla sıfırlandı."})
            return

        self.send_json({"error": "Endpoint not found"}, 404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path.startswith("/api/routes/") and "/images/" in path:
            parts = path.split("/")
            route_id = parts[3]
            filename = parts[5]
            img_file = ROUTES_DIR / route_id / "images" / filename
            if img_file.exists():
                img_file.unlink()
                sync_routes_manifest()
                self.send_json({"success": True, "message": f"{filename} deleted"})
            else:
                self.send_json({"error": "Image not found"}, 404)
            return

        elif path.startswith("/api/routes/") and path.endswith("/images"):
            parts = path.split("/")
            route_id = parts[3]
            img_dir = ROUTES_DIR / route_id / "images"
            deleted_count = 0
            if img_dir.exists():
                for f in img_dir.iterdir():
                    if f.is_file():
                        f.unlink()
                        deleted_count += 1
            sync_routes_manifest()
            self.send_json({"success": True, "deleted_count": deleted_count, "message": f"{deleted_count} görsel silindi"})
            return

        elif path.startswith("/api/suggestions/"):
            sug_id = path.split("/")[3]
            data = read_json_file(SUGGESTIONS_FILE, {"suggestions": []})
            before_len = len(data.get("suggestions", []))
            data["suggestions"] = [s for s in data.get("suggestions", []) if s.get("id") != sug_id]
            write_json_file(SUGGESTIONS_FILE, data)
            self.send_json({"success": True, "deleted": before_len > len(data["suggestions"])})
            return

        elif path.startswith("/api/shorts/file/"):
            encoded_name = path[len("/api/shorts/file/"):]
            filename = urllib.parse.unquote(encoded_name).strip("/")
            shorts_root = SHORTS_DIR.resolve()
            target_file = (shorts_root / filename).resolve()
            if filename and target_file.parent == shorts_root and target_file.is_file():
                target_file.unlink()
                self.send_json({"success": True, "message": f"{filename} silindi"})
            else:
                self.send_json({"error": "Shorts videosu bulunamadı"}, 404)
            return

        self.send_json({"error": "Endpoint not found"}, 404)

class ThreadingHTTPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

def find_available_port(start_port=8080, max_attempts=30):
    for p in range(start_port, start_port + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("", p))
                return p
            except OSError:
                continue
    return start_port

def run():
    sync_routes_manifest()
    desired_port = int(os.environ.get("PORT", 8080))
    port = find_available_port(desired_port)
    
    try:
        (BASE_DIR / ".active_port").write_text(str(port), encoding="utf-8")
    except Exception:
        pass

    with ThreadingHTTPServer(("", port), LocoMotionHandler) as httpd:
        print("\n" + "=" * 60)
        print("🚂 LocoMotion Yerel Sunucusu Başarıyla Başlatıldı!")
        print(f"👉 Siteyi Açın:        http://localhost:{port}")
        print(f"👉 Yönetim Paneli:    http://localhost:{port}/admin.html")
        print("=" * 60 + "\n")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n🛑 Sunucu durduruldu.")

if __name__ == "__main__":
    run()
