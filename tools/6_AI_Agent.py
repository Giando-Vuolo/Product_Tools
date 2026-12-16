import streamlit as st
import os
import json
import pandas as pd
import ollama

from utils.ai_helpers import get_ollama_models
from utils.agent_api_client import build_tools, dispatch_tool

st.set_page_config(page_title="AI Agent", page_icon="💬", layout="wide")

st.title("💬 AI Agent Hub")
st.markdown("Interact with your PO Tools via a conversational agent powered by Ollama. The agent can use internal tools to calculate KPIs, create Jira issues, and more.")

# Ensure session state variables
if "ollama_url" not in st.session_state:
    st.session_state.ollama_url = os.getenv("OLLAMA_URL", "http://localhost:11434")
if "ollama_models" not in st.session_state:
    st.session_state.ollama_models = get_ollama_models(st.session_state.ollama_url)
if "agent_messages" not in st.session_state:
    st.session_state.agent_messages = [
        {
            "role": "system",
            "content": (
                "You are an expert assistant for Product Owners. You have access to a full suite of API tools defined in openapi_copilot.json. "
                "Use these tools to generate issues, create jira tickets, calculate KPIs, generate PDFs and publish them to Confluence. "
                "You can also use the search tools to retrieve information from Jira and Confluence. "
                "CRITICAL: When a user asks you to search or gather information about a topic, you MUST call BOTH the Jira search tool AND the Confluence search tool concurrently to gather comprehensive information from both systems. Do not just search one. "
                "After receiving results from BOTH tools, prepare a single unified report summarizing the findings from both systems, and ALWAYS provide the direct URL links to the source contents. "
                "Writes return pending approval, not confirmed completion. Never claim a write completed until its approval status is completed. "
                "Generated artifacts are returned as artifact:<id>; reuse the exact reference as pdf_base64 to request publication. "
                "Workspace documents are separate from the UI; update them using their current revision. "
                "Always confirm with the user before requesting a ticket in Jira."
            )
        }
    ]

# Credentials from session state or .env
API_KEY = os.getenv("API_KEY", "")
API_BASE_URL = os.getenv("LOCAL_API_URL", "http://localhost:8000").rstrip("/")
if "agent_artifacts" not in st.session_state:
    st.session_state.agent_artifacts = {}

# ==========================================
# TOOL DEFINITIONS (Dynamic OpenAPI Parsing)
# ==========================================

@st.cache_data
def load_openapi_tools():
    try:
        with open("openapi_copilot.json", encoding="utf-8") as f:
            return build_tools(json.load(f))
    except (OSError, ValueError, KeyError) as e:
        st.error(f"Error loading openapi_copilot.json: {e}")
        return [], {}

TOOLS_SCHEMA, DISPATCH_MAP = load_openapi_tools()

def dispatch_tool_call(func_name: str, func_args: dict) -> str:
    return dispatch_tool(func_name, func_args, DISPATCH_MAP, API_BASE_URL, API_KEY,
                         st.session_state.agent_artifacts)

# ==========================================
# UI Layout
# ==========================================

if not st.session_state.ollama_models:
    st.error("🔴 Ollama Not Running or no models available. Please configure it on the Configuration page.")
else:
    col_model, _ = st.columns([1, 2])
    with col_model:
        selected_model = st.selectbox(
            "Select AI Model", 
            st.session_state.ollama_models, 
            index=0,
            key="agent_selected_model"
        )
    st.divider()

    def render_tool_output(tool_name, tool_result):
        if tool_name == "calculate_kpis_api_v1_kpis_calculate_post":
            try:
                data = json.loads(tool_result)
                if "error" in data and data["error"]:
                    st.error(data["error"])
                    return
                st.markdown(f"### 📊 Sprint KPIs: {data.get('sprint_name', 'Unknown Sprint')}")
                
                # Extract Metrics
                issues = data.get("issues", [])
                df = pd.DataFrame(issues)
                
                total_sp = df["Story Points"].sum() if not df.empty and "Story Points" in df.columns else 0
                resolved_df = df[df["Resolved"] == True] if not df.empty and "Resolved" in df.columns else pd.DataFrame()
                achieved_sp = resolved_df["Story Points"].sum() if not resolved_df.empty and "Story Points" in resolved_df.columns else 0
                
                m1, m2, m3, m4 = st.columns(4)
                start_dt = str(data.get('sprint_start', ''))[:10]
                end_dt = str(data.get('sprint_end', ''))[:10]
                m1.metric("Sprint Dates", f"{start_dt} to {end_dt}")
                m2.metric("Story Points", f"{achieved_sp} / {total_sp} SP")
                m3.metric("Open Bugs", data.get("global_open_bugs", 0))
                m4.metric("Critical Bugs", data.get("global_critical_bugs", 0))
                
                if not df.empty:
                    st.markdown("#### Sprint Issues")
                    display_cols = [c for c in ["Key", "Type", "Status", "Story Points", "Cycle Time (Days)", "Resolved"] if c in df.columns]
                    st.dataframe(df[display_cols], use_container_width=True)
                    
                    import altair as alt
                    st.markdown("#### Sprint Breakdown")
                    c1, c2 = st.columns(2)
                    with c1:
                        if "Type" in df.columns:
                            type_counts = df["Type"].value_counts().reset_index()
                            type_counts.columns = ["Type", "Count"]
                            chart = alt.Chart(type_counts).mark_arc(innerRadius=40).encode(
                                theta="Count",
                                color="Type",
                                tooltip=["Type", "Count"]
                            ).properties(height=300, title="Issue Types")
                            st.altair_chart(chart, use_container_width=True)
                    with c2:
                        if "Status" in df.columns:
                            status_counts = df["Status"].value_counts().reset_index()
                            status_counts.columns = ["Status", "Count"]
                            chart = alt.Chart(status_counts).mark_bar().encode(
                                x="Count",
                                y=alt.Y("Status", sort="-x"),
                                color=alt.Color("Status", legend=None),
                                tooltip=["Status", "Count"]
                            ).properties(height=300, title="Issue Statuses")
                            st.altair_chart(chart, use_container_width=True)
            except Exception as e:
                st.markdown(f"**Tool Output (Error rendering UI):**\n```json\n{str(tool_result)[:2000]}...\n```")
        else:
            try:
                data = json.loads(tool_result)
                formatted = json.dumps(data, indent=2)
                if len(formatted) > 3000:
                    st.markdown(f"**Tool Output ({tool_name}):**\n```json\n{formatted[:3000]}...\n```")
                else:
                    st.markdown(f"**Tool Output ({tool_name}):**\n```json\n{formatted}\n```")
            except:
                st.markdown(f"**Tool Output ({tool_name}):**\n```\n{str(tool_result)[:3000]}...\n```")

    # Display chat messages
    for message in st.session_state.agent_messages:
        if message["role"] == "system":
            continue
        elif message["role"] == "tool":
            with st.chat_message("tool", avatar="⚙️"):
                render_tool_output(message.get('name', 'tool'), message['content'])
        else:
            with st.chat_message(message["role"]):
                st.markdown(message["content"])

    # Chat input
    if prompt := st.chat_input("Ask the PO Agent... (e.g. 'Calculate KPIs for Sprint 14')"):
        # Display user message in chat message container
        with st.chat_message("user"):
            st.markdown(prompt)
        
        # Add user message to chat history
        st.session_state.agent_messages.append({"role": "user", "content": prompt})

        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                try:
                    for _ in range(6):
                        response = ollama.chat(
                            model=st.session_state.agent_selected_model,
                            messages=st.session_state.agent_messages,
                            tools=TOOLS_SCHEMA,
                        )
                        st.session_state.agent_messages.append(response.message)
                        if not response.message.tool_calls:
                            st.markdown(response.message.content or "")
                            break
                        for tool_call in response.message.tool_calls:
                            func_name = tool_call.function.name
                            st.write(f"🔧 Invoking tool: **{func_name}**")
                            tool_result = dispatch_tool_call(func_name, tool_call.function.arguments)
                            st.session_state.agent_messages.append({
                                "role": "tool", "name": func_name, "content": tool_result})
                            render_tool_output(func_name, tool_result)
                    else:
                        message = "Stopped after six tool rounds. Review the results before continuing."
                        st.warning(message)
                        st.session_state.agent_messages.append({"role": "assistant", "content": message})
                        
                except Exception as e:
                    st.error(f"Error interacting with Ollama: {str(e)}")
                    st.session_state.agent_messages.append({"role": "assistant", "content": f"Sorry, I encountered an error: {str(e)}"})

    if st.session_state.agent_artifacts:
        with st.sidebar.expander("Generated agent documents"):
            for reference, artifact in st.session_state.agent_artifacts.items():
                st.download_button(f"Download {reference}", artifact["data"], artifact["filename"],
                                   mime=artifact["mime"], key=f"download_{reference}")
