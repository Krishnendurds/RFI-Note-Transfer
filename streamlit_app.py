"""
RFI Note Transfer - Streamlit app.

Upload one or more marked-up drawing PDFs (comment notes in any colour). The app
writes the notes as numbered points into a new RFI, made from the blank RFI form
that ships with the app. The description box grows with the number of points.

Run:  python -m streamlit run streamlit_app.py
"""
import datetime
import html
import os
import re
import tempfile

import streamlit as st

import rfi_core

st.set_page_config(page_title="RFI Note Transfer", page_icon="📄", layout="wide")

# ------------------------------------------------------------------ styling
st.markdown("""
<style>
.block-container {padding-top: 1.6rem; max-width: 1300px;}
#MainMenu, footer {visibility: hidden;}
.stApp {background: linear-gradient(180deg, #EAF4F8 0%, #F3F8FA 50%, #FFF9EF 100%);}

/* header banner */
.hero {
  background: linear-gradient(115deg, #0B3954 0%, #087E8B 60%, #1FA6A0 100%);
  border-radius: 18px; padding: 28px 34px; color: #fff; margin-bottom: 1.4rem;
  box-shadow: 0 10px 30px rgba(8,126,139,.25); position: relative; overflow: hidden;
}
.hero:after {content:""; position:absolute; right:-60px; top:-60px; width:220px; height:220px;
  border-radius:50%; background: rgba(255,255,255,.10);}
.hero h1 {color: #fff; font-size: 2.1rem; margin: 0 0 4px 0; padding: 0;}
.hero p  {color: #DFF3F4; margin: 0; font-size: 1rem; max-width: 760px;}
.hero .tag {display:inline-block; background: rgba(255,255,255,.2); color:#fff;
  border-radius: 999px; padding: 3px 12px; font-size: .78rem; margin-bottom: 10px;
  letter-spacing: .06em; font-weight:600;}

/* numbered steps, one colour each */
.step {display:flex; align-items:center; gap:12px; margin: 1.5rem 0 .6rem 0;}
.step .num {color:#fff; width:36px; height:36px; border-radius:50%; font-size:1.05rem;
  display:flex; align-items:center; justify-content:center; font-weight:700; flex-shrink:0;
  box-shadow: 0 4px 10px rgba(0,0,0,.15);}
.step.s1 .num {background: linear-gradient(135deg,#0B3954,#1D6A96);}
.step.s2 .num {background: linear-gradient(135deg,#F2A900,#FFD54F);}
.step.s3 .num {background: linear-gradient(135deg,#12A37F,#4ADEB0);}
.step .title {font-size:1.25rem; font-weight:700; color:#1B2430;}
.step .sub {font-size:.88rem; color:#5B6675;}

/* stat tiles */
.stat {border-radius:14px; padding:16px 20px; color:#fff; box-shadow: 0 6px 16px rgba(0,0,0,.08);}
.stat.c1 {background: linear-gradient(135deg,#0B3954,#1D6A96);}
.stat.c2 {background: linear-gradient(135deg,#F2A900,#FFC93C);}
.stat.c3 {background: linear-gradient(135deg,#E4572E,#F28C5B);}
.stat.c4 {background: linear-gradient(135deg,#12A37F,#4ADEB0);}
.stat .v {font-size:1.8rem; font-weight:800; line-height:1.1;}
.stat .l {font-size:.78rem; opacity:.92; text-transform:uppercase; letter-spacing:.06em;}

/* chips */
.note-head {display:flex; flex-wrap:wrap; gap:6px; align-items:center; margin-bottom:6px;}
.chip {border-radius:999px; padding:3px 11px; font-size:.78rem; font-weight:600;
  background:#EEF2F7; color:#33415C;}
.chip.yellow {background:#FFE58A; color:#6B4E00;}
.chip.other {background:#E5E7EB; color:#4B5563;}
.swatch {display:inline-block; width:11px; height:11px; border-radius:3px; margin-right:5px;
  vertical-align:-1px; border:1px solid rgba(0,0,0,.25);}
[class*="st-key-detailscard"] {background:#fff; border-radius:14px;
  box-shadow: 0 3px 12px rgba(40,40,90,.06); border-left: 6px solid #1D6A96 !important;}
.dwg-head {font-weight:700; color:#0B3954; margin:.9rem 0 .3rem 0; font-size:1.02rem;}
.chip.query {background:#DCEBFF; color:#1F4E79;}
.chip.extra {background:#FFE1D4; color:#A8381A;}

/* cards: coloured left edge */
[class*="st-key-notecard"], [class*="st-key-extracard"], [class*="st-key-upcard"] {
  background:#fff; border-radius:14px; box-shadow: 0 3px 12px rgba(40,40,90,.06);}
[class*="st-key-notecard"]  {border-left: 6px solid #F2C200 !important;}
[class*="st-key-extracard"] {border-left: 6px solid #E4572E !important;}
[class*="st-key-upcard"]    {border-top: 5px solid #087E8B !important;}

/* ready panel */
.ready {border-radius:16px; padding:18px 22px; margin:.4rem 0 .8rem 0; color:#fff;
  background: linear-gradient(120deg,#0F9D78,#22C55E); box-shadow:0 8px 22px rgba(18,163,127,.25);}
.ready.warn {background: linear-gradient(120deg,#E08600,#F5B400);}
.ready.bad  {background: linear-gradient(120deg,#C0262D,#F0525A);}
.ready .big {font-size:1.25rem; font-weight:750;}
.ready .small {font-size:.9rem; opacity:.95;}

/* sidebar */
[data-testid="stSidebar"] {background: linear-gradient(180deg,#0B3954 0%, #0E5A6E 100%);}
[data-testid="stSidebar"] * {color:#EAF6F7;}
[data-testid="stSidebar"] hr {border-color: rgba(255,255,255,.2);}
.pv {display:flex; gap:8px; background:rgba(255,255,255,.10); border:1px solid rgba(255,255,255,.18);
  border-left:4px solid #FFD54F; border-radius:10px; padding:8px 10px; margin-bottom:8px;
  font-size:.85rem; line-height:1.35;}
.pv.x {border-left-color:#F28C5B;}
.pv-n {font-weight:800; color:#FFD54F !important;}
.pv.x .pv-n {color:#F7A47C !important;}

[data-testid="stFileUploader"] section {border-radius:12px; border:2px dashed #8CC7CC;
  background:#F4FAFB;}
.stButton button, .stDownloadButton button {border-radius:10px; font-weight:650;
  padding: .55rem 1.4rem;}
.stDownloadButton button {background: linear-gradient(120deg,#087E8B,#0B3954) !important;
  border:none !important; color:#fff !important; font-size:1.05rem; padding:.7rem 1.8rem;
  box-shadow:0 6px 16px rgba(8,126,139,.3);}
[data-testid="stSidebar"] .stButton button {background:rgba(255,255,255,.12);
  border:1px solid rgba(255,255,255,.3);}
</style>
""", unsafe_allow_html=True)


def step(num, title, sub=""):
    st.markdown(
        f'<div class="step s{num}"><div class="num">{num}</div><div>'
        f'<div class="title">{title}</div>'
        + (f'<div class="sub">{sub}</div>' if sub else "") + "</div></div>",
        unsafe_allow_html=True)


def stat(col, value, label, color=1):
    col.markdown(f'<div class="stat c{color}"><div class="v">{value}</div>'
                 f'<div class="l">{label}</div></div>', unsafe_allow_html=True)


st.markdown("""
<div class="hero">
  <span class="tag">RDS · CBD2</span>
  <h1>📄 RFI Note Transfer</h1>
  <p>Upload your marked-up drawings (notes in any colour, one or many drawings) and
  the RFI is created for you, with every note as a numbered point.</p>
</div>
""", unsafe_allow_html=True)

# uploader keys change on "Start over" so the uploaders come back empty
st.session_state.setdefault("upload_round", 0)
rnd = st.session_state.upload_round


def start_over():
    keep = st.session_state.upload_round + 1
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    st.session_state.upload_round = keep


# ------------------------------------------------------------------ uploads
step(1, "Upload your drawings", "The RFI is created automatically from the notes on them")
with st.container(border=True, key="upcard_d"):
    st.markdown("**🗺️ Marked-up drawing PDF(s)**  \n"
                "<span style='color:#5B6675;font-size:.85rem'>One or more drawings · "
                "notes in any colour · select several files at once</span>",
                unsafe_allow_html=True)
    drawings = st.file_uploader("Drawings", type=["pdf"], accept_multiple_files=True,
                                label_visibility="collapsed", key=f"drawings_{rnd}")
with st.expander("Use a different RFI form (optional)"):
    st.caption("Not needed: the standard RDS-CBD2 RFI form is built in. Upload an RFI PDF here "
               "only if the points must go into another form.")
    rfi = st.file_uploader("RFI form", type=["pdf"], label_visibility="collapsed",
                           key=f"rfi_{rnd}")

if not drawings:
    st.info("👆 Upload the marked-up drawing PDF(s) to continue.")
    st.stop()
if rfi is None and not os.path.exists(rfi_core.DEFAULT_TEMPLATE):
    st.error("The built-in RFI form (templates/rfi_form.pdf) is missing from the app. "
             "Add it back, or upload an RFI form above.")
    st.stop()


@st.cache_data(show_spinner=False)
def builtin_form(path, mtime):
    """Layout of the built-in form: the same for every session, so read it once."""
    return rfi_core.find_points_region(path), rfi_core.find_header_fields(path)


# keep files in a per-session temp folder
if "tmp" not in st.session_state:
    st.session_state.tmp = tempfile.mkdtemp(prefix="rfi_")
tmp = st.session_state.tmp


def save(upload, sub=""):
    folder = os.path.join(tmp, sub) if sub else tmp
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, os.path.basename(upload.name))
    with open(path, "wb") as f:
        f.write(upload.getvalue())
    return path


# re-extract only when the uploaded files change
key = tuple((d.name, d.size) for d in drawings) + ((rfi.name, rfi.size) if rfi else ("built-in",),)
if st.session_state.get("key") != key:
    with st.spinner("Reading the drawings…"):
        notes, warnings = [], []
        for k, d in enumerate(drawings):
            try:
                p = save(d, os.path.join("drawings", str(k)))
                found = rfi_core.extract_notes(p)
            except Exception as e:  # noqa: BLE001
                warnings.append(f"{d.name}: could not be read ({e}). The other files are used.")
                continue
            for n in found:
                n["dwg_index"] = k
            if not any(n["comment"] for n in found):
                warnings.append(f"{d.name}: no comment notes found in this drawing "
                                "(notes must be PDF comments / callouts, not flattened into the drawing).")
            notes.extend(found)
        try:
            if rfi is None:
                rfi_path = rfi_core.DEFAULT_TEMPLATE
                region, field_info = builtin_form(rfi_path, os.path.getmtime(rfi_path))
            else:
                rfi_path = save(rfi)
                region = rfi_core.find_points_region(rfi_path)
                try:
                    field_info = rfi_core.find_header_fields(rfi_path)
                except Exception:  # noqa: BLE001 - the details are optional
                    field_info = {}
        except Exception as e:  # noqa: BLE001
            st.error(f"Could not read the RFI form: {e}  \n"
                     "Please upload the original digital RFI PDF (page 1 must hold the "
                     "description section), or remove it to use the built-in form.")
            st.stop()
    st.session_state.update(key=key, notes=notes, warnings=warnings, region=region,
                            field_info=field_info, rfi_path=rfi_path, builtin=rfi is None,
                            result=None, built_key=None)
    # reset widget state for the new set of notes
    for k in list(st.session_state.keys()):
        if k.startswith(("use_", "txt_", "ref_", "extra_", "del_", "fld_")):
            del st.session_state[k]

# every review note is used, whatever its colour. Title-block entries typed on the sheet
# (revision '00', 'IFC SUBMISSION') are not points and are left out.
builtin = st.session_state.get("builtin", True)
all_notes = st.session_state.notes
notes = sorted((n for n in all_notes if n["comment"]), key=lambda n: n.get("dwg_index", 0))
skipped = len(all_notes) - len(notes)
for w in st.session_state.warnings:
    st.warning(w, icon="⚠️")
_reg = st.session_state.get("region") or {}
if not builtin and _reg.get("mode") in ("append", "empty"):
    st.info(_reg["message"] + " Check the preview below before downloading.", icon="ℹ️")

stats_row = st.container()  # filled in once the points are known

# ------------------------------------------------------------------ RFI details
field_info = st.session_state.get("field_info") or {}


def _today_like(sample):
    """Today's date written the same way as the date already in the RFI."""
    m = re.fullmatch(r"\s*(\d{1,2})([-/.])(\d{1,2})\2(\d{2,4})\s*", sample or "")
    sep = m.group(2) if m else "-"
    year = "%Y" if not m or len(m.group(4)) == 4 else "%y"
    return datetime.date.today().strftime(f"%d{sep}%m{sep}{year}")


def _set_today():
    f = field_info.get("date")
    st.session_state["fld_date"] = _today_like(f["value"] if f else "")


# the built-in form is blank: start with today's date and the RFI number prefix
FIELD_DEFAULTS = {"date": _today_like(""), "ref": "RDS-CBD2-RFI-"} if builtin else {}


new_fields = {}
with st.container(border=True, key="detailscard"):
    st.markdown("**📋 RFI details**  \n<span style='color:#5B6675;font-size:.85rem'>"
                + ("Fill in the reference number and the subject. The date is today's."
                   if builtin else
                   "Read from the RFI form. Fields you leave as they are stay untouched.")
                + "</span>", unsafe_allow_html=True)

    def field_input(col, key, label, area=False):
        f = field_info.get(key)
        if not f:
            col.text_input(label, value="", disabled=True, key=f"fld_{key}_na",
                           placeholder="Not found in this RFI form")
            return
        if not f["readable"]:
            col.text_input(label, value="", disabled=True, key=f"fld_{key}_na",
                           placeholder="This RFI is a scan - the text cannot be changed")
            return
        st.session_state.setdefault(f"fld_{key}", f["value"] or FIELD_DEFAULTS.get(key, ""))
        if area:
            new_fields[key] = col.text_area(label, key=f"fld_{key}", height=68)
        else:
            new_fields[key] = col.text_input(label, key=f"fld_{key}")

    d1, d2, d3 = st.columns([3, 1, 4], vertical_alignment="bottom")
    field_input(d1, "date", "Submittal Date")
    d2.button("📅 Today", on_click=_set_today, width="stretch",
              disabled=not (field_info.get("date") and field_info["date"]["readable"]))
    field_input(d3, "ref", "Reference No.")
    field_input(st, "project", "Project")
    field_input(st, "subject", "Subject", area=True)
    intro = ""
    if _reg.get("mode") != "points":
        st.session_state.setdefault("fld_intro", rfi_core.DEFAULT_INTRO)
        intro = st.text_area("Opening line (written above point 1)", key="fld_intro", height=68)
changed_fields = {k: v for k, v in new_fields.items()
                  if " ".join(v.split()) != " ".join(field_info[k]["value"].split())}

# ------------------------------------------------------------------ review
step(2, "Check the points",
     "Every note becomes a point 1, 2, 3… in the RFI, in this order. "
     "Untick a note to leave it out; you can edit the text.")
add_ref = st.toggle('Add a "Ref: drawing no." line under each point', value=True)

def note_card(i, n, label):
    chips = [f'<span class="chip yellow">{label}</span>']
    sw = f'<span class="swatch" style="background:{n["colour"]}"></span>' if n["colour"] else ""
    chips.append(f'<span class="chip">{sw}{html.escape(str(n["drawing"]))}</span>')
    chips.append(f'<span class="chip">Page {n["page"]}</span>')
    if n["query_no"]:
        chips.append(f'<span class="chip query">Query {html.escape(str(n["query_no"]))}</span>')
    if n.get("author"):
        chips.append(f'<span class="chip">{html.escape(n["author"])}</span>')
    with st.container(border=True, key=f"notecard_{i}"):
        a, b = st.columns([1, 14], vertical_alignment="top")
        use = a.checkbox("Use", value=True, key=f"use_{i}")
        b.markdown(f'<div class="note-head">{"".join(chips)}</div>', unsafe_allow_html=True)
        txt = b.text_area("Text", n["text"], key=f"txt_{i}", height=90,
                          label_visibility="collapsed", disabled=not use)
        ref = b.text_input("Ref", n["ref"], key=f"ref_{i}", disabled=not use)
        if use and txt.strip():
            return txt.strip() + (f"\nRef: {ref.strip()}" if add_ref and ref.strip() else "")
    return None


points = []
comments = list(enumerate(notes))
multi = len({n.get("dwg_index", 0) for n in notes}) > 1
last_dwg = None
for k, (i, n) in enumerate(comments):
    if multi and n.get("dwg_index") != last_dwg:
        st.markdown(f'<div class="dwg-head">🗺️ {html.escape(n["drawing"])}</div>',
                    unsafe_allow_html=True)
        last_dwg = n.get("dwg_index")
    p = note_card(i, n, f"Note {k + 1}")
    if p:
        points.append(p)

if not notes:
    st.warning("No comment notes were found in the drawing(s). You can still type points below.")
if skipped:
    st.caption(f"{skipped} title-block entr{'y' if skipped == 1 else 'ies'} typed on the "
               "drawing(s), such as the revision number or “IFC SUBMISSION”, "
               "are not review notes and were left out.")

# ---- extra points: user can add as many as needed
st.session_state.setdefault("extra_ids", [])
st.session_state.setdefault("extra_next", 0)


def add_extra():
    st.session_state.extra_ids.append(st.session_state.extra_next)
    st.session_state.extra_next += 1


def remove_extra(eid):
    st.session_state.extra_ids.remove(eid)
    st.session_state.pop(f"extra_{eid}", None)


n_extra = 0
for j, eid in enumerate(st.session_state.extra_ids):
    with st.container(border=True, key=f"extracard_{eid}"):
        a, b, c = st.columns([1, 13, 1], vertical_alignment="top")
        a.markdown(f'<span class="chip extra">Extra {j + 1}</span>', unsafe_allow_html=True)
        txt = b.text_area("Extra point", key=f"extra_{eid}", height=80,
                          placeholder="Type your point here…", label_visibility="collapsed")
        c.button("🗑", key=f"del_{eid}", help="Remove this point",
                 on_click=remove_extra, args=(eid,))
        if txt.strip():
            points.append(txt.strip())
            n_extra += 1

b1, _ = st.columns([2, 8])
b1.button("➕ Add extra point", on_click=add_extra, width="stretch")

# ------------------------------------------------------------------ sidebar: live preview
with st.sidebar:
    st.markdown("### 📋 RFI points preview")
    st.caption("This is what will be written into the RFI, updated as you edit.")
    if points:
        for k, p in enumerate(points, 1):
            body = html.escape(p).replace("\n", "<br>")
            cls = "pv x" if k > len(points) - n_extra else "pv"
            st.markdown(
                f'<div class="{cls}"><span class="pv-n">{k}.</span><div>{body}</div></div>',
                unsafe_allow_html=True)
        words = sum(len(p.split()) for p in points)
        st.caption(f"{len(points)} point(s) · {words} words")
    else:
        st.info("No points selected yet.")
    st.divider()
    st.markdown("**Files loaded**")
    for d in drawings:
        st.markdown(f"🗺️ {html.escape(d.name)}")
    st.markdown(f"📋 {html.escape(rfi.name)}" if rfi else "📋 Built-in RFI form")
    st.divider()
    st.button("↺ Start over", width="stretch", on_click=start_over)

# ------------------------------------------------------------------ build (automatic)
s1, s2, s3, s4 = stats_row.columns(4)
stat(s1, len(drawings), "Drawings", 1)
stat(s2, len(comments), "Notes found", 2)
stat(s3, n_extra, "Extra points", 3)
stat(s4, len(points), "Points in RFI", 4)

step(3, "Your RFI is ready", "Created automatically. It keeps updating as you change, add or remove points")

if not points:
    st.info("Tick a note or add an extra point to build the RFI.")
    st.stop()

rfi_path = st.session_state.rfi_path
build_key = (rfi_path, tuple(points), tuple(sorted(changed_fields.items())), intro)
if st.session_state.get("built_key") != build_key:
    ref_now = new_fields.get("ref", "") if builtin else changed_fields.get("ref", "")
    new_ref = re.sub(r'[\\/:*?"<>|]+', "-", ref_now).strip(" .-")
    stem = os.path.splitext(os.path.basename(rfi_path))[0].rstrip("_")
    out_name = f"{new_ref}.pdf" if new_ref else ("RFI.pdf" if builtin else f"{stem}_updated.pdf")
    out = os.path.join(tmp, "out", out_name)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    try:
        info = rfi_core.build_rfi(rfi_path, points, out, region=st.session_state.get("region"),
                                  fields=changed_fields, field_info=field_info, intro=intro)
        pngs = rfi_core.render_pages(out, scale=1.6)
        with open(out, "rb") as f:
            st.session_state.result = (out_name, f.read(), pngs, info)
    except Exception as e:  # noqa: BLE001
        st.error(f"The RFI could not be written: {e}")
        st.stop()
    st.session_state.built_key = build_key

name, data, result_pngs, info = st.session_state.result
n = len(points)
pages = info.get("pages", 1)
if info["overflow"]:
    cls, big, small = "bad", "🚫 The points do not fit in this RFI form", \
        "This form could not be extended. Please shorten or remove some points, " \
        "or use the built-in form. The download below is incomplete."
elif info.get("grown"):
    cls, big, small = "", f"✅ {n} point(s) ready in the RFI", \
        "The description box was made bigger to hold every point" \
        + (f"; the RFI now has {pages} pages." if pages > 1 else ".")
elif info["font_size"] < info["region"]["font_size"]:
    cls, big, small = "warn", f"✅ {n} point(s) ready, font reduced to {info['font_size']}pt", \
        "The text was made smaller so that every point fits."
else:
    cls, big, small = "", f"✅ {n} point(s) ready in the RFI", \
        "Every ticked note and extra point is in the document below."
if builtin:
    todo = []
    if not re.search(r"\d", new_fields.get("ref", "")):
        todo.append("the RFI number in Reference No.")
    if not new_fields.get("subject", "").strip():
        todo.append("the Subject")
    if todo:
        st.warning("Still to fill in under RFI details: " + " and ".join(todo) + ".", icon="✏️")
st.markdown(f'<div class="ready {cls}"><div class="big">{big}</div>'
            f'<div class="small">{html.escape(name)}</div><div class="small">{small}</div></div>',
            unsafe_allow_html=True)
st.download_button(f"⬇ Download RFI ({n} points)", data, file_name=name,
                   mime="application/pdf", type="primary")

for k, png in enumerate(result_pngs, 1):
    st.image(png, caption=f"Page {k} of {len(result_pngs)}" if len(result_pngs) > 1 else None,
             width="stretch")
