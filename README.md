# RFI-Note-Transfer
RFI Note Transfer reads marked-up PDF drawings, finds the yellow notes reviewers left on them, and writes each note into its own numbered point on an RDS RFI form (RDS-CBD2-RFI-xxxx style). This replaces copying comments by hand. It's built with Python and Streamlit and uses pypdf, pypdfium2 and reportlab, so it doesn't need PyMuPDF.

## Run locally

```bash
python -m venv venv
venv\Scripts\activate        # Windows  (source venv/bin/activate on macOS/Linux)
pip install -r requirements.txt
python -m streamlit run streamlit_app.py
```

Upload the marked-up drawing PDF(s) and the blank RFI form, and the app produces the filled RFI PDF.
