"""
Core engine: pull yellow notes out of marked-up drawings and write them into
the numbered points of an RDS RFI form (RDS-CBD2-RFI-xxxx style).
"""
import io
import os
import re

import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import white, black
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

# ---------------------------------------------------------------- fonts
FONT = "Helvetica"
for _cand in (r"C:\Windows\Fonts\arial.ttf", "/usr/share/fonts/truetype/msttcorefonts/Arial.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"):
    if os.path.exists(_cand):
        try:
            pdfmetrics.registerFont(TTFont("RFIArial", _cand))
            FONT = "RFIArial"
            break
        except Exception:
            pass


# ---------------------------------------------------------------- notes
def _num_list(obj):
    try:
        return [float(v) for v in obj]
    except Exception:
        return None


def _is_yellow(rgb):
    return bool(rgb) and len(rgb) == 3 and rgb[0] > 0.8 and rgb[1] > 0.75 and rgb[2] < 0.6


def _clean(text):
    text = (text or "").replace("\r", "\n")
    text = re.sub(r"[ \t]*\n[ \t]*", " ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


QUERY_RE = re.compile(r"^\s*(?:query|q|comment|note|rfi)?\s*(?:no\.?\s*)?(\d+)\s*[:.)\-]\s*", re.I)


def drawing_number(pdf_path):
    """Best guess at the drawing/sheet number (e.g. 2158-P2-RAM-DRG-POD-STR-6043-00)."""
    stem = os.path.splitext(os.path.basename(pdf_path))[0]
    stem = re.sub(r"[_ ]+$", "", stem)
    try:
        doc = pdfium.PdfDocument(pdf_path)
        text = doc[0].get_textpage().get_text_range()
        doc.close()
        m = re.search(re.escape(stem) + r"-\d{2}\b", text)
        if m:
            return m.group(0)
        if stem in text:
            return stem
    except Exception:
        pass
    return stem


def extract_notes(pdf_path):
    """Return the comment notes on a drawing. Yellow ones are flagged 'yellow': True."""
    reader = PdfReader(pdf_path)
    ref = drawing_number(pdf_path)
    notes = []
    for pno, page in enumerate(reader.pages):
        for a in page.get("/Annots") or []:
            a = a.get_object()
            sub = a.get("/Subtype")
            if sub in ("/Popup", "/Link", "/Widget"):
                continue
            text = _clean(a.get("/Contents"))
            if not text:
                continue
            colour = _num_list(a.get("/C")) or []
            fill = _num_list(a.get("/IC")) or []
            yellow = _is_yellow(colour) or _is_yellow(fill)
            rect = _num_list(a.get("/Rect")) or [0, 0, 0, 0]
            m = QUERY_RE.match(text)
            qnum = int(m.group(1)) if m else None
            body = text[m.end():].strip() if m else text
            notes.append({
                "drawing": os.path.basename(pdf_path),
                "ref": ref,
                "page": pno + 1,
                "type": str(sub).lstrip("/") + (" (callout)" if a.get("/IT") == "/FreeTextCallout" else ""),
                "author": _clean(a.get("/T")),
                "yellow": yellow,
                "query_no": qnum,
                "text": body,
                "raw": text,
                "_top": -rect[3],
                "_left": rect[0],
            })
    notes.sort(key=lambda n: (n["query_no"] is None, n["query_no"] or 0, n["page"], n["_top"], n["_left"]))
    for n in notes:
        n.pop("_top"), n.pop("_left")
    return notes


# ---------------------------------------------------------------- RFI layout
def find_points_region(rfi_path):
    """
    Locate the numbered points block in the RFI.
    Returns dict(x_num, x_text, x_right, first_baseline, top, bottom, font_size, page_h).
    """
    doc = pdfium.PdfDocument(rfi_path)
    page = doc[0]
    pw, ph = page.get_size()
    scale = 2
    img = page.render(scale=scale).to_pil().convert("L")
    W, H = img.size
    px = img.load()

    def full_rule(y):
        dark = sum(1 for x in range(int(W * 0.1), int(W * 0.9), 4) if px[x, y] < 120)
        return dark > 0.8 * ((int(W * 0.9) - int(W * 0.1)) / 4)

    rules = [y for y in range(H) if full_rule(y)]

    tp = page.get_textpage()
    # header bar "DESCRIPTION OF INFORMATION REQUIRED": pick the visible one (dark bar behind it)
    header_bottom = None
    s = tp.search("DESCRIPTION OF INFORMATION REQUIRED", match_case=False)
    cands = []
    while (r := s.get_next()):
        cands.append(tp.get_charbox(r[0]))
    for b in sorted(cands, key=lambda b: -b[3]):
        y_px = int((ph - (b[1] + b[3]) / 2) * scale)
        if 0 <= y_px < H and px[int(b[0] * scale) - 4, y_px] < 140:  # bar is grey behind the text
            header_bottom = b[1]
            break

    # "1." in the left number column, inside the description block, topmost
    first = None
    s = tp.search("1.", match_case=True)
    while (r := s.get_next()):
        b = tp.get_charbox(r[0])
        if b[0] > 47:
            continue
        if header_bottom is not None and b[3] > header_bottom:
            continue
        # must actually be visible (ink in the render)
        x0, x1 = int(b[0] * scale), int(b[2] * scale)
        y0, y1 = int((ph - b[3]) * scale), int((ph - b[1]) * scale)
        ink = any(px[x, y] < 128 for x in range(x0, x1 + 1) for y in range(y0, y1 + 1) if 0 <= x < W and 0 <= y < H)
        if ink and (first is None or b[1] > first[1]):
            first = b
    doc.close()

    if first is None:
        raise ValueError("Could not find point '1.' in the RFI description section.")

    first_px = (ph - first[1]) * scale
    below = [y for y in rules if y > first_px]
    if not below:
        raise ValueError("Could not find the line under the description section.")
    bottom = ph - below[0] / scale + 0.8
    return {
        "x_num": round(first[0], 1),
        "x_text": round(first[0] + 12.8, 1),
        "x_right": round(pw - 55, 1),
        "first_baseline": round(first[1], 1),
        "top": round(first[1] + 9.5, 1),
        "bottom": round(bottom, 1),
        "white_left": round(first[0] - 3, 1),
        "white_right": round(pw - 42, 1),
        "font_size": 9.0,
        "page_w": pw,
        "page_h": ph,
    }


def _wrap(text, size, width):
    lines = []
    for para in text.split("\n"):
        words, line = para.split(), ""
        for w in words:
            trial = (line + " " + w).strip()
            if pdfmetrics.stringWidth(trial, FONT, size) <= width:
                line = trial
            else:
                if line:
                    lines.append(line)
                # very long single token: hard-break
                while pdfmetrics.stringWidth(w, FONT, size) > width:
                    cut = len(w)
                    while cut > 1 and pdfmetrics.stringWidth(w[:cut], FONT, size) > width:
                        cut -= 1
                    lines.append(w[:cut])
                    w = w[cut:]
                line = w
        lines.append(line)
    return lines


def _layout(points, reg, size):
    lead = size * 1.145
    gap = size * 0.32
    width = reg["x_right"] - reg["x_text"]
    blocks = [_wrap(p, size, width) for p in points]
    height = sum(len(b) * lead for b in blocks) + gap * (len(blocks) - 1)
    return blocks, lead, gap, height


def build_rfi(rfi_path, points, out_path, region=None, start_number=1):
    """
    Replace the numbered points of the RFI with `points` (list of strings; a point may
    contain '\n' for its own lines, e.g. a 'Ref:' line). Returns info dict.
    """
    reg = region or find_points_region(rfi_path)
    avail = reg["first_baseline"] - reg["bottom"] + reg["font_size"] * 0.25

    size = reg["font_size"]
    while True:
        blocks, lead, gap, height = _layout(points, reg, size)
        if height - lead + size <= avail or size <= 6.0:
            break
        size = round(size - 0.25, 2)
    overflow = height - lead + size > avail

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(reg["page_w"], reg["page_h"]))
    c.setFillColor(white)
    c.setStrokeColor(white)
    c.rect(reg["white_left"], reg["bottom"], reg["white_right"] - reg["white_left"],
           reg["top"] - reg["bottom"], stroke=0, fill=1)
    c.setFillColor(black)
    c.setFont(FONT, size)
    y = reg["first_baseline"]
    for i, lines in enumerate(blocks):
        c.drawString(reg["x_num"], y, f"{start_number + i}.")
        for ln in lines:
            c.drawString(reg["x_text"], y, ln)
            y -= lead
        y -= gap
    c.save()
    buf.seek(0)

    reader = PdfReader(rfi_path)
    overlay = PdfReader(buf).pages[0]
    writer = PdfWriter()
    writer.append(reader)
    writer.pages[0].merge_page(overlay)
    if reader.metadata:
        writer.add_metadata({k: v for k, v in reader.metadata.items() if isinstance(v, str)})
    with open(out_path, "wb") as f:
        writer.write(f)
    return {"font_size": size, "overflow": overflow, "region": reg}



def render_png(pdf_path, png_path, scale=1.6):
    doc = pdfium.PdfDocument(pdf_path)
    doc[0].render(scale=scale).to_pil().save(png_path)
    doc.close()
