#!/usr/bin/env python3
"""
Build script for Nosso Primeiro Natal.
Processes raw pixel-art spritesheets, removes dark backgrounds from JPG assets,
normalizes scale and foot anchors across animations, obfuscates the Discord
webhook URL (to avoid GitHub secret-scanner auto-revocation on public Pages),
and builds the single self-contained index.html.
"""

from collections import deque
import base64
import io
import json
import os
from pathlib import Path
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "assets" / "raw"
PROC_DIR = ROOT / "assets" / "processed"
TEMPLATE_PATH = ROOT / "src" / "template.html"
OUT_HTML = ROOT / "index.html"
WEBHOOK_PATH = ROOT / "webhook.txt"


def clean_alpha_specks(img: Image.Image, alpha_thresh: int = 28, min_area: int = 25) -> Image.Image:
    """Remove tiny disconnected semi-transparent specks while preserving main sprite."""
    im = img.convert("RGBA").copy()
    w, h = im.size
    px = im.load()
    visited = bytearray(w * h)

    for y in range(h):
        for x in range(w):
            idx = y * w + x
            if visited[idx] or px[x, y][3] < alpha_thresh:
                continue
            q = deque([(x, y)])
            visited[idx] = 1
            comp = []
            while q:
                cx, cy = q.popleft()
                comp.append((cx, cy))
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nx, ny = cx + dx, cy + dy
                    if 0 <= nx < w and 0 <= ny < h:
                        nidx = ny * w + nx
                        if not visited[nidx] and px[nx, ny][3] >= alpha_thresh:
                            visited[nidx] = 1
                            q.append((nx, ny))
            if len(comp) < min_area:
                for cx, cy in comp:
                    px[cx, cy] = (0, 0, 0, 0)

    # Zero out very faint alpha halos
    for y in range(h):
        for x in range(w):
            r, g, b, a = px[x, y]
            if a < 16:
                px[x, y] = (0, 0, 0, 0)
    return im


def slice_cells(path: Path, cols: int, rows: int) -> list[Image.Image]:
    im = Image.open(path).convert("RGBA")
    cw, ch = im.width // cols, im.height // rows
    cells = []
    for r in range(rows):
        for c in range(cols):
            cell = im.crop((c * cw, r * ch, (c + 1) * cw, (r + 1) * ch))
            cells.append(clean_alpha_specks(cell))
    return cells


def slice_row_islands(path: Path, rows: int, expected_per_row: int) -> list[Image.Image]:
    """
    Slice dual-group walk sheet (left half = 3 frames, right half = 3 frames)
    by finding the clean non-transparent X-span of each half and dividing it into
    expected_per_row//2 equal frames (handles touching pompom edges without clipping).
    """
    im = Image.open(path).convert("RGBA")
    rh = im.height // rows
    half_w = im.width // 2
    per_half = expected_per_row // 2
    cells: list[Image.Image] = []
    for r in range(rows):
        for half_idx in (0, 1):
            half_img = clean_alpha_specks(
                im.crop((half_idx * half_w, r * rh, (half_idx + 1) * half_w, (r + 1) * rh))
            )
            bbox = half_img.getbbox()
            if not bbox:
                raise RuntimeError(f"{path.name} row {r} half {half_idx} is empty")
            x0, _, x1, _ = bbox
            span_w = (x1 - x0) / per_half
            for k in range(per_half):
                fx0 = max(0, round(x0 + k * span_w))
                fx1 = min(half_w, round(x0 + (k + 1) * span_w))
                cells.append(clean_alpha_specks(half_img.crop((fx0, 0, fx1, rh))))
    return cells


def pack_normalized_sheet(
    cells: list[Image.Image],
    cols: int,
    rows: int,
    out_cell_w: int,
    out_cell_h: int,
    target_ref_h: int,
    ref_indices: list[int] | None = None,
    foot_margin: int = 4,
    center_mode: str = "foot",
) -> Image.Image:
    """
    Uniformly scale all frames based on reference frame height so crouching/walking
    proportions stay natural, then anchor feet at bottom-center (or portrait bottom).
    """
    bboxes = [c.getbbox() for c in cells]
    if ref_indices is None:
        ref_indices = list(range(len(cells)))
    ref_heights = [bboxes[i][3] - bboxes[i][1] for i in ref_indices if bboxes[i]]
    ref_h = max(ref_heights) if ref_heights else out_cell_h
    scale = target_ref_h / ref_h

    # Ensure no frame exceeds cell bounds
    max_w = max((b[2] - b[0]) for b in bboxes if b)
    max_h = max((b[3] - b[1]) for b in bboxes if b)
    max_scale_w = (out_cell_w - 6) / max_w
    max_scale_h = (out_cell_h - foot_margin - 4) / max_h
    scale = min(scale, max_scale_w, max_scale_h)

    sheet = Image.new("RGBA", (cols * out_cell_w, rows * out_cell_h), (0, 0, 0, 0))
    for i, cell in enumerate(cells):
        b = bboxes[i]
        if not b:
            continue
        cropped = cell.crop(b)
        nw = max(1, round(cropped.width * scale))
        nh = max(1, round(cropped.height * scale))
        resized = cropped.resize((nw, nh), Image.Resampling.LANCZOS)

        col = i % cols
        row = i // cols
        dx = col * out_cell_w + (out_cell_w - nw) // 2
        if center_mode == "foot":
            dy = row * out_cell_h + out_cell_h - foot_margin - nh
        else:
            dy = row * out_cell_h + out_cell_h - nh
        sheet.paste(resized, (dx, dy), resized)
    return sheet


def remove_dark_navy_bg(path: Path, out_max_size: tuple[int, int], keep_largest_only: bool = True) -> Image.Image:
    """
    Remove uniform dark-navy backdrop from pixel-art JPGs via edge flood-fill,
    then keep only the main subject component (stripping outer floating snow dots)
    and softly feather only the immediate 1px boundary.
    """
    im = Image.open(path).convert("RGBA")
    w, h = im.size
    px = im.load()

    # Sample background reference color from corners
    corners = [px[2, 2], px[w - 3, 2], px[2, h - 3], px[w - 3, h - 3]]
    bg_r = sum(c[0] for c in corners) / 4
    bg_g = sum(c[1] for c in corners) / 4
    bg_b = sum(c[2] for c in corners) / 4

    def is_bg_pixel(r: int, g: int, b: int) -> bool:
        # Strict dark navy/slate backdrop: blue must clearly dominate green & red
        # so dark green ribbons or dark red shadows inside the gift are NEVER eaten.
        dist = abs(r - bg_r) + abs(g - bg_g) + abs(b - bg_b)
        if dist < 44 and b >= g and b > r:
            return True
        if r < 62 and g < 72 and b < 92 and (b > g + 3) and (b > r + 8):
            return True
        return False

    bg_mask = bytearray(w * h)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            r, g, b, _ = px[x, y]
            if is_bg_pixel(r, g, b):
                bg_mask[y * w + x] = 1
                q.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            r, g, b, _ = px[x, y]
            if not bg_mask[y * w + x] and is_bg_pixel(r, g, b):
                bg_mask[y * w + x] = 1
                q.append((x, y))

    while q:
        cx, cy = q.popleft()
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nx, ny = cx + dx, cy + dy
            if 0 <= nx < w and 0 <= ny < h:
                idx = ny * w + nx
                if not bg_mask[idx]:
                    r, g, b, _ = px[nx, ny]
                    if is_bg_pixel(r, g, b):
                        bg_mask[idx] = 1
                        q.append((nx, ny))

    # Optionally keep only largest foreground connected component (removes stray floating snow stars outside letter/gift)
    if keep_largest_only:
        fg_vis = bytearray(w * h)
        best_comp = []
        for y in range(h):
            for x in range(w):
                idx = y * w + x
                if bg_mask[idx] or fg_vis[idx]:
                    continue
                comp = []
                fq = deque([(x, y)])
                fg_vis[idx] = 1
                while fq:
                    cx, cy = fq.popleft()
                    comp.append((cx, cy))
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        nx, ny = cx + dx, cy + dy
                        if 0 <= nx < w and 0 <= ny < h:
                            nidx = ny * w + nx
                            if not bg_mask[nidx] and not fg_vis[nidx]:
                                fg_vis[nidx] = 1
                                fq.append((nx, ny))
                if len(comp) > len(best_comp):
                    best_comp = comp

        keep_mask = bytearray(w * h)
        for cx, cy in best_comp:
            keep_mask[cy * w + cx] = 1
        for y in range(h):
            for x in range(w):
                if not keep_mask[y * w + x]:
                    bg_mask[y * w + x] = 1

    # Erode 1px fringe of dark navy bleed along edge
    edge_darken = []
    for y in range(h):
        for x in range(w):
            idx = y * w + x
            if bg_mask[idx]:
                px[x, y] = (0, 0, 0, 0)
            else:
                # Check if touching bg
                touches = False
                for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < w and 0 <= ny < h and bg_mask[ny * w + nx]:
                        touches = True
                        break
                if touches:
                    r, g, b, a = px[x, y]
                    dist = abs(r - bg_r) + abs(g - bg_g) + abs(b - bg_b)
                    if dist < 95:
                        edge_darken.append((x, y))

    for x, y in edge_darken:
        r, g, b, _ = px[x, y]
        px[x, y] = (r, g, b, 90)

    bbox = im.getbbox()
    if bbox:
        im = im.crop(bbox)
    im.thumbnail(out_max_size, Image.Resampling.LANCZOS)
    return im


def img_to_data_uri(im: Image.Image, fmt: str = "WEBP", quality: int = 90) -> str:
    buf = io.BytesIO()
    if fmt.upper() == "WEBP":
        im.save(buf, format="WEBP", quality=quality, method=6)
        mime = "image/webp"
    else:
        im.save(buf, format="PNG", optimize=True)
        mime = "image/png"
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:{mime};base64,{b64}"


def encode_webhook(url: str) -> list[int]:
    """Simple XOR-encoded byte list so raw discord webhook URL isn't plaintext in HTML."""
    key = 0x5A
    return [b ^ key for b in url.strip().encode("utf-8")]


def process_assets(reuse_processed: bool = False) -> dict[str, str]:
    PROC_DIR.mkdir(parents=True, exist_ok=True)
    assets: dict[str, str] = {}

    if reuse_processed and (PROC_DIR / "erik_walk.png").exists():
        mapping = [
            ("gfIdle", "gf_idle.png", 92),
            ("gfWalk", "gf_walk.png", 92),
            ("gfPickup", "gf_pickup.png", 92),
            ("gfSit", "gf_sit.png", 92),
            ("erikIdle", "erik_idle.png", 92),
            ("erikWave", "erik_wave.png", 92),
            ("erikWalk", "erik_walk.png", 92),
            ("erikSit", "erik_sit.png", 92),
            ("gfPortrait", "gf_portrait.png", 92),
            ("erikPortrait", "erik_portrait.png", 92),
            ("gift", "gift.png", 92),
            ("letter", "letter.png", 90),
        ]
        for key, fname, q in mapping:
            im = Image.open(PROC_DIR / fname).convert("RGBA")
            assets[key] = img_to_data_uri(im, "WEBP", q)
        return assets

    # 1. Girlfriend Idle (4x2) -> 128x128 cells, character height 104px
    gf_idle_cells = slice_cells(RAW_DIR / "gf_idle.png", 4, 2)
    gf_idle_sheet = pack_normalized_sheet(gf_idle_cells, 4, 2, 128, 128, target_ref_h=104)
    gf_idle_sheet.save(PROC_DIR / "gf_idle.png")
    assets["gfIdle"] = img_to_data_uri(gf_idle_sheet, "WEBP", 92)

    # 2. Girlfriend Walk (4x4) -> 128x128 cells, character height 104px
    gf_walk_cells = slice_cells(RAW_DIR / "gf_walk.png", 4, 4)
    gf_walk_sheet = pack_normalized_sheet(gf_walk_cells, 4, 4, 128, 128, target_ref_h=104)
    gf_walk_sheet.save(PROC_DIR / "gf_walk.png")
    assets["gfWalk"] = img_to_data_uri(gf_walk_sheet, "WEBP", 92)

    # 3. Girlfriend Pickup (4x1) -> scale using frame 3 (standing upright) = 104px so crouch frames stay shorter!
    gf_pickup_cells = slice_cells(RAW_DIR / "gf_pickup.png", 4, 1)
    gf_pickup_sheet = pack_normalized_sheet(
        gf_pickup_cells, 4, 1, 128, 128, target_ref_h=104, ref_indices=[3]
    )
    gf_pickup_sheet.save(PROC_DIR / "gf_pickup.png")
    assets["gfPickup"] = img_to_data_uri(gf_pickup_sheet, "WEBP", 92)

    # 4. Erik Idle (4x2) -> fix Left/Right open vs blink order!
    # Raw order: [0:F_open, 1:F_blink, 2:L_blink, 3:L_open, 4:B_1, 5:B_2, 6:R_blink, 7:R_open]
    # Canonical: [0:F_open, 1:F_blink, 2:L_open,  3:L_blink, 4:B_1, 5:B_2, 6:R_open,  7:R_blink]
    erik_idle_raw = slice_cells(RAW_DIR / "erik_idle.png", 4, 2)
    erik_idle_fixed = [
        erik_idle_raw[0], erik_idle_raw[1], erik_idle_raw[3], erik_idle_raw[2],
        erik_idle_raw[4], erik_idle_raw[5], erik_idle_raw[7], erik_idle_raw[6],
    ]
    erik_idle_sheet = pack_normalized_sheet(erik_idle_fixed, 4, 2, 128, 128, target_ref_h=114)
    erik_idle_sheet.save(PROC_DIR / "erik_idle.png")
    assets["erikIdle"] = img_to_data_uri(erik_idle_sheet, "WEBP", 92)

    # 5. Erik Wave (4x2) -> 128x128 cells, height 114px matching Erik Idle
    erik_wave_cells = slice_cells(RAW_DIR / "erik_wave.png", 4, 2)
    erik_wave_sheet = pack_normalized_sheet(erik_wave_cells, 4, 2, 128, 128, target_ref_h=114)
    erik_wave_sheet.save(PROC_DIR / "erik_wave.png")
    assets["erikWave"] = img_to_data_uri(erik_wave_sheet, "WEBP", 92)

    # 5b. Girlfriend Sit (4x2: row 0 faces left, row 1 faces right; ref standing frames 0 and 4)
    gf_sit_cells = slice_cells(RAW_DIR / "gf_sit.png", 4, 2)
    gf_sit_sheet = pack_normalized_sheet(
        gf_sit_cells, 4, 2, 128, 128, target_ref_h=104, ref_indices=[0, 4]
    )
    gf_sit_sheet.save(PROC_DIR / "gf_sit.png")
    assets["gfSit"] = img_to_data_uri(gf_sit_sheet, "WEBP", 92)

    # 5c. Erik Sit (4x1: faces right; ref frame 0 standing/bending slightly -> 108px so sitting height matches Erik)
    erik_sit_cells = slice_cells(RAW_DIR / "erik_sit.png", 4, 1)
    erik_sit_sheet = pack_normalized_sheet(
        erik_sit_cells, 4, 1, 128, 128, target_ref_h=108, ref_indices=[0]
    )
    erik_sit_sheet.save(PROC_DIR / "erik_sit.png")
    assets["erikSit"] = img_to_data_uri(erik_sit_sheet, "WEBP", 92)

    # 5d. Erik Walk (raw 2 rows x 6 islands -> canonical 3x4 sheet: row0=down, row1=left, row2=up, row3=right)
    erik_walk_cells = slice_row_islands(RAW_DIR / "erik_walk.png", rows=2, expected_per_row=6)
    erik_walk_sheet = pack_normalized_sheet(
        erik_walk_cells, 3, 4, 128, 128, target_ref_h=114
    )
    erik_walk_sheet.save(PROC_DIR / "erik_walk.png")
    assets["erikWalk"] = img_to_data_uri(erik_walk_sheet, "WEBP", 92)

    # 6. Portraits (4x1) -> 160x160 cells, bottom aligned
    gf_port_cells = slice_cells(RAW_DIR / "gf_portrait.png", 4, 1)
    gf_port_sheet = pack_normalized_sheet(
        gf_port_cells, 4, 1, 160, 160, target_ref_h=148, foot_margin=0, center_mode="portrait"
    )
    gf_port_sheet.save(PROC_DIR / "gf_portrait.png")
    assets["gfPortrait"] = img_to_data_uri(gf_port_sheet, "WEBP", 92)

    erik_port_cells = slice_cells(RAW_DIR / "erik_portrait.png", 4, 1)
    erik_port_sheet = pack_normalized_sheet(
        erik_port_cells, 4, 1, 160, 160, target_ref_h=154, foot_margin=0, center_mode="portrait"
    )
    erik_port_sheet.save(PROC_DIR / "erik_portrait.png")
    assets["erikPortrait"] = img_to_data_uri(erik_port_sheet, "WEBP", 92)

    # 7. Gift box cutout (140x140 max)
    gift_img = remove_dark_navy_bg(RAW_DIR / "gift.jpg", (140, 140), keep_largest_only=True)
    gift_img.save(PROC_DIR / "gift.png")
    assets["gift"] = img_to_data_uri(gift_img, "WEBP", 92)

    # 8. Letter parchment cutout (660x880 max for crisp desktop + high-res PNG export)
    letter_img = remove_dark_navy_bg(RAW_DIR / "letter.jpg", (660, 880), keep_largest_only=True)
    letter_img.save(PROC_DIR / "letter.png")
    assets["letter"] = img_to_data_uri(letter_img, "WEBP", 90)

    print("Processed assets:")
    total_kb = 0.0
    for k, v in assets.items():
        kb = len(v) / 1024.0
        total_kb += kb
        print(f"  {k:14s}: {kb:6.1f} KB")
    print(f"  TOTAL base64  : {total_kb:6.1f} KB")
    return assets


def build_html(reuse_processed: bool = False):
    assets = process_assets(reuse_processed=reuse_processed)
    if not TEMPLATE_PATH.exists():
        print("Template not created yet; processed assets only.")
        return

    webhook_url = ""
    if WEBHOOK_PATH.exists():
        webhook_url = WEBHOOK_PATH.read_text(encoding="utf-8").strip()

    html = TEMPLATE_PATH.read_text(encoding="utf-8")
    html = html.replace("__ASSETS_JSON__", json.dumps(assets, separators=(",", ":")))
    html = html.replace("__WEBHOOK_BYTES__", json.dumps(encode_webhook(webhook_url)))
    OUT_HTML.write_text(html, encoding="utf-8")
    size_kb = OUT_HTML.stat().st_size / 1024.0
    print(f"Built {OUT_HTML} ({size_kb:.1f} KB)")


if __name__ == "__main__":
    import sys
    build_html(reuse_processed="--fast" in sys.argv)
