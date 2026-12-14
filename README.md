# RFI-Note-Transfer
RFI Note Transfer reads marked-up PDF drawings, finds the notes reviewers left on them (in any colour), and creates an RDS RFI (RDS-CBD2-RFI-xxxx style) with each note as its own numbered point. This replaces copying comments by hand. It's built with Python and Streamlit and uses pypdf, pypdfium2 and reportlab, so it doesn't need PyMuPDF.

## Run locally

```bash
python -m venv venv
venv\Scripts\activate        # Windows  (source venv/bin/activate on macOS/Linux)
pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

Upload the marked-up drawing PDF(s) and the app produces the RFI PDF. No RFI file has to be uploaded: the blank form is `templates/rfi_form.pdf`, which must be kept in the repository. When the points are longer than the description box, the box is made taller and the sections under it move down, on to a second page when the sheet is full.

Title-block text typed on a drawing (revision "00", "IFC SUBMISSION") is not treated as a note.
