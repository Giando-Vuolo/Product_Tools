import streamlit as st
import pandas as pd
import os
import re
from xml.sax.saxutils import escape
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, landscape
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, KeepTogether, Image, Flowable
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.pdfgen import canvas
from reportlab.graphics.shapes import Drawing, Line, PolyLine

class SmartKeepTogether(Flowable):
    def __init__(self, flowables):
        super().__init__()
        if isinstance(flowables, Flowable):
            self.flowables = [flowables]
        else:
            self.flowables = list(flowables)
        self.has_been_deferred = False
        
    def wrap(self, availWidth, availHeight):
        current_height = 0
        max_width = 0
        self.child_heights = []
        for f in self.flowables:
            w, h = f.wrap(availWidth, max(0, availHeight - current_height))
            self.child_heights.append(h)
            current_height += h
            max_width = max(max_width, w)
        self.width = max_width
        self.height = current_height
        return self.width, self.height
        
    def drawOn(self, canvas, x, y, *args, **kwargs):
        current_y = y + self.height
        for f, h in zip(self.flowables, self.child_heights):
            current_y -= h
            f.drawOn(canvas, x, current_y, *args, **kwargs)
            
    def split(self, availWidth, availHeight):
        current_height = 0
        for f in self.flowables:
            _, h = f.wrap(availWidth, 99999)
            current_height += h
            
        if current_height <= availHeight:
            return self.flowables
            
        is_ls = (availWidth > 600)
        full_frame_height = 504 if is_ls else 648
        if availHeight >= 0.85 * full_frame_height:
            return self.flowables
            
        if not self.has_been_deferred:
            self.has_been_deferred = True
            return []
            
        return self.flowables



def hex_to_reportlab_color(hex_str, default="#3B82F6"):
    if not hex_str:
        return colors.HexColor(default)
    try:
        return colors.HexColor(hex_str)
    except Exception:
        return colors.HexColor(default)

# Simple Markdown to HTML formatter for ReportLab
def convert_markdown_to_pdf_rich_text(md_text):
    if not md_text:
        return ""
    html = md_text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    html = re.sub(r'\*\*(.*?)\*\*', r'<b>\1</b>', html)
    html = re.sub(r'\*(.*?)\*', r'<i>\1</i>', html)
    html = re.sub(r'^\*\s+(.*?)$', r'• \1', html, flags=re.MULTILINE)
    html = re.sub(r'^-\s+(.*?)$', r'• \1', html, flags=re.MULTILINE)
    html = html.replace("\n", "<br/>")
    return html

# Helper to separate bugs from other topics
def split_bugs_and_topics(df):
    if df is None or df.empty:
        return pd.DataFrame(), pd.DataFrame()
    if 'Type' not in df.columns:
        return df.copy(), pd.DataFrame()
    is_bug = df['Type'].astype(str).str.strip().str.lower() == 'bug'
    bugs_df = df[is_bug]
    topics_df = df[~is_bug]
    return topics_df, bugs_df

# Helper to extract only the numeric part of a version string (e.g., "1.3.0" from "v1.3.0")
def extract_numeric_version(v_val):
    if pd.isna(v_val):
        return ""
    v_str = str(v_val).strip()
    if not v_str:
        return ""
    if v_str.lower() in ["n/a", "none", "-", "nan", "general"]:
        return ""
    if "not release relevant" in v_str.lower() or v_str.upper() == "N.R.R.":
        return "N.R.R."
    matches = re.findall(r'\d+(?:[\.\-]\d+)*', v_str)
    if matches:
        return ", ".join(matches)
    return ""

# Helper to place items with selected team labels first, in the selected order.
def sort_items_by_label_priority(df, secondary_columns, selected_labels=None):
    if df is None or df.empty:
        return df

    if selected_labels is None:
        selected_labels = st.session_state.get("sprint_review_label_order", [])
    if not selected_labels:
        env_labels = os.getenv("TEAM_LABELS", "")
        if env_labels:
            selected_labels = [l.strip() for l in env_labels.split(",") if l.strip()]
        else:
            selected_labels = ["Frontend_Team", "Backend_Team", "Architecture_Team"]
        
    if "Labels" not in df.columns:
        return df.sort_values(secondary_columns, kind="stable")

    label_priorities = {label.strip().lower(): index for index, label in enumerate(selected_labels)}
    fallback_priority = len(label_priorities)

    def get_label_priority(labels):
        item_labels = [label.strip().lower() for label in re.split(r'[\s,]+', str(labels)) if label.strip()]
        return min((label_priorities[label] for label in item_labels if label in label_priorities), default=fallback_priority)

    df_copy = df.copy()
    df_copy["_label_sort_order"] = df_copy["Labels"].apply(get_label_priority)
    df_copy = df_copy.sort_values(by=["_label_sort_order"] + secondary_columns, kind="stable")
    return df_copy.drop(columns=["_label_sort_order"])

def get_team_label(labels, selected_labels=None):
    """Return the first selected team label assigned to an item."""
    if selected_labels is None:
        selected_labels = st.session_state.get("sprint_review_label_order", [])
    if not selected_labels:
        env_labels = os.getenv("TEAM_LABELS", "")
        if env_labels:
            selected_labels = [l.strip() for l in env_labels.split(",") if l.strip()]
        else:
            selected_labels = ["Frontend_Team", "Backend_Team", "Architecture_Team"]
    item_labels = {label.strip().lower() for label in re.split(r'[\s,]+', str(labels)) if label.strip()}
    return next((label for label in selected_labels if label.strip().lower() in item_labels), "-")

def get_custom_label(labels, target_labels):
    """Return the first matching custom label assigned to an item based on the target labels list."""
    if not target_labels:
        return "-"
    item_labels = {label.strip().lower() for label in re.split(r'[\s,]+', str(labels)) if label.strip()}
    return next((label for label in target_labels if label.strip().lower() in item_labels), "-")

# Helper to sort items by selected team label, then Type order (User Story -> Task -> Technical Task) and Epic
def sort_items_by_type_and_epic(df, selected_labels=None):
    if df is None or df.empty:
        return df
    if 'Type' not in df.columns:
        return sort_items_by_label_priority(df, ["Epic", "Key"], selected_labels)
        
    def get_sort_order(item_type):
        val = str(item_type).strip().lower()
        if "story" in val:
            return 1
        elif "bug" in val:
            return 4
        elif "technical" in val:
            return 3
        elif "task" in val:
            return 2
        else:
            return 3 # Default other types to Technical Task level
            
    df_copy = df.copy()
    df_copy['_type_sort_order'] = df_copy['Type'].apply(get_sort_order)
    df_copy = sort_items_by_label_priority(df_copy, ['Epic', '_type_sort_order', 'Key'], selected_labels)
    return df_copy.drop(columns=['_type_sort_order'])

# ---------------------------------------------------------
# 5. PDF Generation Custom Canvas & Background Callbacks (Header, Footer, Branding)
# ---------------------------------------------------------
def draw_background_landscape(canvas_obj, doc_obj, primary_color_hex=None):
    if primary_color_hex is None:
        primary_color_hex = st.session_state.primary_color
    primary_color = hex_to_reportlab_color(primary_color_hex)
    
    canvas_obj.saveState()
    width, height = doc_obj.pagesize
    
    # Subtle corporate background color fill
    canvas_obj.setFillColor(colors.HexColor("#F8FAFC"))
    canvas_obj.rect(0, 0, width, height, stroke=0, fill=1)
    
    # Solid vertical branding accent band on the far left edge
    canvas_obj.setFillColor(primary_color)
    canvas_obj.rect(0, 0, 8, height, stroke=0, fill=1)
    
    # Solid vertical branding accent band on the far right edge
    canvas_obj.setFillColor(primary_color)
    canvas_obj.rect(width - 8, 0, 8, height, stroke=0, fill=1)
    
    if doc_obj.page == 1:
        # Cover page background frame:
        # Top banner of primary color
        canvas_obj.setFillColor(primary_color)
        canvas_obj.rect(8, height - 20, width - 16, 20, stroke=0, fill=1)
        
        # Dark gray bottom bar for footer metadata
        canvas_obj.setFillColor(colors.HexColor("#E2E8F0"))
        canvas_obj.rect(8, 0, width - 16, 30, stroke=0, fill=1)
    else:
        # Content slide top header banner background
        canvas_obj.setFillColor(colors.white)
        canvas_obj.rect(54, height - 48, width - 108, 48, stroke=0, fill=1)
        
        canvas_obj.setStrokeColor(colors.HexColor("#E2E8F0"))
        canvas_obj.setLineWidth(1)
        canvas_obj.line(54, height - 48, width - 54, height - 48)
        
    canvas_obj.restoreState()

class NumberedCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        self._header_title = kwargs.pop("header_title", None)
        self._branding = kwargs.pop("branding", None)
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_page_decorations(num_pages)
            super().showPage()
        super().save()

    def draw_page_decorations(self, page_count):
        branding = self._branding if self._branding is not None else st.session_state
        primary_color_hex = branding.get("primary_color")
        primary_color = hex_to_reportlab_color(primary_color_hex)
        project_name = branding.get("project_name", "")
        logo_path = branding.get('sr_logo_temp_path') or branding.get('rn_logo_temp_path')
        
        self.saveState()
        
        # Get dynamic page dimensions
        width, height = self._pagesize
        is_landscape = width > height
        
        if is_landscape:
            # --- LANDSCAPE SLIDES SETUP ---
            if self._pageNumber == 1:
                # Page 1 is the starting cover page.
                self.restoreState()
                return
                
            right_margin = width - 54
            top_header_y = height - 28
            logo_y = height - 36
            logo_x = right_margin - 68
            
        else:
            # --- STANDARD PORTRAIT PORTRAIT SETUP ---
            if self._pageNumber == 1:
                self.restoreState()
                return
                
            right_margin = width - 54
            top_header_y = height - 42
            line_header_y = height - 52
            logo_y = height - 35
            logo_x = right_margin - 68
            
            # Horizontal branding separator line
            self.setStrokeColor(primary_color)
            self.setLineWidth(1)
            self.line(54, line_header_y, right_margin, line_header_y)
            
        # 2. Draw Header Content
        self.setFont("Helvetica-Bold", 9.5)
        self.setFillColor(primary_color)
        self.drawString(54, top_header_y, self._header_title or project_name.upper())
        
        self.setFont("Helvetica", 8.5)
        self.setFillColor(colors.HexColor("#64748B"))
        
        # Draw logo image in header if loaded
        if logo_path and os.path.exists(logo_path):
            try:
                self.drawImage(logo_path, logo_x, logo_y, width=68, height=22, mask='auto', preserveAspectRatio=True)
            except Exception:
                pass
                
        # 3. Draw Footer Content
        self.setStrokeColor(colors.HexColor("#CBD5E1"))
        self.setLineWidth(0.5)
        self.line(54, 50, right_margin, 50)
        
        self.setFont("Helvetica", 8.5)
        self.setFillColor(colors.HexColor("#94A3B8"))
        self.drawRightString(right_margin, 36, f"Page {self._pageNumber} of {page_count}")
        
        # Date in the footer on the left
        from datetime import datetime
        current_date = datetime.now().strftime("%d-%m-%Y")
        self.drawString(54, 36, f"Date: {current_date}")
        
        self.restoreState()

# Helper to build "Apartado de Demos" block (common to both PDFs if items are selected)
def build_demos_pdf_block(df, primary_color, styles, sub_section_style=None, is_landscape=False,
                          selected_labels=None, jira_server=None):
    demo_items = df[df["Demo"] == True] if "Demo" in df.columns else pd.DataFrame()
    demo_items = sort_items_by_label_priority(demo_items, ["Epic", "Key"], selected_labels)
    if demo_items.empty:
        return []
    block_elements = []
    # Custom styling
    # Let's adjust sizes for landscape presentation grade view
    font_size_header = 9 if is_landscape else 8
    font_size_body = 8.5 if is_landscape else 7.5
    padding_val = 4 if is_landscape else 3
    
    section_title_style = ParagraphStyle(
        'DemoSecTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=16 if is_landscape else 13,
        leading=20 if is_landscape else 16,
        textColor=primary_color,
        spaceBefore=18,
        spaceAfter=6
    )
    
    intro_style = ParagraphStyle(
        'DemoIntro',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=10 if is_landscape else 8.5,
        leading=14 if is_landscape else 12,
        textColor=colors.HexColor("#475569"),
        spaceAfter=10
    )
    
    cell_header_style = ParagraphStyle(
        'DemoCellHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=font_size_header,
        leading=font_size_header + 3,
        textColor=colors.white
    )
    
    cell_body_style = ParagraphStyle(
        'DemoCellBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=font_size_body,
        leading=font_size_body + 3,
        textColor=colors.HexColor("#1E293B")
    )
    
    cell_body_bold_style = ParagraphStyle(
        'DemoCellBodyBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=font_size_body,
        leading=font_size_body + 3,
        textColor=colors.HexColor("#1E293B")
    )
    
    if sub_section_style is not None:
        block_elements.append(Paragraph("Product Demos", sub_section_style))
    else:
        block_elements.append(Paragraph("Product Demos", section_title_style))
 
    block_elements.append(Paragraph(
        "The following live product demonstrations have been scheduled. The listed feature owners will present these deliverables:",
        intro_style
    ))
    
    # Table layout
    table_data = [[
        Paragraph("Key", cell_header_style),
        Paragraph("Summary", cell_header_style),
        Paragraph("Epic", cell_header_style),
        Paragraph("Presenter 👤", cell_header_style),
        Paragraph("Team", cell_header_style)
    ]]
    
    for _, row in demo_items.iterrows():
        presenter = str(row['Assignee']) if pd.notna(row['Assignee']) and str(row['Assignee']).strip() != "" else "Unassigned"
        table_data.append([
            get_jira_link_paragraph(row['Key'], cell_body_bold_style, jira_server),
            Paragraph(str(row['Summary']), cell_body_style),
            Paragraph(str(row['Epic']), cell_body_style),
            Paragraph(presenter, cell_body_bold_style),
            Paragraph(get_team_label(row.get('Labels', ''), selected_labels), cell_body_style)
        ])
        
    # Col Widths: Total = 504pt (Portrait) or 684pt (Landscape)
    if is_landscape:
        col_widths = [80, 214, 140, 160, 90]
    else:
        col_widths = [75, 139, 110, 110, 70]
        
    demo_table = Table(
        table_data,
        colWidths=col_widths
    )
    
    demo_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), primary_color),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), padding_val),
        ('BOTTOMPADDING', (0, 0), (-1, -1), padding_val),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.8 if is_landscape else 0.5, colors.HexColor("#E2E8F0") if is_landscape else colors.HexColor("#CBD5E1")),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
    ]))
    
    block_elements.append(demo_table)
    block_elements.append(Spacer(1, 15))
    
    return [SmartKeepTogether(block_elements)]

# Helper to build Target Release versions table block in PDFs (NEW requested table)
def build_next_releases_pdf_block(df, primary_color, styles, is_landscape=False):
    if df is None or df.empty:
        return []
        
    block_elements = []
    
    font_size_header = 9 if is_landscape else 8
    font_size_body = 8.5 if is_landscape else 7.5
    padding_val = 4 if is_landscape else 3
    
    cell_header_style = ParagraphStyle(
        'RelCellHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=font_size_header,
        leading=font_size_header + 3,
        textColor=colors.white
    )
    
    cell_body_style = ParagraphStyle(
        'RelCellBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=font_size_body,
        leading=font_size_body + 3,
        textColor=colors.HexColor("#1E293B")
    )
    
    cell_body_bold_style = ParagraphStyle(
        'RelCellBodyBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=font_size_body,
        leading=font_size_body + 3,
        textColor=colors.HexColor("#1E293B")
    )
    
    table_data = [[
        Paragraph("Version", cell_header_style),
        Paragraph("Target Date", cell_header_style),
        Paragraph("Key Highlights & Scope Comments", cell_header_style)
    ]]
    
    for _, row in df.iterrows():
        version = str(row.get('Version', ''))
        date = str(row.get('Target Date', ''))
        comments = str(row.get('Comments', ''))
        
        table_data.append([
            Paragraph(escape(version), cell_body_bold_style),
            Paragraph(escape(date), cell_body_style),
            Paragraph(escape(comments).replace("\n", "<br/>"), cell_body_style)
        ])
        
    # Col Widths: Total = 504pt (Portrait) or 684pt (Landscape)
    # Version: 80pt/100pt, Date: 80pt/100pt, Comments: 344pt/484pt
    if is_landscape:
        col_widths = [100, 100, 484]
    else:
        col_widths = [80, 80, 344]
        
    rel_table = Table(
        table_data,
        colWidths=col_widths
    )
    
    rel_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), primary_color),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), padding_val),
        ('BOTTOMPADDING', (0, 0), (-1, -1), padding_val),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.8 if is_landscape else 0.5, colors.HexColor("#E2E8F0") if is_landscape else colors.HexColor("#CBD5E1")),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
    ]))
    
    block_elements.append(rel_table)
    block_elements.append(Spacer(1, 10))
    
    return block_elements

def get_jira_link_paragraph(ticket_key, style, jira_server=None):
    if jira_server is None:
        jira_server = st.session_state.get('jira_server', '')
    jira_server = jira_server.rstrip('/')
    key_str = str(ticket_key).strip() if pd.notna(ticket_key) else ""
    if jira_server and key_str and key_str != "-":
        link_url = f"{jira_server}/browse/{key_str}"
        content = f'<link href="{link_url}"><font color="#3B82F6"><u>{key_str}</u></font></link>'
        return Paragraph(content, style)
    return Paragraph(key_str, style)

# Helper function to map Jira status strings to clean color-coded status bullets (PDF safe)
def format_status_with_emoji(status_str):
    if not status_str or not isinstance(status_str, str):
        return '<font color="#3B82F6">●</font>'
        
    st_clean = status_str.split(" [")[0].strip().lower()
    
    if st_clean in ['done', 'closed', 'resolved', 'complete', 'acceptance test']:
        return '<font color="#22C55E">●</font>'
    elif st_clean in ['in progress', 'development', 'testing', 'review', 'in dev', 'dev', 'qa']:
        return '<font color="#F59E0B">●</font>'
    elif st_clean in ['blocked', 'on hold', 'impediment', 'delayed', 'hold']:
        return '<font color="#EF4444">●</font>'
    elif st_clean in ['to do', 'open', 'backlog', 'selected for development', 'new']:
        return '<font color="#3B82F6">●</font>'
    else:
        return '<font color="#3B82F6">●</font>'

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String

def get_progress_bar_drawing(pct_val, primary_color, width=48, height=18):
    if pct_val is None:
        return None
    val_str = str(pct_val).strip()
    if not val_str or val_str == "-":
        return None
        
    try:
        num_str = val_str.replace("%", "").strip()
        num = float(num_str)
        if 0.0 <= num <= 1.0 and "." in num_str:
            pct = int(round(num * 100))
        else:
            pct = int(round(num))
        pct = max(0, min(100, pct))
    except Exception:
        return None

    d = Drawing(width, height)
    
    # 1. Percentage text above the bar
    txt = String(width / 2.0, 10.0, f"{pct}%", fontName="Helvetica-Bold", fontSize=7, textAnchor="middle", fillColor=colors.HexColor("#1E293B"))
    d.add(txt)
    
    # 2. Sleek, slim progress bar below (height 5pt, y 2pt)
    bg_rect = Rect(0, 2, width, 5, rx=2.5, ry=2.5, fillColor=colors.HexColor("#E2E8F0"), strokeColor=None)
    d.add(bg_rect)
    
    fill_w = (pct / 100.0) * width
    if fill_w > 0:
        bar_color = colors.HexColor("#22C55E") if pct == 100 else primary_color
        fill_w = max(fill_w, 3)
        fg_rect = Rect(0, 2, fill_w, 5, rx=2.5, ry=2.5, fillColor=bar_color, strokeColor=None)
        d.add(fg_rect)
        
    return d

# Helper function to dynamically build and format an uploaded custom table (non-Jira) in both landscape and portrait PDFs
def build_custom_extra_table_pdf_block(df, primary_color, styles, is_landscape=False, quarterly_progress=False,
                                       selected_labels=None, jira_server=None):
    if df is None or df.empty:
        return []
        
    block_elements = []
    df = df.copy()
    if quarterly_progress:
        from utils.quarterly_planner_helpers import quarterly_progress_table_view, PROGRESS_COUNTS_COLUMN
        df = quarterly_progress_table_view(df)
    if "Labels" in df.columns:
        df["Team"] = df["Labels"].apply(lambda labels: get_team_label(labels, selected_labels))
        df = df[[column for column in df.columns if column != "Team"] + ["Team"]]
    
    # Dynamic styling matching the presentation grade
    font_size_header = 9 if is_landscape else 8
    font_size_body = 8.5 if is_landscape else 7.5
    padding_val = 4 if is_landscape else 3
    
    cell_header_style = ParagraphStyle(
        'ExtraHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=font_size_header,
        leading=font_size_header + 3,
        textColor=colors.white
    )

    cell_header_center_style = ParagraphStyle(
        'ExtraHeaderCenter',
        parent=cell_header_style,
        alignment=1 # Center
    )
    
    cell_body_style = ParagraphStyle(
        'ExtraBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=font_size_body,
        leading=font_size_body + 3,
        textColor=colors.HexColor("#1E293B")
    )

    cell_body_center_style = ParagraphStyle(
        'ExtraBodyCenter',
        parent=cell_body_style,
        alignment=1 # Center
    )

    cell_body_bold_style = ParagraphStyle(
        'ExtraBodyBold',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=font_size_body,
        leading=font_size_body + 3,
        textColor=colors.HexColor("#1E293B")
    )
    
    table_data = []
    
    # Column names as header
    header_row = []
    status_col_idx = None
    completion_col_idx = None
    for idx, col in enumerate(df.columns):
        c_clean = str(col).strip().lower()
        if c_clean == "status":
            status_col_idx = idx
            header_row.append(Paragraph(str(col), cell_header_center_style))
        elif c_clean == "completion":
            completion_col_idx = idx
            header_row.append(Paragraph(str(col), cell_header_center_style))
        else:
            header_row.append(Paragraph(str(col), cell_header_style))
    table_data.append(header_row)
    
    # Data rows
    for _, row in df.iterrows():
        row_data = []
        for col in df.columns:
            val = row[col]
            c_clean = str(col).strip().lower()
            if c_clean == "status":
                row_data.append(Paragraph(format_status_with_emoji(str(val) if pd.notna(val) else ""), cell_body_center_style))
            elif c_clean == "completion":
                if quarterly_progress:
                    from utils.quarterly_planner_helpers import _progress_circle_drawing
                    bar_drawing = _progress_circle_drawing(val, 48, 24, primary_color.hexval())
                else:
                    bar_drawing = get_progress_bar_drawing(val, primary_color, width=48 if is_landscape else 40, height=18)
                if bar_drawing:
                    row_data.append(bar_drawing)
                else:
                    row_data.append(Paragraph(str(val) if pd.notna(val) and str(val).strip() != "" else "-", cell_body_center_style))
            elif c_clean == "key":
                row_data.append(get_jira_link_paragraph(val, cell_body_bold_style, jira_server))
            elif quarterly_progress and c_clean == "parent link":
                from utils.quarterly_planner_helpers import _quarterly_jira_link_text
                server = st.session_state.get("jira_server", "") if jira_server is None else jira_server
                row_data.append(Paragraph(_quarterly_jira_link_text(val, server), cell_body_style))
            elif c_clean == "version":
                row_data.append(Paragraph(str(val) if pd.notna(val) else "", cell_body_bold_style))
            else:
                row_data.append(Paragraph(str(val) if pd.notna(val) else "", cell_body_style))
        table_data.append(row_data)
        
    # Compute columns widths dynamically to fill the page printable width
    total_width = 684 if is_landscape else 504
    num_cols = len(df.columns)
    
    if ("Status" in df.columns or "Completion" in df.columns) and num_cols > 2:
        col_widths = []
        fixed_width_total = 0
        flexible_cols = 0
        for col in df.columns:
            c_name = str(col).strip().lower()
            if c_name == "status":
                col_widths.append(50 if is_landscape else 45)
                fixed_width_total += (50 if is_landscape else 45)
            elif c_name == "completion":
                col_widths.append(65 if is_landscape else 55)
                fixed_width_total += (65 if is_landscape else 55)
            elif c_name == "key":
                key_width = (110 if is_landscape else 95) if quarterly_progress else (85 if is_landscape else 75)
                col_widths.append(key_width)
                fixed_width_total += key_width
            elif quarterly_progress and col == PROGRESS_COUNTS_COLUMN:
                count_width = 90 if is_landscape else 80
                col_widths.append(count_width)
                fixed_width_total += count_width
            elif c_name == "team":
                col_widths.append(95 if is_landscape else 80)
                fixed_width_total += (95 if is_landscape else 80)
            else:
                col_widths.append(None)
                flexible_cols += 1
        
        rem_width = max(total_width - fixed_width_total, 100)
        per_flex = rem_width / max(flexible_cols, 1)
        col_widths = [w if w is not None else per_flex for w in col_widths]
    else:
        col_widths = [total_width / num_cols] * num_cols
    
    extra_table = Table(
        table_data,
        colWidths=col_widths
    )
    
    table_styles_list = [
        ('BACKGROUND', (0, 0), (-1, 0), primary_color),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('TOPPADDING', (0, 0), (-1, -1), padding_val),
        ('BOTTOMPADDING', (0, 0), (-1, -1), padding_val),
        ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ('RIGHTPADDING', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.8 if is_landscape else 0.5, colors.HexColor("#E2E8F0") if is_landscape else colors.HexColor("#CBD5E1")),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
    ]
    if status_col_idx is not None:
        table_styles_list.append(('ALIGN', (status_col_idx, 0), (status_col_idx, -1), 'CENTER'))
    if completion_col_idx is not None:
        table_styles_list.append(('ALIGN', (completion_col_idx, 0), (completion_col_idx, -1), 'CENTER'))
        
    extra_table.setStyle(TableStyle(table_styles_list))
    
    block_elements.append(extra_table)
    block_elements.append(Spacer(1, 15))
    return block_elements

# ---------------------------------------------------------
# 6. PDF Builder: Sprint Review PDF (Consolidated Single Table)
# ---------------------------------------------------------
def get_arrow_drawing(color):
    d = Drawing(10, 10)
    # L-shape: bottom-right to bottom-left to top-left pointing up, smaller size (10x10) and black
    d.add(PolyLine([(7, 2), (2, 2), (2, 8)], strokeColor=colors.black, strokeWidth=1.0))
    d.add(Line(0, 6, 2, 8, strokeColor=colors.black, strokeWidth=1.0))
    d.add(Line(4, 6, 2, 8, strokeColor=colors.black, strokeWidth=1.0))
    return d


# --- Vanguard findings cards (Sprint Review PDF) ---------------------------------------------------------------
VANGUARD_CARD_WIDTH = 336
VANGUARD_CARD_HEIGHT = 128
_SEVERITY_COLORS = (("must", "Must", "#EF4444"), ("should", "Should", "#F59E0B"), ("could", "Could", "#3B82F6"))


def vanguard_account_card(label, account, captured_at=None, width=VANGUARD_CARD_WIDTH, height=VANGUARD_CARD_HEIGHT):
    """One card per Vanguard account: open findings, Must/Should/Could bar and Overdue / In escalation indicators."""
    from reportlab.graphics.shapes import Drawing, Rect, String
    pad = 14
    total = account.get("total", 0)
    severity = account.get("severity", {})
    drawing = Drawing(width, height)
    drawing.add(Rect(0.5, 0.5, width - 1, height - 1, rx=8, ry=8, fillColor=colors.white,
                     strokeColor=colors.HexColor("#CBD5E1"), strokeWidth=1))
    drawing.add(String(pad, height - 22, f"Vanguard · {label}", fontName="Helvetica-Bold", fontSize=10,
                       fillColor=colors.HexColor("#1E293B")))
    drawing.add(String(pad, height - 34, "Open findings", fontName="Helvetica", fontSize=8,
                       fillColor=colors.HexColor("#64748B")))
    drawing.add(String(pad, height - 72, str(total), fontName="Helvetica-Bold", fontSize=34,
                       fillColor=colors.HexColor("#0F172A")))

    # Deadline indicators on the right: red when something is late, grey when everything is on time
    for index, (key, text) in enumerate((("overdue", "Overdue"), ("in_escalation", "In escalation"))):
        value = account.get(key, 0)
        x = width - pad - 118 + index * 62
        alert = value > 0
        drawing.add(Rect(x, height - 70, 56, 40, rx=5, ry=5,
                         fillColor=colors.HexColor("#FEE2E2" if alert else "#F1F5F9"), strokeColor=None))
        drawing.add(String(x + 28, height - 53, str(value), textAnchor="middle", fontName="Helvetica-Bold", fontSize=15,
                           fillColor=colors.HexColor("#B91C1C" if alert else "#475569")))
        drawing.add(String(x + 28, height - 65, text, textAnchor="middle", fontName="Helvetica", fontSize=6.5,
                           fillColor=colors.HexColor("#7F1D1D" if alert else "#64748B")))

    # Stacked Must / Should / Could bar, proportional to the findings of each severity
    bar_x, bar_y, bar_w, bar_h = pad, 38, width - 2 * pad, 10
    counted = sum(severity.get(key, 0) for key, _, _ in _SEVERITY_COLORS)
    if counted:
        x = bar_x
        for key, _, color in _SEVERITY_COLORS:
            segment = bar_w * severity.get(key, 0) / counted
            if segment > 0:
                drawing.add(Rect(x, bar_y, segment, bar_h, fillColor=colors.HexColor(color), strokeColor=None))
                x += segment
    else:
        drawing.add(Rect(bar_x, bar_y, bar_w, bar_h, fillColor=colors.HexColor("#E2E8F0"), strokeColor=None))
    legend_x = bar_x
    for key, text, color in _SEVERITY_COLORS:
        drawing.add(Rect(legend_x, bar_y - 14, 7, 7, fillColor=colors.HexColor(color), strokeColor=None))
        drawing.add(String(legend_x + 11, bar_y - 13, f"{text} {severity.get(key, 0)}", fontName="Helvetica", fontSize=8,
                           fillColor=colors.HexColor("#334155")))
        legend_x += 78
    note = f"environment {label}, excluding previews"
    if captured_at:
        note += f" · captured {captured_at:%Y-%m-%d %H:%M} UTC"
    drawing.add(String(pad, 6, note, fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#94A3B8")))
    return drawing


def sbom_stage_card(label, severity, captured_at=None, total=None,
                    width=VANGUARD_CARD_WIDTH, height=VANGUARD_CARD_HEIGHT):
    """Deduplicated SBOM findings and severity distribution for one environment."""
    from reportlab.graphics.shapes import Rect, String
    drawing = Drawing(width, height)
    drawing.add(Rect(0.5, 0.5, width - 1, height - 1, rx=8, ry=8, fillColor=colors.white,
                     strokeColor=colors.HexColor("#CBD5E1"), strokeWidth=1))
    drawing.add(String(14, height - 22, f"SBOM · {label}", fontName="Helvetica-Bold", fontSize=10,
                       fillColor=colors.HexColor("#1E293B")))
    drawing.add(String(14, height - 34, "Unique dependency findings", fontName="Helvetica", fontSize=8,
                       fillColor=colors.HexColor("#64748B")))
    total = sum(severity.values()) if severity is not None else total
    drawing.add(String(14, height - 72, str(total) if total is not None and str(total).strip() else "N/A",
                       fontName="Helvetica-Bold", fontSize=34,
                       fillColor=colors.HexColor("#0F172A")))
    if severity is None:
        drawing.add(String(14, 33, "Severity breakdown unavailable; recalculate KPIs.", fontName="Helvetica",
                           fontSize=8, fillColor=colors.HexColor("#64748B")))
        drawing.add(String(14, 8, "SBOM snapshot", fontName="Helvetica", fontSize=7,
                           fillColor=colors.HexColor("#94A3B8")))
        return drawing
    categories = [("critical", "Critical", "#B91C1C"), ("high", "High", "#EF4444"),
                  ("medium", "Medium", "#F59E0B"), ("low", "Low", "#3B82F6")]
    other = sum(value for key, value in severity.items() if key not in {c[0] for c in categories})
    values = [(title, severity.get(key, 0), color) for key, title, color in categories]
    if other:
        values.append(("Other", other, "#64748B"))
    total = sum(value for _, value, _ in values)
    x = 14
    if total:
        for _, value, color in values:
            segment = (width - 28) * value / total
            if segment:
                drawing.add(Rect(x, 38, segment, 10, fillColor=colors.HexColor(color), strokeColor=None))
                x += segment
    else:
        drawing.add(Rect(14, 38, width - 28, 10, fillColor=colors.HexColor("#E2E8F0"), strokeColor=None))
    step = (width - 28) / len(values)
    for i, (title, value, color) in enumerate(values):
        x = 14 + i * step
        drawing.add(Rect(x, 24, 6, 6, fillColor=colors.HexColor(color), strokeColor=None))
        drawing.add(String(x + 9, 24, f"{title} {value}", fontName="Helvetica", fontSize=7,
                           fillColor=colors.HexColor("#334155")))
    note = "Unique CVE and package version per environment"
    if captured_at:
        note += f" · captured {captured_at:%Y-%m-%d %H:%M} UTC"
    drawing.add(String(14, 6, note, fontName="Helvetica", fontSize=6.5, fillColor=colors.HexColor("#94A3B8")))
    return drawing


def build_sbom_cards_pdf_block(sbom, labels, lead=(), totals=None):
    stages = (sbom or {}).get("stages", {})
    details = (sbom or {}).get("critical_findings") or {}
    totals = totals or {}
    blocks = []
    for start in range(0, len(labels), 2):
        group = labels[start:start + 2]
        cards = [sbom_stage_card(label, stages.get(label), (sbom or {}).get("captured_at"), totals.get(label))
                 for label in group]
        table = Table([cards], colWidths=[VANGUARD_CARD_WIDTH + (12 if i == 0 and len(cards) == 2 else 0)
                                        for i in range(len(cards))], hAlign="LEFT")
        table.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0),
                                   ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                   ("TOPPADDING", (0, 0), (-1, -1), 0),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        critical = _sbom_critical_sections(group, stages, details)
        blocks.extend([KeepTogether([*lead, table, Spacer(1, 10), critical[0]]), *critical[1:], Spacer(1, 10)])
        lead = ()
    return blocks


def _sbom_critical_sections(labels, stages, details):
    """Render critical CVE/package findings below the selected environment cards."""
    from datetime import datetime, timezone

    styles = _vanguard_must_styles()
    now = datetime.now(timezone.utc)
    two_columns = len(labels) == 2
    widths = ([VANGUARD_CARD_WIDTH + 6, VANGUARD_CARD_WIDTH + 6]
              if two_columns else [VANGUARD_CARD_WIDTH])
    columns = []
    for label in labels:
        counts = stages.get(label)
        count = counts.get("critical") if counts is not None else None
        available = label in details
        heading = f"{label} · Critical findings ({count if count is not None else 'N/A'})"
        if count == 0:
            items = [Paragraph("No critical findings.", styles["empty"])]
        elif not available or count is None:
            items = [Paragraph("Critical finding details unavailable; recalculate KPIs.", styles["empty"])]
        else:
            findings = details[label]
            items = []
            for finding in findings[:VANGUARD_COLUMN_MUST_LIMIT if two_columns else VANGUARD_MUST_LIMIT]:
                components = ", ".join(finding.get("components") or [])
                package = finding["purl"]
                components = components[:260] + ("…" if len(components) > 260 else "")
                package = package[:420] + ("…" if len(package) > 420 else "")
                item = {"title": finding["cve_id"], "resource": f"Package: {package}",
                        "category": f"Components: {components}" if components else ""}
                items.append(_must_entry(item, styles, widths[0] - 16, now))
            remaining = count - len(items)
            if remaining > 0:
                message = (f"+ {remaining} more critical findings in SBOM." if len(findings) > len(items)
                           else "Some critical finding details are unavailable; recalculate KPIs.")
                items.append(Paragraph(message, styles["meta"]))
        heading_style = styles["heading"] if count else styles["empty"]
        columns.append((Paragraph(escape(heading), heading_style), items))

    rows = [[heading for heading, _ in columns]]
    for index in range(max(len(items) for _, items in columns)):
        rows.append([items[index] if index < len(items) else "" for _, items in columns])

    def row_table(chunk):
        table = Table(chunk, colWidths=widths, hAlign="LEFT")
        style = [("VALIGN", (0, 0), (-1, -1), "TOP"),
                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                 ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        if two_columns:
            style.extend([("LEFTPADDING", (1, 0), (1, -1), 6),
                          ("LINEBEFORE", (1, 0), (1, -1), 0.6, colors.HexColor("#CBD5E1"))])
        table.setStyle(TableStyle(style))
        return table

    return [row_table(rows[:2]), *[row_table([row]) for row in rows[2:]]]


def build_sonar_card_pdf_block(metrics, lead=(), metadata=None):
    """Render the selected SonarQube metrics in a single card."""
    if not metrics:
        return []
    from reportlab.graphics.shapes import Rect, String
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfbase.pdfmetrics import stringWidth

    metadata = metadata or {}
    dates = metadata.get("dates") or {}
    service = str(metadata.get("component_name") or "unavailable")
    width = VANGUARD_CARD_WIDTH
    available_width = width - 28
    words = []
    for word in f"Service: {service}".split():
        while stringWidth(word, "Helvetica", 7) > available_width:
            split_at = 1
            while split_at < len(word) and stringWidth(word[:split_at + 1], "Helvetica", 7) <= available_width:
                split_at += 1
            words.append(word[:split_at])
            word = word[split_at:]
        words.append(word)
    service_lines = simpleSplit(" ".join(words), "Helvetica", 7, available_width)
    height = VANGUARD_CARD_HEIGHT + 9 * (len(service_lines) - 1)
    drawing = Drawing(width, height)
    drawing.add(Rect(0.5, 0.5, width - 1, height - 1, rx=8, ry=8, fillColor=colors.white,
                     strokeColor=colors.HexColor("#CBD5E1"), strokeWidth=1))
    drawing.add(String(14, height - 22, "SonarQube", fontName="Helvetica-Bold", fontSize=10,
                       fillColor=colors.HexColor("#1E293B")))
    column_width = (width - 28) / len(metrics)
    for index, (name, value) in enumerate(metrics):
        x = 14 + index * column_width
        drawing.add(String(x, height - 45, name, fontName="Helvetica", fontSize=8,
                           fillColor=colors.HexColor("#64748B")))
        drawing.add(String(x, height - 78, str(value) if value is not None and str(value).strip() else "N/A",
                           fontName="Helvetica-Bold", fontSize=17, fillColor=colors.HexColor("#0F172A")))
        analysis_date = str(dates.get(name) or "")[:10] or "unavailable"
        drawing.add(String(x, height - 92, f"Analysis: {analysis_date}", fontName="Helvetica", fontSize=6.5,
                           fillColor=colors.HexColor("#64748B")))
    for index, line in enumerate(service_lines):
        drawing.add(String(14, 8 + 9 * (len(service_lines) - index - 1), line, fontName="Helvetica", fontSize=7,
                           fillColor=colors.HexColor("#94A3B8")))
    drawing.hAlign = "LEFT"
    return [KeepTogether([*lead, drawing]), Spacer(1, 10)]


VANGUARD_MUST_LIMIT = 8
VANGUARD_COLUMN_MUST_LIMIT = 4  # per column when two accounts share the page
VANGUARD_PAGE_WIDTH = 2 * VANGUARD_CARD_WIDTH + 12


def _vanguard_must_styles():
    base = getSampleStyleSheet()["Normal"]
    return {
        "heading": ParagraphStyle("VgMustHeading", parent=base, fontName="Helvetica-Bold", fontSize=10, leading=13,
                                  textColor=colors.HexColor("#B91C1C"), spaceBefore=4, spaceAfter=6),
        "title": ParagraphStyle("VgMustTitle", parent=base, fontName="Helvetica-Bold", fontSize=9.5, leading=12,
                                textColor=colors.HexColor("#0F172A")),
        "meta": ParagraphStyle("VgMustMeta", parent=base, fontName="Helvetica", fontSize=7.5, leading=10,
                               textColor=colors.HexColor("#64748B")),
        "body": ParagraphStyle("VgMustBody", parent=base, fontName="Helvetica", fontSize=8.5, leading=11.5,
                               textColor=colors.HexColor("#334155"), spaceBefore=2),
        "empty": ParagraphStyle("VgMustEmpty", parent=base, fontName="Helvetica", fontSize=8.5, leading=11.5,
                                textColor=colors.HexColor("#64748B"), spaceBefore=2),
    }


def _must_entry(item, styles, width, now, remedy_limit=420):
    """One Must: red bar, title, where/when line and Vanguard's recommended fix."""
    from datetime import datetime, timezone
    from xml.sax.saxutils import escape

    def days_left(resolve_until):
        try:
            deadline = datetime.fromisoformat(resolve_until).replace(tzinfo=timezone.utc)
        except ValueError:
            return ""
        days = (deadline.date() - now.date()).days
        return f" ({days} days left)" if days >= 0 else f" ({-days} days overdue)"

    where = " · ".join(part for part in (item.get("account"), item.get("category"), item.get("resource"),
                                          item.get("region")) if part)
    dates = []
    if item.get("created"):
        dates.append(f"created {item['created']}")
    if item.get("resolve_until"):
        dates.append(f"resolve until {item['resolve_until']}{days_left(item['resolve_until'])}")
    cell = [Paragraph(escape(item.get("title", "")), styles["title"]),
            Paragraph(escape(" — ".join(part for part in (where, "; ".join(dates)) if part)), styles["meta"])]
    remedy = item.get("remedy", "")
    if remedy:
        cell.append(Paragraph("<b>How to fix:</b> " + escape(remedy[:remedy_limit] + ("…" if len(remedy) > remedy_limit else "")),
                              styles["body"]))
    row = Table([["", cell]], colWidths=[4, width - 4])
    row.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), colors.HexColor("#EF4444")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (0, 0), (0, 0), 0),
        ("LEFTPADDING", (1, 0), (1, 0), 10), ("RIGHTPADDING", (1, 0), (1, 0), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return row


def _account_musts(vanguard, account):
    return [m for m in (vanguard or {}).get("musts") or [] if account is None or m.get("account") == account]


def _vanguard_now(vanguard):
    from datetime import datetime, timezone
    return (vanguard or {}).get("captured_at") or datetime.now(timezone.utc)


def build_vanguard_musts_pdf_block(vanguard, account=None, limit=VANGUARD_MUST_LIMIT, now=None):
    """Must findings of one account, listed under its card: title, where/when and the fix Vanguard recommends."""
    musts = _account_musts(vanguard, account)
    if not musts:
        return []
    styles, now = _vanguard_must_styles(), now or _vanguard_now(vanguard)
    flowables = [Paragraph(f"Must findings ({len(musts)})", styles["heading"])]
    for item in musts[:limit]:
        flowables.append(KeepTogether([_must_entry(item, styles, VANGUARD_PAGE_WIDTH - 8, now), Spacer(1, 4)]))
    if len(musts) > limit:
        flowables.append(Paragraph(f"+ {len(musts) - limit} more must findings in Vanguard.", styles["meta"]))
    return flowables


def vanguard_accounts(vanguard):
    """Per-account totals of the Vanguard metrics. Metrics calculated before the per-account split are PROD's."""
    vanguard = vanguard or {}
    if vanguard.get("accounts"):
        return vanguard["accounts"]
    return {"PROD": vanguard} if "severity" in vanguard else {}


def _two_account_sections(vanguard, labels, lead, accounts):
    """PROD and PRELIVE side by side: both cards in one row, then their Musts in two columns split by a thin line.

    Musts are paired by priority (row 1 holds the most urgent of each account) so the table can break between rows.
    """
    styles, now, captured_at = _vanguard_must_styles(), _vanguard_now(vanguard), (vanguard or {}).get("captured_at")
    gap = VANGUARD_PAGE_WIDTH - 2 * VANGUARD_CARD_WIDTH
    cards = Table([[vanguard_account_card(label, accounts[label], captured_at) for label in labels]],
                  colWidths=[VANGUARD_CARD_WIDTH + gap, VANGUARD_CARD_WIDTH], hAlign="LEFT")
    cards.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 0), ("TOPPADDING", (0, 0), (-1, -1), 0),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))

    columns = []
    for label in labels:
        musts = _account_musts(vanguard, label)
        shown = [_must_entry(m, styles, VANGUARD_CARD_WIDTH - 10, now, remedy_limit=260)
                 for m in musts[:VANGUARD_COLUMN_MUST_LIMIT]]
        if not musts:
            shown = [Paragraph("No Must findings.", styles["empty"])]
        elif len(musts) > VANGUARD_COLUMN_MUST_LIMIT:
            shown.append(Paragraph(f"+ {len(musts) - VANGUARD_COLUMN_MUST_LIMIT} more must findings in Vanguard.",
                                   styles["meta"]))
        # Red only when there is something to fix; a clean account reads as calm grey
        heading = ParagraphStyle("VgMustHeadingClean", parent=styles["heading"], textColor=colors.HexColor("#64748B")) \
            if not musts else styles["heading"]
        columns.append((Paragraph(f"{label} · Must findings ({len(musts)})", heading), shown))
    rows_count = max(len(shown) for _, shown in columns)
    rows = [[columns[0][0], "", columns[1][0]]]
    for i in range(rows_count):
        rows.append([columns[0][1][i] if i < len(columns[0][1]) else "", "",
                     columns[1][1][i] if i < len(columns[1][1]) else ""])

    def musts_table(chunk):
        table = Table(chunk, colWidths=[VANGUARD_CARD_WIDTH + gap / 2, 0.01, VANGUARD_CARD_WIDTH + gap / 2 - 0.01],
                      hAlign="LEFT")
        table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (0, -1), gap / 2), ("LEFTPADDING", (2, 0), (2, -1), gap / 2),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LINEBEFORE", (2, 0), (2, -1), 0.6, colors.HexColor("#CBD5E1")),
        ]))
        return table

    # The cards stay with the column titles and the first pair of Musts; the other pairs flow over pages
    first = KeepTogether([*lead, cards, Spacer(1, 10), musts_table(rows[:2])])
    rest = [musts_table(rows[2:])] if len(rows) > 2 else []
    return [first, *rest, Spacer(1, 10)]


def build_vanguard_sections_pdf_block(vanguard, labels, lead=()):
    """Vanguard findings of the accounts to draw, in the order given.

    Two accounts: cards side by side with their Musts in two columns. One account, or three and more: one section
    per account (its card and, right under it, its Musts). `lead` (a section title) stays with the first card.
    """
    accounts = vanguard_accounts(vanguard)
    labels = [label for label in labels if label in accounts]
    if len(labels) == 2:
        return _two_account_sections(vanguard, labels, lead, accounts)
    captured_at = (vanguard or {}).get("captured_at")
    flowables = []
    for label in labels:
        card = vanguard_account_card(label, accounts[label], captured_at)
        card.hAlign = "LEFT"
        musts = build_vanguard_musts_pdf_block(vanguard, account=label)
        # The card always travels with the heading and first entry of its Musts; the rest flows over pages
        flowables += [KeepTogether([*lead, card, Spacer(1, 8), *musts[:2]]), *musts[2:], Spacer(1, 10)]
        lead = ()
    return flowables
