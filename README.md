# RFI-Note-Transfer
RFI Note Transfer reads marked-up PDF drawings, finds the yellow notes reviewers left on them, and writes each note into its own numbered point on an RDS RFI form (RDS-CBD2-RFI-xxxx style). This replaces copying comments by hand. It's built with Python and Streamlit and uses pypdf, pypdfium2 and reportlab, so it doesn't need PyMuPDF.
