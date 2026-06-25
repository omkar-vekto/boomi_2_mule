"""
Dell Boomi → Mule 4 Accelerator — Streamlit Web UI

Thin HTTP client: uploads Boomi ZIP to the Dell Boomi → Mule 4 backend, polls for progress,
displays live phase/model telemetry, and downloads the generated MuleSoft project.

Usage:
    pip install streamlit requests
    streamlit run client_app.py
"""

import io
import time
from pathlib import Path

import requests
import streamlit as st

# ── Page config ───────────────────────────────────────────────────────────────
st.set_page_config(
    page_title="Dell Boomi → Mule 4",
    page_icon="⚡",
    layout="wide",
    menu_items={"Get help": None, "Report a Bug": None, "About": None},
)

st.markdown("""
<style>
.stDeployButton {display: none;}
#MainMenu {visibility: hidden;}
footer {visibility: hidden;}
.metric-box {
    background: #1e2130;
    border-radius: 8px;
    padding: 12px 16px;
    text-align: center;
}
.phase-badge {
    display: inline-block;
    padding: 2px 10px;
    border-radius: 12px;
    font-size: 12px;
    font-weight: 600;
    margin: 2px;
}
</style>
""", unsafe_allow_html=True)

# ── Header ────────────────────────────────────────────────────────────────────
col_logo, col_title = st.columns([1, 9])
with col_logo:
    st.markdown("## ⚡")
with col_title:
    st.markdown("## Dell Boomi → Mule 4 — Boomi → MuleSoft Migration Accelerator")
    st.caption("Composable AI-powered integration migration · Deterministic-first · Multi-LLM routing")

st.divider()

# ── Session state defaults ────────────────────────────────────────────────────
for key, default in [
    ("request_id", None),
    ("result_zip_bytes", None),
    ("result_filename", None),
    ("last_status", None),
    ("backend_url", "http://localhost:9000"),
    ("api_key", ""),
]:
    if key not in st.session_state:
        st.session_state[key] = default

# ── Sidebar — backend + settings ──────────────────────────────────────────────
with st.sidebar:
    st.header("⚙️ Backend")
    backend_url = st.text_input(
        "Backend URL",
        value=st.session_state["backend_url"],
        help="URL of the Dell Boomi → Mule 4 backend server",
    )
    st.session_state["backend_url"] = backend_url.rstrip("/")

    api_key = st.text_input(
        "API Key (optional)",
        value=st.session_state["api_key"],
        type="password",
        help="Bearer token (leave empty if server has no auth)",
    )
    st.session_state["api_key"] = api_key

    if st.button("🔗 Test connection", use_container_width=True):
        try:
            r = requests.get(f"{backend_url}/health", timeout=5)
            if r.ok:
                h = r.json()
                st.success(
                    f"✅ Connected · {h.get('running',0)} running · "
                    f"{h.get('slots_free',0)} slots free"
                )
            else:
                st.error(f"Backend returned HTTP {r.status_code}")
        except Exception as e:
            st.error(f"Cannot reach backend: {e}")

    st.divider()
    st.header("🔬 Migration options")
    project_name_override = st.text_input(
        "Project name (optional)",
        placeholder="my-order-api",
        help="Leave blank to derive from filename",
    )
    poll_interval = st.slider("Poll interval (s)", 3, 15, 5)

    st.divider()
    st.markdown("""
**LLM policy (Stage 1 — Gemini only)**

| Agent | LLM |
|---|---|
| Planner / Design / Validator | ✳️ No LLM |
| Generator (DW, flows, Groovy) | Gemini Flash |
| Fixer (validation repair) | Gemini Flash |
| RAML / MUnit / POM | ✳️ Deterministic |
""")


def _auth_headers() -> dict:
    hdrs = {}
    if st.session_state.get("api_key"):
        hdrs["Authorization"] = f"Bearer {st.session_state['api_key']}"
    return hdrs


# ── Main panel ────────────────────────────────────────────────────────────────
left, right = st.columns([3, 2])

with left:
    st.subheader("📦 Upload Boomi export")
    uploaded = st.file_uploader(
        "Drop your Boomi process export ZIP here",
        type=["zip"],
        help="Export from Boomi AtomSphere: Build → Export Packaged Component",
    )

    if uploaded:
        st.success(f"📁 **{uploaded.name}** · {uploaded.size / 1024:.0f} KB")

        if st.button("🚀 Start Migration", type="primary", use_container_width=True,
                     disabled=st.session_state.request_id is not None):
            # Reset previous run
            st.session_state.result_zip_bytes = None
            st.session_state.result_filename = None
            st.session_state.last_status = None
            st.session_state.request_id = None

            with st.spinner("Uploading to backend…"):
                try:
                    files = {"file": (uploaded.name, uploaded.getvalue())}
                    data = {"source_type": "boomi"}
                    if project_name_override:
                        data["project_name"] = project_name_override
                    resp = requests.post(
                        f"{backend_url}/convert",
                        files=files,
                        data=data,
                        headers=_auth_headers(),
                        timeout=60,
                    )
                    resp.raise_for_status()
                    submit = resp.json()
                except Exception as e:
                    st.error(f"Upload failed: {e}")
                    st.stop()

            request_id = submit.get("request_id")
            if not request_id:
                st.error(f"Backend did not return a request_id: {submit}")
                st.stop()

            st.session_state.request_id = request_id
            st.info(f"🆔 Request ID: `{request_id}`")

            # ── Poll loop ──────────────────────────────────────────────────────
            progress_bar = st.progress(0, text="Migration in progress…")
            status_ph = st.empty()
            phase_ph  = st.empty()
            terminal  = {"completed", "failed", "error"}
            start     = time.time()
            final_status = None

            while True:
                try:
                    sr = requests.get(
                        f"{backend_url}/status/{request_id}",
                        headers=_auth_headers(),
                        timeout=30,
                    )
                    sr.raise_for_status()
                    status_json = sr.json()
                except Exception as e:
                    status_ph.warning(f"Status check error: {e} — retrying")
                    time.sleep(poll_interval)
                    continue

                current = (status_json.get("status") or "").lower()
                pct_str = status_json.get("progress", "0%")
                message = status_json.get("message", "")

                try:
                    pct = int(pct_str.rstrip("%"))
                except Exception:
                    pct = 0

                elapsed = int(time.time() - start)
                progress_bar.progress(
                    max(pct, 3),
                    text=f"[{current.upper()}] {pct_str} · {message} · {elapsed}s elapsed",
                )

                # Show phase breakdown if available
                phases = status_json.get("phases", [])
                if phases:
                    phase_html = " ".join(
                        f'<span class="phase-badge" style="background:{"#1a5c38" if p.get("done") else "#2c3e50"};">'
                        f'{"✅" if p.get("done") else "⏳"} {p["name"]}</span>'
                        for p in phases
                    )
                    phase_ph.markdown(phase_html, unsafe_allow_html=True)

                st.session_state.last_status = status_json

                if current in terminal:
                    final_status = current
                    break

                time.sleep(poll_interval)

            # ── Download result ────────────────────────────────────────────────
            if final_status == "completed":
                progress_bar.progress(100, text="Downloading result…")
                try:
                    dr = requests.get(
                        f"{backend_url}/download/{request_id}",
                        headers=_auth_headers(),
                        timeout=120,
                        stream=True,
                    )
                    dr.raise_for_status()
                    cd = dr.headers.get("Content-Disposition", "")
                    filename = (
                        cd.split("filename=")[-1].strip('\"; ')
                        if "filename=" in cd
                        else f"{Path(uploaded.name).stem}-mule4.zip"
                    )
                    buf = io.BytesIO()
                    for chunk in dr.iter_content(chunk_size=8192):
                        buf.write(chunk)
                    buf.seek(0)
                    st.session_state.result_zip_bytes = buf.getvalue()
                    st.session_state.result_filename = filename
                    progress_bar.progress(100, text="✅ Migration complete!")
                except Exception as e:
                    st.error(f"Download failed: {e}")
            else:
                progress_bar.progress(100, text=f"❌ Migration {final_status}")
                st.error(f"Migration {final_status}: {status_json.get('message', 'Unknown error')}")

            st.session_state.request_id = None
            st.rerun()

with right:
    st.subheader("📖 How it works")
    st.markdown("""
**Dell Boomi → Mule 4 pipeline — 7 phases**

1. **Analysis** — Parse Boomi XML, score complexity
2. **Design** — API-led architecture (deterministic)
3. **Mapping** — DataWeave generation (Gemini Flash)
4. **Contract** — RAML 1.0 generation (deterministic)
5. **Develop** — Mule 4 flow XML generation
6. **Test** — MUnit test scaffolding
7. **Deploy** — POM + config packaging

**Deterministic-first** — ~60% of outputs use
zero LLM calls: simple flows (Jinja2 templates),
simple field maps (pattern matching), POM generation
(connector registry), RAML structure.

**Per-task LLM routing** minimises token spend
by matching each task to the cheapest capable model.
""")

# ── Results panel ─────────────────────────────────────────────────────────────
if st.session_state.result_zip_bytes and st.session_state.result_filename:
    st.divider()
    st.success("🎉 Migration complete — ready to download!")

    status_info  = st.session_state.last_status or {}
    stats        = status_info.get("stats", {})
    llm_stats    = status_info.get("token_usage", {})
    model_usage  = status_info.get("model_usage", {})
    total_files  = status_info.get("total_files", 0)

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Files generated", total_files)
    m2.metric("Flows", stats.get("flowsGenerated", stats.get("flows_generated", "—")))
    m3.metric("Deterministic", stats.get("deterministicRatio", stats.get("deterministic_ratio", "—")))
    m4.metric("LLM calls", llm_stats.get("call_count", "—"))
    m5.metric("Tokens used", llm_stats.get("total_tokens", "—"))

    if model_usage:
        st.markdown("**Model breakdown**")
        cols = st.columns(len(model_usage))
        for i, (model, usage) in enumerate(model_usage.items()):
            cols[i].metric(model, f"{usage.get('calls', 0)} calls · {usage.get('tokens', 0)} tok")

    st.download_button(
        label="⬇️ Download MuleSoft project (.zip)",
        data=st.session_state.result_zip_bytes,
        file_name=st.session_state.result_filename,
        mime="application/zip",
        type="primary",
        use_container_width=True,
    )

    with st.expander("🔍 Full job details", expanded=False):
        st.json(status_info)

    if st.button("🔄 Start another migration", use_container_width=True):
        st.session_state.result_zip_bytes = None
        st.session_state.result_filename  = None
        st.session_state.last_status      = None
        st.rerun()

elif st.session_state.last_status and \
        st.session_state.last_status.get("status", "").lower() in ("failed", "error"):
    st.divider()
    st.error(f"Migration failed: {st.session_state.last_status.get('message', 'Unknown')}")
    with st.expander("Error details"):
        st.json(st.session_state.last_status)
    if st.button("🔄 Try again"):
        st.session_state.last_status = None
        st.rerun()
