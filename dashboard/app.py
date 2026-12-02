"""Pick-rate diagnostic dashboard (Streamlit). Local only: no deployment until the release
checklist in PLAN.md is done.

    streamlit run dashboard/app.py          # from the repo root

Pages live in views.py (one function each). They read the export in results/ (or the
synthetic results_sample/ when results/ is empty; those pages then say SAMPLE DATA) and the
committed triage tables in triage/out_final/ (diag_data.py). They show committed numbers
and simple arithmetic on them; interpretation lives in SPIROMETRY.md, TRIAGE.md and the
notebooks.
"""
import streamlit as st

import data
import views

st.set_page_config(page_title="Spirometry: pick-rate diagnostics", layout="wide")
D = data.load()
pages = [st.Page(f, title=t, url_path=u, default=(i == 0))
         for i, (f, t, u) in enumerate(views.PAGES)
         if not (u == "anticipation" and "anticipation" not in D)]
st.sidebar.caption(f"Data: `{D['folder'].name}/`" + (" (sample)" if D["is_sample"] else "")
                   + " and `triage/out_final/`")
st.navigation(pages).run()
