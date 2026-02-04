"""
InRule Cyber Premium Calculator - Streamlit Web UI

Run with: streamlit run app.py
"""

import logging
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from io import BytesIO
from pathlib import Path

# Ensure the script's own directory is on sys.path so local imports work
# (required for Windows embedded Python distributions)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pandas as pd
import streamlit as st

from inrule_client import InRuleClient, load_config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

st.set_page_config(
    page_title="InRule Cyber Premium Calculator",
    page_icon="\U0001f6e1\ufe0f",
    layout="wide",
)

# ---------------------------------------------------------------------------
# Load configuration
# ---------------------------------------------------------------------------


@st.cache_data
def get_config():
    return load_config()


config = get_config()

# ---------------------------------------------------------------------------
# Sidebar - Configuration
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Configuration")

    # API Settings (collapsed by default - secrets)
    with st.expander("API Settings"):
        api_url = st.text_input("API URL", value=config["api"]["url"])
        api_key = st.text_input(
            "API Key", value=config["api"].get("api_key", ""), type="password"
        )
        username = st.text_input("Username", value=config["api"].get("username", ""))
        password = st.text_input(
            "Password", value=config["api"].get("password", ""), type="password"
        )
        catalog_url = st.text_input(
            "Catalog URL", value=config["api"].get("catalog_url", "")
        )
        rule_app_name = st.text_input(
            "Rule App Name", value=config["api"].get("rule_app_name", "SnapUnderwriting")
        )

    st.subheader("Rating Parameters")

    limit_options = config.get("limit_options", ["500K", "1MM", "2MM", "3MM", "5MM"])
    default_limit = config["defaults"]["limit_group"]
    default_agg = config["defaults"]["agg_limit_group"]

    limit_group = st.selectbox(
        "Limit Group",
        limit_options,
        index=limit_options.index(default_limit) if default_limit in limit_options else 0,
    )
    agg_limit_group = st.selectbox(
        "Aggregate Limit Group",
        limit_options,
        index=limit_options.index(default_agg) if default_agg in limit_options else 0,
    )

    col1, col2 = st.columns(2)
    with col1:
        starting_revenue = st.number_input(
            "Starting Revenue ($)",
            value=config["defaults"]["starting_revenue"],
            min_value=0,
            step=1_000_000,
            format="%d",
        )
    with col2:
        ending_revenue = st.number_input(
            "Ending Revenue ($)",
            value=config["defaults"]["ending_revenue"],
            min_value=0,
            step=1_000_000,
            format="%d",
        )

    increment = st.number_input(
        "Revenue Increment ($)",
        value=config["defaults"]["increment"],
        min_value=1,
        step=1_000_000,
        format="%d",
    )

    max_workers = st.slider(
        "Parallel Workers",
        min_value=1,
        max_value=20,
        value=config.get("concurrency", {}).get("max_workers", 5),
        help="Number of concurrent API requests",
    )

    st.subheader("Business Classes")
    all_classes = config.get("business_classes", [])
    select_all = st.checkbox("Select All", value=True)
    if select_all:
        selected_classes = st.multiselect(
            "Business Classes", all_classes, default=all_classes
        )
    else:
        selected_classes = st.multiselect("Business Classes", all_classes)

# ---------------------------------------------------------------------------
# Main Area
# ---------------------------------------------------------------------------

st.title("InRule Cyber Premium Calculator")
st.markdown("Generate premium quotes across business classes and revenue ranges.")
st.divider()

# Summary of what will run
revenue_steps = list(range(int(starting_revenue), int(ending_revenue) + 1, int(increment)))
if revenue_steps and revenue_steps[-1] < ending_revenue:
    # Ensure the ending revenue is included if it doesn't fall on an increment boundary
    pass
total_requests = len(selected_classes) * len(revenue_steps)

col_a, col_b, col_c = st.columns(3)
col_a.metric("Business Classes", len(selected_classes))
col_b.metric("Revenue Steps", len(revenue_steps))
col_c.metric("Total API Calls", f"{total_requests:,}")

st.divider()

# Run button
if st.button("Run Premium Calculation", type="primary", use_container_width=True):
    # Validation
    if not selected_classes:
        st.error("Select at least one business class in the sidebar.")
        st.stop()
    if not api_key:
        st.error("Configure your API key in the sidebar under API Settings.")
        st.stop()
    if not revenue_steps:
        st.error("Revenue range produces no steps. Check starting/ending revenue and increment.")
        st.stop()

    # Build runtime config
    run_config = {
        "api": {
            "url": api_url,
            "api_key": api_key,
            "username": username,
            "password": password,
            "catalog_url": catalog_url,
            "rule_app_name": rule_app_name,
            "entity_name": config["api"].get("entity_name", "Submission"),
            "rule_set_name": config["api"].get("rule_set_name", "RS_Rater"),
            "timeout": config["api"].get("timeout", 30),
        },
        "retention_map": config["retention_map"],
    }

    client = InRuleClient(run_config)

    progress_bar = st.progress(0, text="Starting...")
    status_text = st.empty()
    completed = 0
    errors = []
    results = {}

    def _calc(bclass: str, rev: int):
        retention = client.get_retention_group(rev)
        premium = client.calculate_premium(
            bclass, rev, limit_group, agg_limit_group, retention
        )
        return bclass, rev, premium

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(_calc, bc, rev): (bc, rev)
            for bc in selected_classes
            for rev in revenue_steps
        }

        for future in as_completed(futures):
            bc, rev = futures[future]
            try:
                _, _, premium = future.result()
                results.setdefault(bc, {})[rev] = premium
            except Exception as exc:
                logger.warning("Error for %s @ %s: %s", bc, rev, exc)
                errors.append({"Business Class": bc, "Revenue": rev, "Error": str(exc)})
                results.setdefault(bc, {})[rev] = None

            completed += 1
            pct = completed / total_requests
            progress_bar.progress(
                pct, text=f"{completed:,}/{total_requests:,} -- {bc}"
            )

    client.close()
    progress_bar.progress(1.0, text="Done")

    # ---- Build results DataFrame ----
    df = pd.DataFrame.from_dict(results, orient="index")
    df = df.reindex(columns=sorted(df.columns))
    df.columns = [f"${c:,}" for c in df.columns]
    df.index.name = "Business Class"
    df = df.sort_index()

    succeeded = total_requests - len(errors)
    st.success(f"Complete: {succeeded:,} succeeded, {len(errors):,} failed out of {total_requests:,} total.")

    # ---- Display results table ----
    st.subheader("Results")
    st.dataframe(df, use_container_width=True, height=600)

    # ---- Downloads ----
    st.subheader("Download Results")
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    col_dl1, col_dl2 = st.columns(2)

    csv_data = df.to_csv()
    col_dl1.download_button(
        "Download CSV",
        data=csv_data,
        file_name=f"cyber_premiums_{timestamp}.csv",
        mime="text/csv",
        use_container_width=True,
    )

    excel_buf = BytesIO()
    with pd.ExcelWriter(excel_buf, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Premiums")
    col_dl2.download_button(
        "Download Excel",
        data=excel_buf.getvalue(),
        file_name=f"cyber_premiums_{timestamp}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
    )

    # ---- Auto-save to output directory ----
    from pathlib import Path

    output_dir = Path(__file__).parent / "output"
    output_dir.mkdir(exist_ok=True)
    csv_path = output_dir / f"cyber_premiums_{timestamp}.csv"
    df.to_csv(csv_path)
    st.caption(f"Results also saved to `{csv_path}`")

    # ---- Errors ----
    if errors:
        with st.expander(f"Errors ({len(errors)})"):
            st.dataframe(pd.DataFrame(errors), use_container_width=True)
