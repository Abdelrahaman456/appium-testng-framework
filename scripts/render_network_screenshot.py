#!/usr/bin/env python3
"""
Renders a crisp, Chrome-DevTools-style Backend (BE) Network Error Screenshot (.png)
for attaching directly to Jira UITEST tickets when a test fails due to 4xx/5xx API errors.

Uses Pillow (PIL) with monospace fonts when available, and falls back to a tiny
zero-dependency stdlib PNG encoder so it never fails on minimal CI VMs.
"""

from __future__ import annotations

import json
import struct
import textwrap
import zlib
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _try_format_json(snippet: str) -> str:
    text = (snippet or "").strip()
    if not text:
        return "(empty response body)"
    if text.startswith("{") or text.startswith("["):
        try:
            return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
        except Exception:
            pass
    return text


def _load_pil_fonts(pil_font_mod: Any) -> Tuple[Any, Any, Any]:
    candidates = [
        "DejaVuSansMono-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
        "C:/Windows/Fonts/consolab.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    mono_candidates = [
        "DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]

    def _pick(paths: List[str], size: int) -> Any:
        for p in paths:
            try:
                return pil_font_mod.truetype(p, size)
            except Exception:
                continue
        return pil_font_mod.load_default()

    return (
        _pick(candidates, 22),   # header
        _pick(candidates, 16),   # subheader / badge
        _pick(mono_candidates, 14),  # body
    )


def _write_fallback_png(output_path: Path, width: int = 800, height: int = 160) -> Path:
    """Zero-dependency valid RGB PNG fallback (dark DevTools banner) if Pillow is unavailable."""
    bg = (24, 28, 36)
    bar = (217, 68, 82)
    rows = []
    for y in range(height):
        rgb = bar if y < 12 else bg
        rows.append(b"\x00" + bytes(rgb) * width)
    raw = b"".join(rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b"")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(png)
    return output_path


def render_be_error_screenshot(
    *,
    test_name: str,
    product: str,
    env_name: str,
    app_version: str,
    failed_api_calls: List[Dict[str, Any]],
    output_path: Path,
    max_calls: int = 3,
) -> Optional[Path]:
    """
    Renders a DevTools-style PNG card summarizing up to `max_calls` failing BE API requests.
    Returns `output_path` on success, or None if `failed_api_calls` is empty.
    """
    calls = [c for c in (failed_api_calls or []) if isinstance(c, dict)][:max_calls]
    if not calls:
        return None

    output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore
    except Exception:
        return _write_fallback_png(output_path)

    font_title, font_bold, font_mono = _load_pil_fonts(ImageFont)

    width = 1120
    pad = 24
    line_h = 20

    # Pre-layout cards so we know exact canvas height
    rendered_cards: List[Dict[str, Any]] = []
    total_height = 118  # header + metadata strip

    for call in calls:
        method = str(call.get("method") or "GET").upper()
        url = str(call.get("url") or "")
        status = call.get("status")
        status_str = f"HTTP {status}" if status is not None else "NET ERR"
        is_5xx = isinstance(status, int) and status >= 500
        dur = call.get("duration_ms")
        dur_str = f"{dur} ms" if dur is not None else "n/a"
        iso = str(call.get("iso_time") or "")
        req_id = str(call.get("request_id") or "").strip()
        req_snippet = str(call.get("request_snippet") or "").strip()
        req_lines: List[str] = []
        if req_snippet:
            for raw_line in _try_format_json(req_snippet).splitlines()[:6]:
                req_lines.extend(textwrap.wrap(raw_line, width=102) or [""])
            req_lines = req_lines[:6]

        snippet = _try_format_json(str(call.get("response_snippet") or ""))

        url_lines = textwrap.wrap(f"{method}  {url}", width=92) or [f"{method}  {url}"]
        resp_lines: List[str] = []
        for raw_line in snippet.splitlines()[:10]:
            resp_lines.extend(textwrap.wrap(raw_line, width=102) or [""])
        resp_lines = resp_lines[:10]

        req_block_h = (28 + len(req_lines) * line_h + 14) if req_lines else 0
        card_h = 54 + len(url_lines) * line_h + req_block_h + 26 + len(resp_lines) * line_h + 20
        rendered_cards.append({
            "status_str": status_str,
            "is_5xx": is_5xx,
            "dur_str": dur_str,
            "iso": iso,
            "req_id": req_id,
            "url_lines": url_lines,
            "req_lines": req_lines,
            "resp_lines": resp_lines,
            "height": card_h,
        })
        total_height += card_h + 16

    total_height += 24
    img = Image.new("RGB", (width, total_height), (15, 23, 42))
    draw = ImageDraw.Draw(img)

    # Top accent + header banner
    draw.rectangle([(0, 0), (width, 6)], fill=(239, 68, 68))
    draw.rectangle([(0, 6), (width, 102)], fill=(30, 41, 59))
    draw.text(
        (pad, 20),
        f"BACKEND API ERROR (BE)  |  {env_name}  |  {app_version}",
        fill=(248, 250, 252),
        font=font_title,
    )
    draw.text(
        (pad, 58),
        f"Product: {product}    •    Scenario: {test_name}    •    Failed Calls: {len(failed_api_calls)}",
        fill=(148, 163, 184),
        font=font_mono,
    )

    y = 118
    for card in rendered_cards:
        ch = card["height"]
        draw.rounded_rectangle(
            [(pad, y), (width - pad, y + ch)],
            radius=10,
            fill=(22, 31, 48),
            outline=(51, 65, 85),
            width=1,
        )

        # Status badge + timing + x-request-id
        badge_color = (220, 38, 38) if card["is_5xx"] else (217, 119, 6)
        draw.rounded_rectangle(
            [(pad + 16, y + 14), (pad + 124, y + 40)],
            radius=6,
            fill=badge_color,
        )
        draw.text((pad + 26, y + 18), card["status_str"], fill=(255, 255, 255), font=font_bold)
        meta_line = f"Duration: {card['dur_str']}    {card['iso']}"
        if card["req_id"]:
            meta_line += f"    •    Request-ID: {card['req_id']}"
        draw.text(
            (pad + 140, y + 19),
            meta_line,
            fill=(148, 163, 184),
            font=font_mono,
        )

        cy = y + 50
        for uline in card["url_lines"]:
            draw.text((pad + 16, cy), uline, fill=(96, 165, 250), font=font_bold)
            cy += line_h

        if card["req_lines"]:
            cy += 8
            draw.text((pad + 16, cy), "Request Payload (redacted):", fill=(148, 163, 184), font=font_mono)
            cy += 20
            req_bottom = cy + len(card["req_lines"]) * line_h + 10
            draw.rounded_rectangle(
                [(pad + 16, cy - 4), (width - pad - 16, req_bottom)],
                radius=6,
                fill=(15, 23, 42),
                outline=(39, 51, 70),
                width=1,
            )
            for qline in card["req_lines"]:
                draw.text((pad + 26, cy + 2), qline, fill=(203, 213, 225), font=font_mono)
                cy += line_h
            cy += 6

        cy += 8
        draw.text((pad + 16, cy), "Backend Response:", fill=(148, 163, 184), font=font_mono)
        cy += 22

        box_bottom = cy + len(card["resp_lines"]) * line_h + 10
        draw.rounded_rectangle(
            [(pad + 16, cy - 4), (width - pad - 16, box_bottom)],
            radius=6,
            fill=(11, 17, 30),
            outline=(39, 51, 70),
            width=1,
        )
        for rline in card["resp_lines"]:
            draw.text((pad + 26, cy + 2), rline, fill=(252, 165, 165) if card["is_5xx"] else (253, 224, 71), font=font_mono)
            cy += line_h

        y += ch + 16

    img.save(str(output_path), format="PNG")
    return output_path
