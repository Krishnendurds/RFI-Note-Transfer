"""
Core engine: pull the markup notes (any colour) out of marked-up drawings and write
them into the numbered points of an RDS RFI form (RDS-CBD2-RFI-xxxx style). The blank
form is bundled (templates/rfi_form.pdf); its description box grows with the points.
"""
import ctypes
import html
import io
import os
import re
import threading
from functools import wraps

import pypdfium2 as pdfium
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, NameObject
from reportlab.lib.colors import Color, white, black
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

# the blank RFI form that ships with the app
DEFAULT_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "rfi_form.pdf")
DEFAULT_INTRO = ("With reference to the attached drawing(s), kindly review the below points "
                 "and advise accordingly.")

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


def _hex(rgb):
    """PDF colour (gray / RGB / CMYK, 0..1) -> '#rrggbb', or '' if none."""
    try:
        v = [min(1.0, max(0.0, float(x))) for x in rgb or []]
    except Exception:  # noqa: BLE001
        return ""
    if len(v) == 1:
        v = v * 3
    elif len(v) == 4:
        c, m, y, k = v
        v = [(1 - c) * (1 - k), (1 - m) * (1 - k), (1 - y) * (1 - k)]
    if len(v) != 3:
        return ""
    return "#" + "".join(f"{round(x * 255):02x}" for x in v)


def _da_colour(da):
    """Text colour from a FreeText /DA string, e.g. '.098 .463 .824 rg /F1 12 Tf'."""
    m = re.search(r"([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+rg", str(da or ""))
    return [float(g) for g in m.groups()] if m else None


def _text_of(value):
    """A PDF text value (str / bytes / text-string object) as plain str."""
    if value is None:
        return ""
    try:
        if isinstance(value, bytes):
            for enc in ("utf-16", "utf-8", "latin-1"):
                try:
                    return value.decode(enc)
                except Exception:  # noqa: BLE001
                    continue
        return str(value)
    except Exception:  # noqa: BLE001
        return ""


def _rich_to_plain(rc):
    """Acrobat rich text (/RC, XHTML) -> plain text."""
    rc = _text_of(rc)
    if not rc:
        return ""
    rc = re.sub(r"<\?xml[^>]*\?>", "", rc)
    rc = re.sub(r"<\s*(br|/p|/div)\b[^>]*>", "\n", rc, flags=re.I)
    rc = re.sub(r"<[^>]+>", "", rc)
    return html.unescape(rc)


def _clean(text):
    text = _text_of(text).replace("\r", "\n")
    text = re.sub(r"[ \t]*\n[ \t]*", " ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


# PDFium is not thread-safe, and Streamlit runs every browser session in its own
# thread. Two sessions inside PDFium at once crash the whole server process
# ("Trace/breakpoint trap"), so every function that opens a PDF with pypdfium2
# runs under this one lock.
_PDFIUM_LOCK = threading.RLock()


def _pdfium_locked(fn):
    @wraps(fn)
    def inner(*a, **kw):
        with _PDFIUM_LOCK:
            return fn(*a, **kw)
    return inner


QUERY_RE = re.compile(r"^\s*(?:query|q|comment|note|rfi)?\s*(?:no\.?\s*)?(\d+)\s*[:.)\-]\s*", re.I)


@_pdfium_locked
def drawing_number(pdf_path):
    """Best guess at the drawing/sheet number (e.g. 2158-P2-RAM-DRG-POD-STR-6043-00)."""
    stem = os.path.splitext(os.path.basename(pdf_path))[0]
    stem = re.sub(r"[_ ]+$", "", stem)
    try:
        doc = pdfium.PdfDocument(pdf_path)
        try:
            text = doc[0].get_textpage().get_text_range()
        finally:
            doc.close()
        m = re.search(re.escape(stem) + r"-\d{2}\b", text)
        if m:
            return m.group(0)
        if stem in text:
            return stem
        # file names often carry extras ("A13.304_L04 PW_RFI"): try shorter leading parts
        parts = re.split(r"(?=[_ ])", stem)
        for k in range(len(parts) - 1, 0, -1):
            cand = "".join(parts[:k]).strip(" _")
            if len(cand) >= 4 and re.search(r"\d", cand) and cand in text:
                m = re.search(re.escape(cand) + r"-\d{2}\b", text)
                return m.group(0) if m else cand
    except Exception:  # noqa: BLE001
        pass
    return stem


SKIP_SUBTYPES = {"/Popup", "/Link", "/Widget", "/PrinterMark", "/TrapNet", "/Watermark",
                 "/3D", "/RichMedia", "/Screen", "/Movie", "/Sound", "/FileAttachment"}


def _open_pdf(pdf_path):
    """PdfReader that also opens files protected with an empty (owner-only) password."""
    reader = PdfReader(pdf_path, strict=False)
    if reader.is_encrypted:
        try:
            ok = reader.decrypt("")
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"the PDF is password-protected ({e})") from e
        if not ok:
            raise ValueError("the PDF is password-protected - please upload an unprotected copy")
    return reader


TITLE_BLOCK_RE = re.compile(
    r"^\s*(?:IFC\b|ISSUED?\s+FOR\b|FOR\s+(?:CONSTRUCTION|APPROVAL|REVIEW|INFORMATION|TENDER|"
    r"COORDINATION|COMMENTS?)\b|REV(?:ISION)?\.?\s*\d*\s*$|AS[\s-]BUILT\b|SHOP\s+DRAWING\b)", re.I)


def _neutral(rgb):
    """True for no colour, or white / black / grey: the look of typed title-block text."""
    if not rgb:
        return True
    try:
        h = _hex(rgb)
        r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
    except Exception:  # noqa: BLE001
        return True
    return max(r, g, b) - min(r, g, b) <= 24


def _is_comment(sub, text, callout, qnum, colour=None):
    """
    True for a review note, whatever its colour. False only for title-block entries typed
    onto the sheet: revision numbers / dates ('00', '10-12-2026') and short uncoloured
    stamps such as 'IFC SUBMISSION'.
    """
    if qnum is not None or callout or sub == "/Text":
        return True
    if not re.search(r"[A-Za-z]{2}", text):
        return False                                   # numbers, dates, symbols only
    words = re.findall(r"[A-Za-z0-9]+", text)
    if _neutral(colour):
        if len(words) < 4:
            return False
        if len(words) <= 7 and TITLE_BLOCK_RE.match(text):
            return False
    return True


def _appearance_text(annot):
    """Text drawn in a markup's appearance, for notes saved without /Contents."""
    try:
        ap = annot["/AP"]["/N"].get_object()
        if "/Subtype" not in ap:                       # appearance states: take the first
            ap = next(iter(ap.values())).get_object()
        page = PageObject.create_blank_page(width=10, height=10)
        page[NameObject("/Contents")] = ap
        page[NameObject("/Resources")] = ap.get("/Resources") or DictionaryObject()
        return page.extract_text() or ""
    except Exception:  # noqa: BLE001
        return ""


def extract_notes(pdf_path):
    """
    Return the markup notes of a drawing, in any colour.
    Each note: drawing, ref, page, type, author, colour ('#rrggbb'), comment (True for a
    real review note, False for short title-block style entries), query_no, text, raw.
    """
    reader = _open_pdf(pdf_path)
    ref = drawing_number(pdf_path)
    notes = []
    for pno, page in enumerate(reader.pages):
        try:
            annots = page.get("/Annots") or []
            annots = annots.get_object() if hasattr(annots, "get_object") else annots
        except Exception:  # noqa: BLE001
            continue
        for a in annots or []:
            try:
                a = a.get_object()
                if not hasattr(a, "get"):
                    continue
                sub = str(a.get("/Subtype") or "")
                if sub in SKIP_SUBTYPES:
                    continue
                text = _clean(a.get("/Contents"))
                if not text:
                    text = _clean(_rich_to_plain(a.get("/RC")))
                if not text and sub == "/FreeText":
                    text = _clean(_appearance_text(a))
                if not text or not re.search(r"[A-Za-z0-9]", text):
                    continue
                callout = a.get("/IT") == "/FreeTextCallout"
                colour = (_num_list(a.get("/C")) or _num_list(a.get("/IC"))
                          or _da_colour(a.get("/DA")) or [])
                rect = _num_list(a.get("/Rect")) or [0, 0, 0, 0]
                m = QUERY_RE.match(text)
                qnum = int(m.group(1)) if m else None
                body = text[m.end():].strip() if m else text
                if not body:
                    body = text
                reply = "/IRT" in a
                notes.append({
                    "drawing": os.path.basename(pdf_path),
                    "ref": ref,
                    "page": pno + 1,
                    "type": ("Reply" if reply else sub.lstrip("/") or "Note")
                            + (" (callout)" if callout else ""),
                    "author": _clean(a.get("/T")),
                    "colour": _hex(colour),
                    "yellow": _is_yellow(colour),
                    "comment": (not reply) and _is_comment(sub, text, callout, qnum, colour),
                    "query_no": qnum,
                    "text": body,
                    "raw": text,
                    "_top": -(rect[3] if len(rect) > 3 else 0),
                    "_left": rect[0] if rect else 0,
                })
            except Exception:  # noqa: BLE001 - one broken markup must not stop the rest
                continue
    notes.sort(key=lambda n: (n["query_no"] is None, n["query_no"] or 0, n["page"], n["_top"], n["_left"]))
    for n in notes:
        n.pop("_top"), n.pop("_left")
    return notes


# ---------------------------------------------------------------- RFI layout
#
# The RFI is read the way a person reads it: from what is VISIBLE on the page.
# The PDF text layer is only used as a helper, because RFI files often carry
# hidden / stacked copies of the form text that do not appear on paper.
#
#  1. find the description section (grey header bar + the rule under the box)
#  2. split the box into the printed lines of text (from the rendered image)
#  3. find the first line that starts a point: 1.  1)  (1)  1:  1-  1  a.  i)  •  …
#     (text layer if it is there, otherwise the shape of the list: a short
#      marker followed by text whose wrapped lines are indented under it)
#  4. everything from that line to the bottom of the box is replaced
#
# If the box has no list at all, the points go under the existing text; if the
# box is empty they start at its top. The result says which case was used.

SCALE = 3                       # render scale (1 px = 1/3 pt)
INK = 140                       # grey level below which a pixel counts as ink

HEADER_WORDS = ("DESCRIPTION OF INFORMATION REQUIRED", "DESCRIPTION OF INFORMATION",
                "INFORMATION REQUIRED", "DESCRIPTION OF THE INFORMATION",
                "DESCRIPTION OF REQUEST", "DESCRIPTION OF QUERY", "QUERY DESCRIPTION",
                "DESCRIPTION")

MARKER_RE = re.compile(r"""^\s*(?:
      (?:query|qry|q|point|item|no\.?|sl\.?\s*no\.?)\s*[\#]?\s*\d{1,3}(?![\d\-/])\s*[.:)\]\-–—]?   # Query 1 / Q1: / No. 1
    | [(\[]\s*\d{1,3}\s*[)\]]                                                        # (1) [1]
    | \d{1,3}\s*[.:)\]\-–—](?!\d)                                                    # 1. 1) 1: 1- (not 1.5)
    | \d{1,3}(?=\s)                                                                  # 1 followed by a space
    | [(\[]?[ivxIVX]{1,4}\s*[.)\]]                                                   # i. ii) (iv)
    | [(\[]?[a-zA-Z]\s*[.)\]](?=\s)                                                  # a. b) (c)
    | [•●○◦▪■□▫‣⁃∙·\-–—*>➢➤►✓✔o](?=\s)                                               # bullets
)""", re.X | re.I)


class RFILayoutError(ValueError):
    pass


def _runs(flags, max_gap=0):
    """[(start, end_inclusive)] of consecutive True values, bridging gaps <= max_gap."""
    out, start, last = [], None, None
    for i, f in enumerate(flags):
        if f:
            if start is None:
                start = i
            elif i - last - 1 > max_gap:
                out.append((start, last))
                start = i
            last = i
    if start is not None:
        out.append((start, last))
    return out


def _all_chars(tp):
    """Every text-layer character in content order, with its box and baseline origin."""
    out = []
    if tp is None:
        return out
    try:
        n = tp.count_chars()
    except Exception:  # noqa: BLE001
        return out
    ox, oy = ctypes.c_double(), ctypes.c_double()
    for i in range(n):
        try:
            ch = tp.get_text_range(i, 1)
            l, b, r, t = tp.get_charbox(i)
        except Exception:  # noqa: BLE001
            ch, l, b, r, t = "", 0, 0, 0, 0
        try:
            pdfium.raw.FPDFText_GetCharOrigin(tp.raw, i, ctypes.byref(ox), ctypes.byref(oy))
            org = (ox.value, oy.value)
        except Exception:  # noqa: BLE001
            org = (l, b)
        try:
            fs = float(pdfium.raw.FPDFText_GetFontSize(tp.raw, i))
        except Exception:  # noqa: BLE001
            fs = 0.0
        out.append({"i": i, "c": ch or "", "l": l, "b": b, "r": r, "t": t,
                    "ox": org[0], "oy": org[1], "fs": fs})
    return out


def _line_text(line, chars, ink, ph, cx0, cx1):
    """
    The real (visible) text of one printed line.
    RFI PDFs may hold hidden, clipped copies of the form text on top of each other, so
    we start from a character sitting exactly where the line's ink starts and read
    the text run forward in content order, keeping it only if its letters are on ink.
    """
    S = SCALE
    top_pt, bot_pt = ph - line["y0"] / S + 1.0, ph - line["y1"] / S - 1.0
    x0_pt = line["x0"] / S
    best, best_score = None, 0.0
    for c in chars:
        if not c["c"].strip() or abs(c["l"] - x0_pt) > 1.5:
            continue
        if not (bot_pt <= c["oy"] <= top_pt):
            continue
        run, start, used = [], c, set()
        for _hop in range(6):                     # the marker and the text may be separate runs
            last_x = start["l"] - 0.01
            for c2 in chars[start["i"]:start["i"] + 300]:
                if c2["c"] in ("\r", "\n"):
                    break
                if abs(c2["oy"] - c["oy"]) > 0.6 or c2["l"] < last_x - 0.5 or c2["l"] > cx1 / S:
                    break
                if c2["i"] in used:
                    break
                used.add(c2["i"])
                run.append(c2)
                if c2["c"].strip():
                    last_x = c2["l"]
            ends = [c2 for c2 in run if c2["c"].strip()]
            if not ends:
                break
            last_r = max(c2["r"] for c2 in ends)
            # next piece of text on the same baseline, just to the right (tab gaps allowed)
            nxt = [c2 for c2 in chars
                   if c2["c"].strip() and c2["i"] not in used and abs(c2["oy"] - c["oy"]) <= 0.6
                   and last_r - 0.5 <= c2["l"] <= last_r + 30
                   and ink.ink_in(int(c2["l"] * S), int((ph - c2["t"]) * S),
                                  int(c2["r"] * S), int((ph - c2["b"]) * S))]
            if not nxt:
                break
            start = min(nxt, key=lambda c2: (c2["l"], c2["i"]))
            run.append({"i": -1, "c": " ", "l": last_r, "b": c["b"], "r": last_r, "t": c["t"],
                        "ox": last_r, "oy": c["oy"], "fs": 0.0})
        letters = [c2 for c2 in run if c2["c"].strip()]
        probe = letters[:20]
        if not probe:
            continue
        on_ink = sum(1 for c2 in probe if ink.ink_in(int(c2["l"] * S), int((ph - c2["t"]) * S),
                                                     int(c2["r"] * S), int((ph - c2["b"]) * S)))
        score = on_ink / len(probe) + min(len(letters), 40) / 400.0
        if score > best_score:
            best, best_score = run, score
    if best is None or best_score < 0.8:
        return "", []
    text = "".join(c["c"] for c in best)
    return text, [c for c in best if c["c"].strip()]


class _Ink:
    """Fast ink queries on the rendered page."""

    def __init__(self, img):
        self.W, self.H = img.size
        self.px = img.load()
        # per-row ink count over the whole width (used for rules / bars)
        self.row_full = []
        x_a, x_b = int(self.W * 0.1), int(self.W * 0.9)
        step = 3
        self.full_n = len(range(x_a, x_b, step))
        for y in range(self.H):
            self.row_full.append(sum(1 for x in range(x_a, x_b, step) if self.px[x, y] < INK))

    def ink_in(self, x0, y0, x1, y1):
        x0, x1 = max(0, x0), min(self.W - 1, x1)
        y0, y1 = max(0, y0), min(self.H - 1, y1)
        for y in range(y0, y1 + 1):
            for x in range(x0, x1 + 1):
                if self.px[x, y] < INK:
                    return True
        return False


def _region_from_page(page, tp):
    pw, ph = page.get_size()
    rgb = page.render(scale=SCALE).to_pil().convert("RGB")
    img = rgb.convert("L")
    ink = _Ink(img)
    W, H, px = ink.W, ink.H, ink.px
    S = SCALE

    # ---- 1. horizontal rules and filled bars across the page
    full = [c > 0.8 * ink.full_n for c in ink.row_full]
    bands = _runs(full)                                  # (y0, y1) px
    bars = [b for b in bands if (b[1] - b[0] + 1) >= 6 * S]    # >= 6pt thick = header bar
    if not bands:
        raise RFILayoutError("The RFI page has no table lines. Is it an RFI form?")

    def band_below(y):
        for b in bands:
            if b[0] > y + 2 * S:
                return b
        return None

    # ---- 2. the description header bar
    chars = _all_chars(tp)
    header = None
    if tp is not None:
        for words in HEADER_WORDS:
            s = tp.search(words, match_case=False)
            bar_hits, plain_hits = [], []
            while (r := s.get_next()):
                i0, cnt = r
                l, b, rr, t = tp.get_charbox(i0)
                cy = int((ph - (b + t) / 2) * S)
                bar = next((bb for bb in bars if bb[0] - S <= cy <= bb[1] + S), None)
                if bar:
                    bar_hits.append(bar)
                    continue
                # a plain (not barred) heading: every letter must be visible ink
                boxes = [tp.get_charbox(j) for j in range(i0, i0 + cnt)]
                if all(ink.ink_in(int(bx[0] * S), int((ph - bx[3]) * S), int(bx[2] * S),
                                  int((ph - bx[1]) * S)) for bx in boxes):
                    plain_hits.append((int((ph - t) * S), int((ph - b) * S) + 2 * S))
            hits = bar_hits or plain_hits
            if hits:
                header = min(hits, key=lambda h: h[0])
                break
    how = "header"
    if header is None:
        # no readable heading: the bar followed by the tallest box is the description
        best, best_h = None, 0
        for b in bars:
            nb = band_below(b[1])
            if not nb:
                continue
            h = nb[0] - b[1]
            if h > best_h:
                best, best_h = b, h
        if best is None:
            # no bars at all: take the tallest gap between two table lines
            for a, nb in zip(bands, bands[1:]):
                if nb[0] - a[1] > best_h:
                    best, best_h = a, nb[0] - a[1]
        if best is None:
            raise RFILayoutError("Could not find the description section of the RFI.")
        header, how = best, "layout"

    box_top = header[1] + 1
    nb = band_below(header[1])
    box_bot = nb[0] - 1 if nb else int(H * 0.95)

    # ---- 3. left / right border of the box (vertical lines)
    y_a, y_b = box_top + 2 * S, box_bot - 2 * S
    if y_b <= y_a:
        raise RFILayoutError("The description section of the RFI is too small.")
    ys = range(y_a, y_b, 2)
    need = 0.9 * len(ys)
    def vline(x):
        return sum(1 for y in ys if px[x, y] < INK) >= need
    left = next((x for x in range(int(W * 0.25), -1, -1) if vline(x)), None)
    right = next((x for x in range(int(W * 0.75), W) if vline(x)), None)
    left = left if left is not None else int(W * 0.05)
    right = right if right is not None else int(W * 0.95)
    # step inside the border lines
    while left < W - 1 and px[left + 1, (y_a + y_b) // 2] < INK:
        left += 1
    while right > 0 and px[right - 1, (y_a + y_b) // 2] < INK:
        right -= 1
    cx0, cx1 = left + 2, right - 2

    # ---- 4. printed lines of text inside the box
    rows = []
    for y in range(box_top, box_bot + 1):
        rows.append(sum(1 for x in range(cx0, cx1) if px[x, y] < INK))
    lines = []
    for a, b in _runs([c > 0 for c in rows]):
        y0, y1 = box_top + a, box_top + b
        if y1 - y0 < 2 * S:                      # specks / underline fragments
            continue
        counts = rows[a:b + 1]
        peak = max(counts)
        base = y0 + max(i for i, c in enumerate(counts) if c >= 0.35 * peak)
        cols = [x for x in range(cx0, cx1) if any(px[x, yy] < INK for yy in range(y0, y1 + 1))]
        if y1 - y0 < 4 * S and cols[-1] - cols[0] > 0.9 * (cx1 - cx0):
            continue                             # edge of a bar / table rule, not text
        # column runs (glyph clusters separated by >= 2.2pt of white)
        clusters = _runs([any(px[x, yy] < INK for yy in range(y0, y1 + 1)) for x in range(cx0, cx1)],
                         max_gap=int(2.2 * S))
        clusters = [(cx0 + c0, cx0 + c1) for c0, c1 in clusters]
        lines.append({"y0": y0, "y1": y1, "base": base, "x0": cols[0], "x1": cols[-1],
                      "clusters": clusters})

    # text of each line from the text layer (if the PDF has one)
    for ln in lines:
        ln["text"], ln["chars"] = _line_text(ln, chars, ink, ph, cx0, cx1)

    # ---- 5. which line starts the points?
    def marker_info(i):
        """(is_marker, x_text_px) for line i."""
        ln = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else None
        hang = nxt is not None and 4 * S <= nxt["x0"] - ln["x0"] <= 40 * S
        # a) text layer
        m = MARKER_RE.match(ln["text"]) if ln["text"] else None
        if m and ln["text"][m.end():].strip():
            k = len(ln["text"][:m.end()].replace(" ", ""))
            after = ln["chars"][k] if k < len(ln["chars"]) else None
            x_text = int(after["l"] * S) if after else (nxt["x0"] if hang else ln["x0"] + int(12.8 * S))
            return True, x_text
        if ln["text"]:
            return False, None
        # b) no text layer (scanned RFI): a short marker at the start of the line, then
        #    text that lines up with the indented continuation line (hanging indent),
        #    or with the text of the next item - the shape of a list.
        def starts(l):   # possible text-start x positions after a short marker
            return [c[0] for c in l["clusters"][1:] if c[0] - l["x0"] <= 22 * S]

        for x_text in starts(ln):
            if hang and abs(nxt["x0"] - x_text) <= 2.5 * S:
                return True, x_text
            if nxt is not None and abs(nxt["x0"] - ln["x0"]) <= 1.5 * S \
                    and any(abs(x2 - x_text) <= 2.5 * S for x2 in starts(nxt)) \
                    and x_text - ln["x0"] >= 4 * S:
                return True, x_text            # one-line items, one under the other
        return False, None

    first, x_text_px = None, None
    for i in range(len(lines)):
        ok, xt = marker_info(i)
        if ok:
            first, x_text_px = i, xt
            break

    # font size: the size printed in the box, else from the line pitch, else 9pt
    sizes = sorted(c["fs"] for ln in lines for c in ln["chars"] if 5 <= c["fs"] <= 16)
    font_size = sizes[len(sizes) // 2] if sizes else None
    if font_size is None and len(lines) >= 2:
        pitches = sorted((b["base"] - a["base"]) / S for a, b in zip(lines, lines[1:]))
        p = pitches[len(pitches) // 4]           # tight line pitch (not the gap between items)
        if 7 <= p <= 16:
            font_size = round(p / 1.17 * 2) / 2
    font_size = min(11.0, max(7.0, font_size or 9.0))

    box_left_pt, box_right_pt = left / S, right / S
    bottom = ph - box_bot / S + 0.8
    grow = _grow_geometry(page, tp, chars, ink, rgb, bands, bars, header, nb, cx0, cx1, ph)
    pad = 9.6                                                  # text inset from the border

    if first is not None:
        ln = lines[first]
        num_ch = ln["chars"][0] if ln["chars"] else None
        x_num = num_ch["l"] if num_ch else ln["x0"] / S
        baseline = num_ch["b"] if num_ch else ph - ln["base"] / S
        x_text = x_text_px / S
        if x_text - x_num < 6:
            x_text = x_num + 12.8
        top = ph - ln["y0"] / S + 1.5
        start_txt = (ln["text"] or "").strip()
        mode = "points"
        msg = (f"Found the points in the RFI (first one starts “{start_txt[:30]}…”)." if start_txt
               else "Found the points in the RFI (read from the page layout).")
    elif lines:
        last = lines[-1]
        x_num = min(l["x0"] for l in lines) / S
        x_text = x_num + 12.8
        baseline = ph - last["base"] / S - font_size * 1.145 * 1.4
        top = ph - last["y1"] / S - 1.0
        mode = "append"
        msg = ("No numbered points were found in the RFI description, "
               "so the points were added under the existing text.")
    else:
        x_num = box_left_pt + pad
        x_text = x_num + 12.8
        baseline = ph - box_top / S - 4 - font_size
        top = ph - box_top / S - 0.5
        mode = "empty"
        msg = "The RFI description is empty, so the points start at the top of the box."

    if baseline - bottom < font_size * 1.5:
        raise RFILayoutError("There is no room left in the RFI description section for the points.")

    return {
        "x_num": round(x_num, 1),
        "x_text": round(x_text, 1),
        "x_right": round(box_right_pt - 13, 1),
        "first_baseline": round(baseline, 1),
        "top": round(top, 1),
        "bottom": round(bottom, 1),
        "white_left": round(box_left_pt + 0.8, 1),
        "white_right": round(box_right_pt - 0.8, 1),
        "font_size": font_size,
        "page_w": pw,
        "page_h": ph,
        "mode": mode,
        "found_by": how,
        "message": msg,
        "grow": grow,
    }


def _grow_geometry(page, tp, chars, ink, rgb, bands, bars, header, nb, cx0, cx1, ph):
    """
    What is needed to make the description box taller and move the sections under it
    down (on to further pages when the sheet is full). None if the form cannot be cut.
    All values in pt, y measured from the page bottom.
    """
    S, H, px = SCALE, ink.H, ink.px
    try:
        if nb is None or (page.get_rotation() or 0) % 360:
            return None
        mb = page.get_mediabox()
        if abs(mb[0]) > 0.01 or abs(mb[1]) > 0.01:
            return None
    except Exception:  # noqa: BLE001
        return None

    def inked(y):
        return any(px[x, y] < INK for x in range(cx0, cx1, 2))

    # footer strip: the frame line at the foot of the page and the small print just above it
    low = bands[-1] if bands[-1][0] > 0.88 * H and bands[-1][0] > nb[1] else None
    if low is not None:
        y, seen, blank, foot_px = low[0] - 1, False, 0, None
        while y > low[0] - 40 * S and y > nb[1]:
            if inked(y):
                seen, blank = True, 0
            else:
                blank += 1
                if seen and blank >= 2 * S:
                    foot_px = y + blank // 2
                    break
            y -= 1
        if foot_px is None:
            foot_px = low[0] - 1
    else:
        foot_px = H - 36 * S
    # top strip of a continuation page: the frame line at the head of the page
    head_px = bands[0][1] + 1 if bands[0][1] < 0.12 * H and bands[0][1] < header[0] else 36 * S

    # the description title bar (with the thin rules that belong to it)
    bar_top_px = header[0]
    for b in reversed([b for b in bands if b[1] < header[0]]):
        if bar_top_px - b[1] <= 1.5 * S:
            bar_top_px = b[0]
        else:
            break
    bar = (ph - (header[1] + 1) / S, ph - bar_top_px / S)
    if not 4 <= bar[1] - bar[0] <= 40:
        bar = None

    # "Page 1 of 1" in the footer, so that it can be renumbered
    page_no = None
    try:
        s = tp.search("Page 1 of 1", match_case=False) if tp is not None else None
        while s is not None and (r := s.get_next()):
            cs = [c for c in chars[r[0]:r[0] + r[1]] if c["c"].strip()]
            if not cs or max(c["t"] for c in cs) > ph - foot_px / S + 2:
                continue
            if not all(ink.ink_in(int(c["l"] * S), int((ph - c["t"]) * S), int(c["r"] * S),
                                  int((ph - c["b"]) * S)) for c in cs):
                continue
            l, b = min(c["l"] for c in cs), min(c["b"] for c in cs)
            rr, t = max(c["r"] for c in cs), max(c["t"] for c in cs)
            dark = min((rgb.getpixel((x, y)) for x in range(int(l * S), int(rr * S) + 1)
                        for y in range(int((ph - t) * S), int((ph - b) * S) + 1)), key=sum)
            sizes = sorted(c["fs"] for c in cs if c["fs"] > 0)
            page_no = {"box": (l, b, rr, t), "baseline": cs[0]["oy"],
                       "size": sizes[len(sizes) // 2] if sizes else 7.0,
                       "colour": tuple(v / 255 for v in dark)}
            break
    except Exception:  # noqa: BLE001
        page_no = None

    rule_y = ph - nb[0] / S
    foot_top = ph - foot_px / S
    if rule_y - foot_top < 5:
        return None
    return {
        "rule_y": rule_y,                                   # top edge of the rule under the box
        "foot_top": foot_top,
        "head_bottom": ph - head_px / S,
        "bar": bar,
        # tops of the title bars under the box: where the lower part may be split
        "cuts": [ph - b[0] / S for b in bars if b[0] > nb[1] and b[1] < foot_px],
        "page_no": page_no,
    }


@_pdfium_locked
def find_points_region(rfi_path):
    """
    Locate where the points go in the RFI.
    Returns dict(x_num, x_text, x_right, first_baseline, top, bottom, white_left,
                 white_right, font_size, page_w, page_h, mode, message).
    mode: 'points' (existing list replaced), 'append' (no list: added under the
    text) or 'empty' (empty box: start at its top).
    """
    try:
        doc = pdfium.PdfDocument(rfi_path)
    except Exception as e:  # noqa: BLE001
        raise RFILayoutError(f"The RFI file could not be opened as a PDF ({e}).") from e
    try:
        if len(doc) == 0:
            raise RFILayoutError("The RFI PDF has no pages.")
        page = doc[0]
        try:
            tp = page.get_textpage()
        except Exception:  # noqa: BLE001
            tp = None
        return _region_from_page(page, tp)
    finally:
        doc.close()


# ---------------------------------------------------------------- RFI header fields
# Submittal date, reference number and subject: each value sits in a table cell
# next to its label. We find the visible label, the cell beside it (from the
# table lines on the rendered page) and the text currently in that cell.

FIELD_LABELS = {
    "date": ("Submittal Date", ["SUBMITTAL DATE", "SUBMISSION DATE", "DATE OF SUBMISSION",
                                "DATE SUBMITTED", "DATE OF SUBMITTAL", "RFI DATE", "ISSUE DATE",
                                "DATE OF ISSUE"]),
    "ref": ("Reference No.", ["REFERENCE NO", "REFERENCE NUMBER", "REF. NO", "REF NO",
                              "RFI NO", "RFI NUMBER", "RFI REF"]),
    "subject": ("Subject", ["SUBJECT", "RFI TITLE"]),
    "project": ("Project", ["PROJECT NAME", "PROJECT TITLE", "NAME OF PROJECT", "PROJECT"]),
}
# labels that are ordinary words: only accepted as "Label:" or at the start of a line,
# so "...the project team..." inside a sentence is never taken for the label
STRICT_LABELS = {"project"}


def _text_rows(chars):
    """
    The text layer regrouped into rows of characters by baseline, left to right, with
    stacked duplicates (the same letter drawn twice at the same spot) removed.
    Returns [(string, [char or None per string position])].
    """
    rows = {}
    for c in chars:
        if not c["c"].strip() or c["r"] <= c["l"]:
            continue
        rows.setdefault(round(c["oy"] * 2) / 2, []).append(c)
    out = []
    for cs in rows.values():
        cs.sort(key=lambda c: (c["l"], c["i"]))
        txt, owners, prev = "", [], None
        for c in cs:
            if prev is not None and c["c"] == prev["c"] and abs(c["l"] - prev["l"]) < 0.6:
                continue                                    # stacked duplicate
            if prev is not None and c["l"] - prev["r"] > 0.17 * (prev["fs"] or 9.0):
                txt += " "
                owners.append(None)
            txt += c["c"]
            owners.append(c)
            prev = c
        out.append((txt, owners))
    return out


def _label_in_content_order(tp, chars, ink, ph, words, strict):
    """
    Second way to find a label: search the text in content order. Needed when a hidden
    copy of other text sits on the same line and mixes in when read by position.
    """
    S = SCALE
    hits = []
    s = tp.search(words, match_case=False)
    while (r := s.get_next()):
        i0, cnt = r
        cs = [chars[j] for j in range(i0, min(i0 + cnt, len(chars))) if chars[j]["c"].strip()]
        if not cs:
            continue
        before = chars[i0 - 1]["c"] if i0 > 0 else ""
        j = i0 + cnt
        while j < len(chars) and chars[j]["c"] in (" ", "\u00a0"):
            j += 1
        after = chars[j]["c"] if j < len(chars) else ""
        if before.isalpha() or (after.isalpha() and j == i0 + cnt):
            continue                                  # part of a longer word
        line_start = i0 == 0 or before in ("\r", "\n") or abs(chars[i0 - 1]["oy"] - cs[0]["oy"]) > 1
        if strict and after != ":" and not line_start:
            continue
        if not all(ink.ink_in(int(c["l"] * S), int((ph - c["t"]) * S), int(c["r"] * S),
                              int((ph - c["b"]) * S)) for c in cs):
            continue
        r_edge = max(c["r"] for c in cs)
        if after in ":." and j < len(chars):
            r_edge = max(r_edge, chars[j]["r"])
        hits.append((min(c["l"] for c in cs), min(c["b"] for c in cs), r_edge, max(c["t"] for c in cs)))
    return max(hits, key=lambda h: h[3]) if hits else None


def _find_label(rows, ink, ph, words_list, strict=False, tp=None, chars=None):
    """Box (l, b, r, t in pt) of the topmost VISIBLE occurrence of a label, incl. ' : .' after it."""
    S = SCALE
    for words in words_list:
        if tp is not None and chars:
            got = _label_in_content_order(tp, chars, ink, ph, words, strict)
        else:
            got = None
        # letters may be split by stray spaces in the text layer: allow one between any two
        body = r"\s*".join(r"\s?".join(re.escape(ch) for ch in w) for w in words.split())
        pat = re.compile(r"(?<![A-Za-z])" + body + r"(?![A-Za-z])\s*[.:#]?\s*[:.]?", re.I)
        hits = []
        for txt, owners in rows:
            for m in pat.finditer(txt):
                if strict and ":" not in m.group(0) and txt[:m.start()].strip():
                    continue
                cs = [c for c in owners[m.start():m.end()] if c is not None]
                if not cs:
                    continue
                if not all(ink.ink_in(int(c["l"] * S), int((ph - c["t"]) * S), int(c["r"] * S),
                                      int((ph - c["b"]) * S)) for c in cs):
                    continue
                hits.append((min(c["l"] for c in cs), min(c["b"] for c in cs),
                             max(c["r"] for c in cs), max(c["t"] for c in cs)))
        if hits and got:
            top = max(hits, key=lambda h: h[3])
            return top if top[3] >= got[3] else got         # topmost on the page
        if hits or got:
            return max(hits, key=lambda h: h[3]) if hits else got
    return None


def _field_from_label(lab, chars, ink, ph, pw):
    S, px, W, H = SCALE, ink.px, ink.W, ink.H
    lx0, lx1 = int(lab[0] * S), int(lab[2] * S)
    ly0, ly1 = int((ph - lab[3]) * S), int((ph - lab[1]) * S)
    ya, yb = max(0, ly0), min(H - 1, ly1)
    # a cell border runs well above and below the text; letter stems (1 l / |) do not
    rows = range(max(0, ya - int(2.5 * S)), min(H - 1, yb + int(2.5 * S)) + 1)

    def vline(x):
        return sum(1 for y in rows if px[x, y] < INK) >= 0.9 * len(rows)

    # left edge of the value: after the cell border / shaded label cell, or just after the label
    x = lx1 + 1
    limit = min(W - 1, lx1 + int(60 * S))
    while x < limit and not vline(x):
        x += 1
    if x < limit:
        while x < W - 1 and vline(x):
            x += 1                                  # step over the rule / grey label cell
        vx0 = x
    else:
        vx0 = lx1 + int(2 * S)
    # right edge: next vertical rule (or the page border area)
    x = vx0 + int(4 * S)
    while x < W - 1 and not vline(x):
        x += 1
    vx1 = x - 1 if x < W - 1 else int(W * 0.95)
    if vx1 - vx0 < 15 * S:
        return None

    # top / bottom: horizontal rules across the value cell
    xs = range(vx0, vx1, 2)

    def hline(y):
        return sum(1 for xx in xs if px[xx, y] < INK) >= 0.9 * len(xs)

    y = ya
    while y > 0 and not hline(y):
        y -= 1
    top = y + 1
    while top < ya and hline(top):
        top += 1
    y = yb
    while y < H - 1 and not hline(y):
        y += 1
    bot = y - 1
    if bot - top < 6 * S or bot - top > 80 * S:     # no sensible cell: use the label's line
        top, bot = ya - int(3 * S), yb + int(3 * S)

    # current text inside the cell
    ix0, ix1 = vx0 + 2, vx1 - 2
    rowink = [sum(1 for xx in range(ix0, ix1) if px[xx, yy] < INK) for yy in range(top + 1, bot)]
    lines = []
    for a, b in _runs([c > 0 for c in rowink]):
        y0, y1 = top + 1 + a, top + 1 + b
        if y1 - y0 < 2 * S:
            continue
        cols = [xx for xx in range(ix0, ix1) if any(px[xx, yy] < INK for yy in range(y0, y1 + 1))]
        if y1 - y0 < 4 * S and cols[-1] - cols[0] > 0.9 * (ix1 - ix0):
            continue
        counts = rowink[a:b + 1]
        peak = max(counts)
        base = y0 + max(i for i, c in enumerate(counts) if c >= 0.35 * peak)
        ln = {"y0": y0, "y1": y1, "base": base, "x0": cols[0], "x1": cols[-1]}
        ln["text"], ln["chars"] = _line_text(ln, chars, ink, ph, ix0, ix1)
        lines.append(ln)

    texts = [ln["text"].strip() for ln in lines if ln["text"].strip()]
    sizes = sorted(c["fs"] for ln in lines for c in ln["chars"] if 5 <= c["fs"] <= 20)
    size = sizes[len(sizes) // 2] if sizes else 9.0
    if lines:
        first = lines[0]
        fx = first["chars"][0]["l"] if first["chars"] else first["x0"] / S
        fbase = first["chars"][0]["oy"] if first["chars"] else ph - first["base"] / S
    else:
        fx = vx0 / S + 3
        fbase = None
    return {
        "value": " ".join(texts),
        "readable": bool(texts) or not lines,       # False: text is there but only as an image
        "box": (vx0 / S + 0.8, ph - bot / S + 0.8, vx1 / S - 0.8, ph - top / S - 0.8),  # l, b, r, t
        "x": round(max(fx, vx0 / S + 0.8), 1),
        "baseline": round(fbase, 1) if fbase is not None else None,
        "font_size": float(size),
    }


@_pdfium_locked
def find_header_fields(rfi_path):
    """
    Find the Submittal Date, Reference No. and Subject cells of the RFI.
    Returns {key: field or None}; field = dict(label, value, readable, box, x, baseline, font_size).
    """
    out = {k: None for k in FIELD_LABELS}
    try:
        doc = pdfium.PdfDocument(rfi_path)
    except Exception:  # noqa: BLE001
        return out
    try:
        page = doc[0]
        pw, ph = page.get_size()
        tp = page.get_textpage()
        chars = _all_chars(tp)
        if not chars:                         # scanned RFI: no text to read or replace
            return {k: {"label": lab, "value": "", "readable": False}
                    for k, (lab, _w) in FIELD_LABELS.items()}
        ink = _Ink(page.render(scale=SCALE).to_pil().convert("L"))
        rows = _text_rows(chars)
        for key, (label, words) in FIELD_LABELS.items():
            try:
                lab = _find_label(rows, ink, ph, words, strict=key in STRICT_LABELS,
                                  tp=tp, chars=chars)
                f = _field_from_label(lab, chars, ink, ph, pw) if lab else None
            except Exception:  # noqa: BLE001 - a field we cannot read is simply not offered
                f = None
            if f:
                f["label"] = label
                out[key] = f
        return out
    finally:
        doc.close()


def _draw_field(c, f, text):
    """Blank a header cell and write `text` in it (wrapped and shrunk to fit)."""
    l, b, r, t = f["box"]
    c.setFillColor(white)
    c.rect(l, b, r - l, t - b, stroke=0, fill=1)
    text = " ".join(str(text).split())
    if not text:
        return
    width = r - f["x"] - 2
    height = t - b
    size = f["font_size"]
    while True:
        lines = _wrap(text, size, width)
        lead = size * 1.15
        if len(lines) * lead <= height - 1 or size <= 5:
            break
        size = round(size - 0.25, 2)
    block = (len(lines) - 1) * lead
    base = f["baseline"]
    if base is None or base - block < b + size * 0.25:
        # centre the block vertically in the cell
        base = (t + b) / 2 + block / 2 - size * 0.35
    base = min(base, t - size * 0.8)
    c.setFillColor(black)
    c.setFont(FONT, size)
    for ln in lines:
        c.drawString(f["x"], base, ln)
        base -= lead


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


def _blocks(intro, points, reg, size, start_number=1):
    """The text to write, as blocks: [{'num': '1.' or None, 'lines': [...], 'gap': space after}]."""
    out = []
    intro = "\n".join(" ".join(ln.split()) for ln in str(intro or "").splitlines() if ln.strip())
    if intro:
        out.append({"num": None, "lines": _wrap(intro, size, reg["x_right"] - reg["x_num"]),
                    "gap": size * 0.45})
    width = reg["x_right"] - reg["x_text"]
    for i, p in enumerate(points):
        out.append({"num": f"{start_number + i}.", "lines": _wrap(p, size, width), "gap": size * 0.32})
    return out


def _height(blocks, lead):
    """Distance from the first baseline to the last one."""
    lines = sum(len(b["lines"]) for b in blocks)
    return max(0, lines - 1) * lead + sum(b["gap"] for b in blocks[:-1])


def _flow(blocks, reg, size):
    """
    Lay the text out over as many pages as it needs, and move the sections under the
    description box down after it. Returns one dict per page:
    {'text': [(x, baseline, string)], 'strips': [(src_low, src_high, dest_low)]}.
    """
    g, ph = reg["grow"], reg["page_h"]
    lead, pad = size * 1.145, size * 0.75
    cut = g["rule_y"] + 0.2                           # the rule under the box moves with what follows
    foot, head = g["foot_top"], g["head_bottom"]
    bar = g["bar"]
    bar_h = (bar[1] - bar[0]) if bar else 0.0
    limit = foot + pad + 1.5                          # lowest baseline on a page
    cont_first = head - bar_h - size - 4.5            # first baseline on a continuation page
    per_page = int((cont_first - limit) / lead) + 1   # lines on a full continuation page

    def new_page(with_bar):
        strips = [(0.0, foot, 0.0), (head, ph, head)]
        if with_bar and bar:
            strips.append((bar[0], bar[1], head - bar_h))
        return {"text": [], "strips": strips, "top": head - (bar_h if with_bar else 0.0), "close": []}

    pages = [{"text": [], "strips": [(0.0, foot, 0.0), (cut, ph, cut)], "top": cut, "close": []}]
    y = reg["first_baseline"]
    fresh = False                                     # page 1 already holds the form header
    for b in blocks:
        n = len(b["lines"])
        if not fresh and y - (n - 1) * lead < limit and n <= per_page:
            pages.append(new_page(True))              # keep a point together on the next page
            y, fresh = cont_first, True
        for k, ln in enumerate(b["lines"]):
            if y < limit and not fresh:
                pages.append(new_page(True))
                y = cont_first
            if k == 0 and b["num"]:
                pages[-1]["text"].append((reg["x_num"], y, b["num"]))
            pages[-1]["text"].append((reg["x_text"] if b["num"] else reg["x_num"], y, ln))
            y -= lead
            fresh = False
        y -= b["gap"]
    last_base = y + lead + (blocks[-1]["gap"] if blocks else 0.0)

    # sections under the box, kept whole, in their order
    edges = [cut] + sorted((c for c in g["cuts"] if foot + 1 < c < cut - 1), reverse=True) + [foot]
    cursor = min(pages[-1]["top"], last_base - pad)   # where the box ends
    placed = False
    for hi, lo in zip(edges, edges[1:]):
        h = hi - lo
        if cursor - h < foot - 0.05:
            if placed:
                pages[-1]["close"].append(cursor)     # rule under a section cut off by the page end
            pages.append(new_page(False))
            cursor, placed = head, False
        placed = True
        pages[-1]["strips"].append((lo, hi, cursor - h))
        cursor -= h
    for pg in pages:
        pg.pop("top")
    return pages


def _fillers(strips, foot, top):
    """Gaps (low, high) between the placed strips: page area with only the side borders."""
    spans = sorted((d, d + (hi - lo)) for lo, hi, d in strips)
    gaps, y = [], foot
    for lo, hi in spans:
        if lo - y > 0.05:
            gaps.append((y, lo))
        y = max(y, hi)
    if top - y > 0.05:
        gaps.append((y, top))
    return gaps


def _write_pages(rfi_path, pages, overlays, reg, out_path, title=None):
    """Assemble the output: each page is built from horizontal strips of the form page."""
    reader = _open_pdf(rfi_path)
    writer = PdfWriter()
    writer.append(reader, pages=[0])
    src = writer.pages[0]
    pw, ph = reg["page_w"], reg["page_h"]
    form = DecodedStreamObject()
    form.set_data(src.get_contents().get_data() if src.get_contents() is not None else b"")
    res = src.get("/Resources")
    form.update({
        NameObject("/Type"): NameObject("/XObject"),
        NameObject("/Subtype"): NameObject("/Form"),
        NameObject("/BBox"): ArrayObject([FloatObject(0), FloatObject(0), FloatObject(pw), FloatObject(ph)]),
        NameObject("/Resources"): res if res is not None else DictionaryObject(),
    })
    form_ref = writer._add_object(form)
    blank_y = reg["bottom"] + 0.6                     # a sliver of the box: side borders only
    for pg, overlay in zip(pages, overlays):
        ops = []

        def place(lo, hi, dest, sy=1.0):
            hgt = (hi - lo) * sy
            ops.append(f"q 0 {dest:.3f} {pw:.3f} {hgt:.3f} re W n "
                       f"1 0 0 {sy:.5f} 0 {dest - lo * sy:.3f} cm /RFIForm Do Q")

        for lo, hi in pg["fillers"]:
            place(blank_y, blank_y + 0.4, lo, (hi - lo) / 0.4)
        for lo, hi, dest in pg["strips"]:
            place(lo, hi, dest)
        page = writer.add_blank_page(width=pw, height=ph)
        content = DecodedStreamObject()
        content.set_data("\n".join(ops).encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(content)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/XObject"): DictionaryObject({NameObject("/RFIForm"): form_ref})})
        page.merge_page(overlay)
    writer.remove_page(0)
    _metadata(writer, reader, title)
    with open(out_path, "wb") as f:
        writer.write(f)


def _metadata(writer, reader, title=None):
    meta = {}
    try:
        if reader.metadata:
            meta = {k: v for k, v in reader.metadata.items() if isinstance(v, str)}
    except Exception:  # noqa: BLE001
        meta = {}
    if title:
        meta["/Title"] = title
    if meta:
        writer.add_metadata(meta)


def _draw_fields(c, fields, field_info, rfi_path):
    changed = []
    if fields:
        field_info = field_info or find_header_fields(rfi_path)
        for key, text in fields.items():
            f = field_info.get(key)
            if f is None or text is None or " ".join(str(text).split()) == " ".join(f["value"].split()):
                continue
            _draw_field(c, f, text)
            changed.append(key)
    return changed


def build_rfi(rfi_path, points, out_path, region=None, start_number=1, fields=None, field_info=None,
              intro=""):
    """
    Write `points` (list of strings; a point may contain '\n' for its own lines, e.g. a
    'Ref:' line) into the description box of the RFI form, after the optional `intro`
    paragraph. When the text is longer than the box, the box is made taller and the
    sections under it move down, on to further pages when the sheet is full.
    fields: {key: new text} for header cells to change ('date', 'ref', 'subject', 'project');
    field_info: the result of find_header_fields (looked up if not given).
    Returns info dict: font_size, overflow, pages, grown, region, fields_changed.
    """
    reg = dict(region or find_points_region(rfi_path))
    size = reg["font_size"]
    pw, ph = reg["page_w"], reg["page_h"]
    # room for the widest number ("12.") before the text
    widest = pdfmetrics.stringWidth(f"{start_number + max(len(points), 1) - 1}.", FONT, size)
    reg["x_text"] = max(reg["x_text"], round(reg["x_num"] + widest + 3.5, 1))
    title = " ".join(str((fields or {}).get("ref") or "").split()) or None

    def fits(sz):
        bl = _blocks(intro, points, reg, sz, start_number)
        return reg["first_baseline"] - _height(bl, sz * 1.145) >= reg["bottom"] + sz * 0.75 - 0.01

    grown = not fits(size) and bool(reg.get("grow"))
    if not grown:
        while not fits(size) and size > 6.0:          # a form that cannot be cut: shrink the text
            size = round(size - 0.25, 2)
    overflow = not grown and not fits(size)
    blocks = _blocks(intro, points, reg, size, start_number)
    lead = size * 1.145

    def white_box(c):
        c.setFillColor(white)
        c.rect(reg["white_left"], reg["bottom"], reg["white_right"] - reg["white_left"],
               reg["top"] - reg["bottom"], stroke=0, fill=1)

    if not grown:
        buf = io.BytesIO()
        c = canvas.Canvas(buf, pagesize=(pw, ph))
        white_box(c)
        c.setFillColor(black)
        c.setFont(FONT, size)
        y = reg["first_baseline"]
        for b in blocks:
            if b["num"]:
                c.drawString(reg["x_num"], y, b["num"])
            for ln in b["lines"]:
                c.drawString(reg["x_text"] if b["num"] else reg["x_num"], y, ln)
                y -= lead
            y -= b["gap"]
        changed = _draw_fields(c, fields, field_info, rfi_path)
        c.save()
        buf.seek(0)
        reader = _open_pdf(rfi_path)
        writer = PdfWriter()
        writer.append(reader)
        writer.pages[0].merge_page(PdfReader(buf).pages[0])
        _metadata(writer, reader, title)
        with open(out_path, "wb") as f:
            writer.write(f)
        return {"font_size": size, "overflow": overflow, "pages": len(writer.pages), "grown": False,
                "region": reg, "fields_changed": changed}

    g = reg["grow"]
    pages = _flow(blocks, reg, size)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(pw, ph))
    changed = []
    for i, pg in enumerate(pages):
        pg["fillers"] = _fillers(pg["strips"], g["foot_top"], ph)
        c.setFillColor(white)
        if i == 0:
            white_box(c)
        for lo, hi in pg["fillers"]:
            c.rect(reg["white_left"], lo - 0.05, reg["white_right"] - reg["white_left"],
                   hi - lo + 0.1, stroke=0, fill=1)
        c.setStrokeColor(black)
        c.setLineWidth(0.6)
        for y in pg["close"]:
            c.line(reg["white_left"] - 0.8, y, reg["white_right"] + 0.8, y)
        c.setFillColor(black)
        c.setFont(FONT, size)
        for x, y, text in pg["text"]:
            c.drawString(x, y, text)
        if i == 0:
            changed = _draw_fields(c, fields, field_info, rfi_path)
        pn = g.get("page_no")
        if pn and len(pages) > 1:
            l, b, r, t = pn["box"]
            c.setFillColor(white)
            c.rect(l - 6, b - 1, r - l + 12, t - b + 2, stroke=0, fill=1)
            c.setFillColor(Color(*pn["colour"]))
            c.setFont(FONT, pn["size"])
            c.drawCentredString((l + r) / 2, pn["baseline"], f"Page {i + 1} of {len(pages)}")
        c.showPage()
    c.save()
    buf.seek(0)
    _write_pages(rfi_path, pages, PdfReader(buf).pages, reg, out_path, title)
    return {"font_size": size, "overflow": False, "pages": len(pages), "grown": True,
            "region": reg, "fields_changed": changed}


@_pdfium_locked
def render_pages(pdf_path, scale=1.6):
    """Every page of a PDF as PNG bytes."""
    out = []
    doc = pdfium.PdfDocument(pdf_path)
    try:
        for i in range(len(doc)):
            buf = io.BytesIO()
            doc[i].render(scale=scale).to_pil().save(buf, format="PNG")
            out.append(buf.getvalue())
    finally:
        doc.close()
    return out


@_pdfium_locked
def render_png(pdf_path, png_path, scale=1.6):
    doc = pdfium.PdfDocument(pdf_path)
    try:
        doc[0].render(scale=scale).to_pil().save(png_path)
    finally:
        doc.close()
