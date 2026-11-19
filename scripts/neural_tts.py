#!/usr/bin/env python3
"""
Gemini Native Neural TTS Client for LocoMotion Shorts.
Uses Python standard library only + ffmpeg for PCM-to-MP3 vocal mastering.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE_DIR / "config.json"
TTS_CACHE_DIR = BASE_DIR / "exports" / "shorts" / ".tts_cache"

_DAILY_EXHAUSTED_UNTIL = {}
_LAST_GEMINI_STATUS = "idle"

GEMINI_TTS_MODELS = [
    "gemini-3.8-flash-tts",
    "gemini-3.8-flash-lite-tts",
    "gemini-3.1-flash-tts-preview",
    "gemini-2.5-flash-preview-tts",
]

LANG_NAME_MAP = {
    "en": "English",
    "it": "Italian",
    "fr": "French",
    "es": "Spanish",
    "no": "Norwegian",
    "de": "German",
    "ja": "Japanese",
    "af": "Afrikaans",
    "si": "Sinhala",
}

NEURAL_CLARITY_AF = (
    "highpass=f=110,"
    "equalizer=f=240:width_type=q:width=1.0:g=-3.5,"
    "equalizer=f=3300:width_type=q:width=0.9:g=4.5,"
    "treble=g=3.0:f=5500,"
    "acompressor=threshold=-20dB:ratio=2.8:attack=5:release=55:makeup=3.0,"
    "alimiter=limit=0.95"
)

VOICE_PRESETS = {
    "zephyr_cheerful": {
        "label": "Zephyr Neural (Canlı & Neşeli Kadın)",
        "fallback_label": "Zephyr — Canlı Kadın (Yedek Motor)",
        "gemini_voice": "Zephyr",
        "speech_style": "cheerful, bright, smiling, lively, upbeat Turkish travel host",
        "short_say_prefix": "Say cheerfully and lively in Turkish",
        "fallback_filter": (
            "aresample=48000,asetrate=48000*1.06,aresample=44100,atempo=1.08,"
            "highpass=f=120,equalizer=f=240:width_type=q:width=1.0:g=-4.5,"
            "equalizer=f=3400:width_type=q:width=0.9:g=6.0,treble=g=4.5:f=5500,"
            "acompressor=threshold=-20dB:ratio=3:attack=4:release=50:makeup=4.0,alimiter=limit=0.95"
        ),
    },
    "puck_energetic": {
        "label": "Puck Neural (Enerjik & Neşeli Erkek)",
        "fallback_label": "Puck — Enerjik Erkek (Yedek Motor)",
        "gemini_voice": "Puck",
        "speech_style": "upbeat, energetic, friendly, enthusiastic male travel host",
        "short_say_prefix": "Say energetically and cheerfully in Turkish",
        "fallback_filter": (
            "aresample=48000,asetrate=48000*0.74,aresample=44100,atempo=1.22,atempo=1.23,"
            "highpass=f=95,equalizer=f=220:width_type=q:width=1.0:g=-4.0,"
            "equalizer=f=3200:width_type=q:width=0.9:g=6.5,treble=g=5.0:f=5000,"
            "acompressor=threshold=-20dB:ratio=3:attack=4:release=50:makeup=4.0,alimiter=limit=0.95"
        ),
    },
    "aoede_warm": {
        "label": "Aoede Neural (Sıcak & Samimi Gezi)",
        "fallback_label": "Aoede — Sıcak Gezi (Yedek Motor)",
        "gemini_voice": "Aoede",
        "speech_style": "warm, breezy, inviting, joyful travel storyteller",
        "short_say_prefix": "Say warmly and joyfully in Turkish",
        "fallback_filter": (
            "aresample=48000,asetrate=48000*0.97,aresample=44100,atempo=1.10,"
            "highpass=f=110,equalizer=f=240:width_type=q:width=1.0:g=-3.5,"
            "equalizer=f=3200:width_type=q:width=0.9:g=5.5,treble=g=4.0:f=5500,"
            "acompressor=threshold=-20dB:ratio=2.8:attack=5:release=55:makeup=4.0,alimiter=limit=0.95"
        ),
    },
    "fenrir_adventure": {
        "label": "Fenrir Neural (Coşkulu Macera)",
        "fallback_label": "Fenrir — Derin Erkek (Yedek Motor)",
        "gemini_voice": "Fenrir",
        "speech_style": "excitable, passionate, adventurous, upbeat storyteller",
        "short_say_prefix": "Say excitedly and passionately in Turkish",
        "fallback_filter": (
            "aresample=48000,asetrate=48000*0.66,aresample=44100,atempo=1.28,atempo=1.28,"
            "highpass=f=85,equalizer=f=200:width_type=q:width=1.0:g=-4.0,"
            "equalizer=f=3000:width_type=q:width=0.9:g=7.0,treble=g=5.5:f=4800,"
            "acompressor=threshold=-20dB:ratio=3:attack=4:release=50:makeup=4.0,alimiter=limit=0.95"
        ),
    },
}


def get_last_gemini_status():
    """Return status code from the most recent Gemini TTS synthesis attempt."""
    return _LAST_GEMINI_STATUS

PRESET_ALIASES = {
    "emel_cheerful": "zephyr_cheerful",
    "ahmet_energetic": "puck_energetic",
    "emel_warm": "aoede_warm",
}


def resolve_voice_preset(preset):
    """Map legacy aliases or unknown preset IDs safely to a valid preset key."""
    if not preset:
        return "zephyr_cheerful"
    mapped = PRESET_ALIASES.get(preset, preset)
    if mapped in VOICE_PRESETS:
        return mapped
    return "zephyr_cheerful"


def _get_gemini_api_key():
    """Read Gemini API key from config.json with GEMINI_API_KEY env fallback."""
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            key = (data.get("gemini_api_key") or "").strip()
            if key:
                return key
        except Exception:
            pass
    return (os.environ.get("GEMINI_API_KEY") or "").strip()


def _normalize_spoken_text(text):
    """Ensure clean whitespace and terminal punctuation on the spoken script."""
    clean_text = (text or "").strip().rstrip(":;,-… ")
    if clean_text and clean_text[-1] not in ".!?":
        clean_text = f"{clean_text}."
    return clean_text


def _build_model_payload(model, clean_text, cfg, foreign_terms=None, pronunciation_mode="phonetic_tr"):
    """Build model-compatible Gemini TTS payload (speechMetadata for 3.8 vs short prefix for 3.1/2.5)."""
    hints = []
    seen = set()
    for item in (foreign_terms or []):
        if isinstance(item, dict):
            term = (item.get("term") or item.get("original") or item.get("word") or "").strip()
            lang_code = (item.get("lang") or "").strip().lower()
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            term = str(item[0]).strip()
            lang_code = str(item[1]).strip().lower()
        else:
            continue
        if not term or lang_code == "tr":
            continue
        dedup_key = term.lower()
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        lang_name = LANG_NAME_MAP.get(lang_code, lang_code or "native")
        hints.append(f"'{term}' ({lang_name})")
        if len(hints) >= 8:
            break

    if model.startswith("gemini-3.8-"):
        style_str = cfg["speech_style"]
        if hints:
            joined = ", ".join(hints)
            if pronunciation_mode == "multilingual_tts":
                style_str += f"; pronounce {joined} with a crisp native accent"
            else:
                style_str += f"; pronounce {joined} naturally in their native accent"
        return {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": clean_text,
                            "speechMetadata": {"style": style_str},
                        }
                    ],
                }
            ],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "languageCode": "tr-TR",
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": cfg["gemini_voice"]}
                    },
                },
            },
        }

    prompt = f"{cfg['short_say_prefix']}: {clean_text}"
    return {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {
                    "prebuiltVoiceConfig": {"voiceName": cfg["gemini_voice"]}
                }
            },
        },
    }


def _extract_inline_audio(response_json):
    """Extract (raw_bytes, mime_type) from first inlineData audio part."""
    for cand in response_json.get("candidates", []):
        content = cand.get("content", {})
        for part in content.get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if isinstance(inline, dict) and inline.get("data"):
                mime_type = inline.get("mimeType") or inline.get("mime_type") or "audio/L16;codec=pcm;rate=24000"
                return base64.b64decode(inline["data"]), mime_type
    return None, None


def synthesize_gemini_tts(
    text,
    out_mp3_path,
    preset="zephyr_cheerful",
    foreign_terms=None,
    pronunciation_mode="phonetic_tr",
    timeout=28,
):
    """
    Synthesize lively neural speech via Gemini Native TTS REST API and master to MP3.
    Uses local MP3 disk cache and daily quota cooldowns to avoid redundant 429 stalls.
    Returns (True, preset_label) on success or (False, None) on failure.
    """
    global _LAST_GEMINI_STATUS

    clean_text = _normalize_spoken_text(text)
    if not clean_text:
        _LAST_GEMINI_STATUS = "error"
        return False, None

    preset_key = resolve_voice_preset(preset)
    cfg = VOICE_PRESETS[preset_key]

    word_count = max(1, len(clean_text.split()))
    max_sane_dur = max(12.0, word_count * 1.15 + 5.0)

    out_path = Path(out_mp3_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Check disk cache first to preserve scarce daily neural quota
    cache_key = hashlib.sha256(f"v3|{preset_key}|{pronunciation_mode}|{clean_text}".encode("utf-8")).hexdigest()
    cache_file = TTS_CACHE_DIR / f"{cache_key}.mp3"
    if cache_file.exists() and cache_file.stat().st_size >= 1000:
        cached_dur = _probe_duration(cache_file)
        if 0.3 <= cached_dur <= max_sane_dur:
            try:
                shutil.copyfile(cache_file, out_path)
                _LAST_GEMINI_STATUS = "cache"
                return True, cfg["label"]
            except Exception:
                pass

    api_key = _get_gemini_api_key()
    if not api_key:
        _LAST_GEMINI_STATUS = "no_key"
        return False, None

    saw_quota = False
    now_ts = time.time()

    for model in GEMINI_TTS_MODELS:
        if _DAILY_EXHAUSTED_UNTIL.get(model, 0) > now_ts:
            saw_quota = True
            continue

        payload = _build_model_payload(
            model,
            clean_text,
            cfg,
            foreign_terms=foreign_terms,
            pronunciation_mode=pronunciation_mode,
        )
        body_bytes = json.dumps(payload).encode("utf-8")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        raw_path = out_path.parent / f".tmp_{out_path.stem}_{os.getpid()}.raw"
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
            raw_audio, mime_type = _extract_inline_audio(resp_data)
            if not raw_audio or len(raw_audio) < 400:
                print(f"Gemini TTS ({model}): empty audio payload", file=sys.stderr)
                continue

            raw_path.write_bytes(raw_audio)
            mime_lower = (mime_type or "").lower()
            is_pcm = ("pcm" in mime_lower) or ("audio/l16" in mime_lower)

            cmd = ["ffmpeg", "-y", "-loglevel", "error"]
            if is_pcm:
                m_rate = re.search(r"rate=(\d+)", mime_lower)
                sample_rate = m_rate.group(1) if m_rate else "24000"
                cmd.extend(["-f", "s16le", "-ar", sample_rate, "-ac", "1"])
            cmd.extend([
                "-i", str(raw_path),
                "-af", NEURAL_CLARITY_AF,
                "-c:a", "libmp3lame", "-b:a", "128k",
                str(out_path),
            ])
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and out_path.exists() and out_path.stat().st_size >= 1000:
                dur = _probe_duration(out_path)
                if 0.3 <= dur <= max_sane_dur:
                    try:
                        TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(out_path, cache_file)
                    except Exception:
                        pass
                    _LAST_GEMINI_STATUS = "ok"
                    return True, cfg["label"]
                print(
                    f"Gemini TTS ({model}): anomalous duration {dur:.2f}s for {word_count} words (max {max_sane_dur:.1f}s)",
                    file=sys.stderr,
                )
                try:
                    out_path.unlink()
                except Exception:
                    pass
                continue
            print(f"Gemini TTS ({model}): ffmpeg conversion failed ({res.returncode})", file=sys.stderr)
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", "ignore")
            except Exception:
                pass
            print(f"Gemini TTS ({model}): HTTP {exc.code}", file=sys.stderr)
            if exc.code == 429:
                saw_quota = True
                m_delay = re.search(r'"retryDelay":\s*"(\d+)s"', err_body)
                retry_sec = int(m_delay.group(1)) if m_delay else 0
                is_daily = ("PerDay" in err_body) or ("limit: 0" in err_body) or (retry_sec > 60)
                if is_daily:
                    _DAILY_EXHAUSTED_UNTIL[model] = time.time() + 1800
                else:
                    time.sleep(1.5)
        except Exception as exc:
            print(f"Gemini TTS ({model}): {type(exc).__name__}", file=sys.stderr)
        finally:
            try:
                if raw_path.exists():
                    raw_path.unlink()
            except Exception:
                pass

    _LAST_GEMINI_STATUS = "quota_exceeded" if saw_quota else "error"
    return False, None


def _probe_duration(file_path):
    """Return duration in seconds using ffprobe for CLI diagnostics."""
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(file_path)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        return 0.0
    try:
        return float(json.loads(res.stdout).get("format", {}).get("duration", 0.0))
    except Exception:
        return 0.0


if __name__ == "__main__":
    sample = "Hazır mısınız? Jacobite Buharlı Treni ile İskoç dağlarında nefes kesen bir yolculuğa çıkıyoruz!"
    terms = [{"term": "Jacobite", "lang": "en"}]
    with tempfile.TemporaryDirectory(prefix="gemini_tts_test_") as tmp_dir:
        for preset_name in ("zephyr_cheerful", "puck_energetic"):
            mp3_file = Path(tmp_dir) / f"{preset_name}.mp3"
            ok, label = synthesize_gemini_tts(
                sample,
                mp3_file,
                preset=preset_name,
                foreign_terms=terms,
                pronunciation_mode="phonetic_tr",
            )
            size = mp3_file.stat().st_size if mp3_file.exists() else 0
            dur = _probe_duration(mp3_file) if mp3_file.exists() else 0.0
            print(f"{preset_name}: {'OK' if ok else 'FAILED'} | label={label} | bytes={size} | duration={dur:.2f}s")
