"""Interface for reviewing agent write requests."""
import asyncio
import base64
import hashlib
import logging
import os
import sqlite3

import streamlit as st

from utils import agent_approvals
from utils.access import agent_approval_password_configured, check_access_password


def _unlock_approvals():
    password = os.getenv("AGENT_APPROVAL_PASSWORD", "")
    if not agent_approval_password_configured(
        password, os.getenv("API_KEY", ""), os.getenv("REMOTE_ACCESS_PASSWORD", "")
    ):
        st.session_state.pop("agent_approvals_unlocked", None)
        st.warning("Set a distinct AGENT_APPROVAL_PASSWORD of at least 32 characters in .env to enable approvals.")
        return False

    fingerprint = hashlib.sha256(password.encode("utf-8")).hexdigest()
    if st.session_state.get("agent_approvals_unlocked") == fingerprint:
        return True

    with st.form("agent_approval_unlock", clear_on_submit=True):
        provided = st.text_input("Approval password", type="password")
        submitted = st.form_submit_button("Unlock approvals")
    if submitted:
        if check_access_password(provided, password):
            st.session_state.agent_approvals_unlocked = fingerprint
            st.rerun()
        else:
            st.error("Incorrect approval password.")
    return False


def render_agent_approvals(is_remote):
    st.markdown("##### Agent write approvals")
    if is_remote:
        st.info("Requests identified as remote cannot access agent write approvals.")
        return
    if not _unlock_approvals():
        return
    st.caption("Review the complete request before approving. Approved requests execute once; "
               "pending requests expire after 30 minutes. Keep the approval password private.")
    feedback = st.session_state.pop("agent_approval_feedback", None)
    if feedback:
        (st.success if feedback[0] else st.error)(feedback[1])
    try:
        pending_approvals = agent_approvals.pending()
    except (OSError, sqlite3.Error) as exc:
        st.error(f"Cannot load agent approvals: {exc}")
        return
    if not pending_approvals:
        st.info("No pending agent write requests.")
    for approval in pending_approvals:
        with st.expander(f"{approval['action']} · {approval['id']}"):
            payload = approval["payload"]
            request = dict(payload["request"])
            document = request.pop("pdf_base64", None)
            st.write("Target server:", payload["target"])
            if approval["action"] == "publish_release_notes":
                st.write("Target: Release history page 201544094")
            st.json(request, expanded=True)
            if document is not None:
                pdf = base64.b64decode(document, validate=True)
                st.write(f"PDF size: {len(pdf)} bytes · SHA-256: {hashlib.sha256(pdf).hexdigest()}")
                st.download_button("Download PDF for review", pdf, file_name="agent-request.pdf",
                                   mime="application/pdf", key=f"approval_pdf_{approval['id']}")
            approve_col, reject_col = st.columns(2)
            if approve_col.button("Approve and execute", key=f"approve_{approval['id']}"):
                claimed = agent_approvals.claim(approval["id"])
                if claimed is None:
                    st.session_state.agent_approval_feedback = (False, "This request is no longer pending.")
                else:
                    try:
                        from api import execute_approved_action
                        result = asyncio.run(execute_approved_action(*claimed))
                        agent_approvals.finish(approval["id"], result=result)
                        st.session_state.agent_approval_feedback = (True, "Request completed.")
                    except Exception:
                        logging.getLogger("po_tools.api").exception("Approved request %s failed", approval["id"])
                        agent_approvals.finish(approval["id"], error="Execution failed; check server logs before retrying.")
                        st.session_state.agent_approval_feedback = (
                            False, "Execution failed. Check server logs before retrying; the external operation may have completed.")
                st.rerun()
            if reject_col.button("Reject", key=f"reject_{approval['id']}"):
                if not agent_approvals.reject(approval["id"]):
                    st.session_state.agent_approval_feedback = (False, "This request is no longer pending.")
                else:
                    st.session_state.agent_approval_feedback = (True, "Request rejected.")
                st.rerun()
