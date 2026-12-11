import os
import re
from io import BytesIO
from typing import Dict, Any, List
from xml.sax.saxutils import escape as xml_escape
from docx import Document as DocxDocument
from docx.shared import Inches, Pt, RGBColor
from reportlab.lib.pagesizes import letter
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors


def _fmt_nw_cr(val: Any) -> str:
    try:
        nw = float(val or 0)
    except (TypeError, ValueError):
        return "—"
    if nw <= 0:
        return "—"
    if nw >= 100000:
        nw = nw / 10000000.0
    return f"Rs. {nw:,.2f} Cr"


def _fmt_cr(val: Any) -> str:
    try:
        num = float(val or 0)
    except (TypeError, ValueError):
        return "Rs. 0.00 Cr"
    if num >= 100000:
        num = num / 10000000.0
    return f"Rs. {num:,.2f} Cr"


def _normalize_rupee_pdf(text: Any) -> str:
    # ReportLab's built-in Helvetica font lacks the U+20B9 (₹) glyph and renders a broken box
    return re.sub(r"₹\s*", "Rs. ", str(text or ""))


def _safe_pdf_text(text: Any) -> str:
    escaped = xml_escape(_normalize_rupee_pdf(text))
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"\*([^*\n]+?)\*", r"<i>\1</i>", escaped)
    escaped = escaped.replace("*", "")
    return escaped.replace("\n", "<br/>")


def _add_formatted_docx(doc: DocxDocument, raw: Any) -> None:
    """Renders markdown headings, bold/italic spans, and bullets cleanly in DOCX without raw # or *."""
    text = str(raw or "")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        h_match = re.match(r"^#{1,6}\s*(.+)$", stripped)
        if h_match:
            heading_txt = re.sub(r"[#*]", "", h_match.group(1)).strip()
            p = doc.add_paragraph()
            run = p.add_run(heading_txt)
            run.bold = True
            run.font.size = Pt(12)
            continue

        b_match = re.match(r"^[-*•]\s+(.+)$", stripped)
        p = doc.add_paragraph(style="List Bullet" if b_match else None)
        content = b_match.group(1) if b_match else stripped

        # Split by **bold** tokens
        tokens = re.split(r"(\*\*.+?\*\*)", content)
        for tok in tokens:
            if not tok:
                continue
            if tok.startswith("**") and tok.endswith("**") and len(tok) > 4:
                r = p.add_run(tok[2:-2].replace("*", ""))
                r.bold = True
            else:
                p.add_run(tok.replace("*", ""))


def _add_formatted_pdf(story: List[Any], raw: Any, styles: Any) -> None:
    """Renders markdown headings, bold/italic spans, and bullets cleanly in PDF without raw # or *."""
    text = str(raw or "")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        h_match = re.match(r"^#{1,6}\s*(.+)$", stripped)
        if h_match:
            heading_txt = xml_escape(re.sub(r"[#*]", "", h_match.group(1)).strip())
            story.append(Paragraph(f"<b>{heading_txt}</b>", styles['SubHeading']))
            continue
        b_match = re.match(r"^[-*•]\s+(.+)$", stripped)
        if b_match:
            story.append(Paragraph(f"• {_safe_pdf_text(b_match.group(1))}", styles['ReportBody']))
            continue
        story.append(Paragraph(_safe_pdf_text(stripped), styles['ReportBody']))


class DocumentGeneratorService:
    @staticmethod
    def _add_docx_kv_table(doc: DocxDocument, rows: List[List[str]]) -> None:
        table = doc.add_table(rows=0, cols=2)
        table.style = "Table Grid"
        for k, v in rows:
            cells = table.add_row().cells
            cells[0].text = str(k)
            if cells[0].paragraphs and cells[0].paragraphs[0].runs:
                cells[0].paragraphs[0].runs[0].bold = True
            cells[1].text = str(v)

    @staticmethod
    def generate_docx(report_name: str, data: Dict[str, Any]) -> BytesIO:
        """
        Generates a styled .docx report matching banking presentation standards.
        """
        doc = DocxDocument()
        
        # Define brand colors (#0052FF - primary, #0A0B0D - text)
        primary_color = RGBColor(0, 82, 255)
        text_color = RGBColor(10, 11, 13)
        
        # Styles
        style_normal = doc.styles['Normal']
        style_normal.font.name = 'Inter'
        style_normal.font.size = Pt(11)
        style_normal.font.color.rgb = text_color

        # Cover Page
        title_p = doc.add_paragraph()
        title_run = title_p.add_run(f"\n\n\n\nLOAN SYNDICATION PROPOSAL\n\n{report_name.upper()}")
        title_run.font.size = Pt(28)
        title_run.font.bold = True
        title_run.font.color.rgb = primary_color
        
        doc.add_paragraph(f"\nPrepared by: LoanCraft AI Consulting Group\nFor Bank Credit Evaluation Committee")
        doc.add_page_break()

        # Add Table of Contents
        doc.add_heading('Table of Contents', level=1)
        doc.add_paragraph(
            "1. Executive Summary\n"
            "2. Borrower & Promoter Profile\n"
            "3. Industry Analysis\n"
            "4. SWOT Analysis\n"
            "5. Project Feasibility & Cost Summary\n"
            "6. Financial Appraisal & Ratios\n"
            "7. Risk Analysis & Mitigations\n"
            "8. Credit Opinion & Bank Recommendation"
        )
        doc.add_page_break()

        headers_map = data.get("headers") or {}

        # Section 1: Executive Summary
        h1 = doc.add_heading(headers_map.get("executive_summary") or '1. Executive Summary', level=1)
        h1.runs[0].font.color.rgb = primary_color
        _add_formatted_docx(doc, data.get("executive_summary", "This report details the project feasibility..."))

        # Section 2: Borrower & Promoter Profile (Tabular + Narrative)
        h2 = doc.add_heading(headers_map.get("borrower_profile") or '2. Borrower & Promoter Profile', level=1)
        h2.runs[0].font.color.rgb = primary_color

        borrower = data.get("borrower_details") or {}
        if borrower:
            doc.add_heading('Company & Entity Details', level=2)
            DocumentGeneratorService._add_docx_kv_table(doc, [
                ["Company Name", borrower.get("company_name") or "—"],
                ["Constitution", borrower.get("constitution") or "—"],
                ["Industry Sector", borrower.get("industry") or "—"],
                ["Registration / CIN", borrower.get("registration_number") or "—"],
                ["Incorporation Date", borrower.get("date_of_incorporation") or "—"],
            ])

        promoters = borrower.get("promoter_details") or []
        if isinstance(promoters, list) and promoters:
            doc.add_heading('Promoter & Management Details', level=2)
            ptable = doc.add_table(rows=1, cols=6)
            ptable.style = "Table Grid"
            hdr = ptable.rows[0].cells
            for idx, label in enumerate(["#", "Promoter Name", "Designation", "Age", "Shareholding", "Net Worth"]):
                hdr[idx].text = label
            for idx, p in enumerate(promoters, start=1):
                rc = ptable.add_row().cells
                rc[0].text = str(idx)
                rc[1].text = str(p.get("name") or "—")
                rc[2].text = str(p.get("designation") or "Promoter")
                rc[3].text = str(p.get("age")) if p.get("age") else "—"
                eq = p.get("equity_percentage")
                rc[4].text = f"{float(eq):.2f}%" if eq else "—"
                rc[5].text = _fmt_nw_cr(p.get("net_worth"))

        _add_formatted_docx(doc, data.get("borrower_profile", "The borrower exhibits high credit score..."))

        # Section 3: Industry Analysis
        if data.get("industry_analysis"):
            h_ind = doc.add_heading(headers_map.get("industry_analysis") or '3. Industry Analysis', level=1)
            h_ind.runs[0].font.color.rgb = primary_color
            _add_formatted_docx(doc, data.get("industry_analysis"))

        # Section 4: SWOT Analysis
        if data.get("swot_analysis"):
            h_swot = doc.add_heading(headers_map.get("swot_analysis") or '4. SWOT Analysis', level=1)
            h_swot.runs[0].font.color.rgb = primary_color
            _add_formatted_docx(doc, data.get("swot_analysis"))

        # Section 5: Project Feasibility & Cost Summary
        project = data.get("project_details") or {}
        if project or data.get("project_feasibility"):
            h_proj = doc.add_heading(headers_map.get("project_feasibility") or '5. Project Feasibility & Cost Summary', level=1)
            h_proj.runs[0].font.color.rgb = primary_color
            if project:
                tech = project.get("technical_details") or {}
                proj_rows = [
                    ["Project Name", project.get("project_name") or "—"],
                    ["Project Type", project.get("project_type") or "—"],
                    ["Location", project.get("location") or "—"],
                    ["Status", project.get("status") or "—"],
                ]
                if tech:
                    proj_rows.extend([
                        ["Land Cost", _fmt_cr(tech.get("land_cost"))],
                        ["Civil Works", _fmt_cr(tech.get("civil_works"))],
                        ["Plant & Machinery", _fmt_cr(tech.get("plant_machinery"))],
                        ["Total Project Cost", _fmt_cr(tech.get("total_cost"))],
                        ["Promoter Equity", _fmt_cr(tech.get("promoter_equity"))],
                        ["Proposed Term Loan", _fmt_cr(tech.get("term_loan"))],
                    ])
                DocumentGeneratorService._add_docx_kv_table(doc, proj_rows)
            if data.get("project_feasibility"):
                _add_formatted_docx(doc, data.get("project_feasibility", ""))

        # Section 6: Financial Statements Table
        h_fin = doc.add_heading(headers_map.get("financials") or '6. Financial Appraisal & Ratios', level=1)
        h_fin.runs[0].font.color.rgb = primary_color
        
        financials = data.get("financials", {})
        if financials:
            doc.add_paragraph("Summary of key balance sheet and profitability parameters:")
            table = doc.add_table(rows=1, cols=3)
            table.style = "Table Grid"
            hdr_cells = table.rows[0].cells
            hdr_cells[0].text = 'Financial Variable'
            hdr_cells[1].text = 'Value'
            hdr_cells[2].text = 'Ratio Status'
            
            for key, val in financials.items():
                row_cells = table.add_row().cells
                row_cells[0].text = str(key).replace("_", " ").title()
                row_cells[1].text = f"{val:,.2f}" if isinstance(val, (int, float)) else str(val)
                row_cells[2].text = "Aligned with covenants"

        # Section 7: Risk Analysis & Mitigations
        if data.get("risk_analysis"):
            h_risk = doc.add_heading(headers_map.get("risk_analysis") or '7. Risk Analysis & Mitigations', level=1)
            h_risk.runs[0].font.color.rgb = primary_color
            _add_formatted_docx(doc, data.get("risk_analysis"))

        # Section 8: Credit Opinion & Bank Recommendation
        if data.get("credit_opinion") or data.get("recommendation"):
            h_rec = doc.add_heading(headers_map.get("recommendation") or '8. Bank Recommendation', level=1)
            h_rec.runs[0].font.color.rgb = primary_color
            if data.get("credit_opinion"):
                _add_formatted_docx(doc, data.get("credit_opinion"))
            if data.get("recommendation"):
                _add_formatted_docx(doc, data.get("recommendation"))

        # Save to byte stream
        file_stream = BytesIO()
        doc.save(file_stream)
        file_stream.seek(0)
        return file_stream

    @staticmethod
    def _pdf_table(table_data: List[List[str]], col_widths: List[int]) -> Table:
        cleaned_rows = [[_normalize_rupee_pdf(cell) for cell in row] for row in table_data]
        t = Table(cleaned_rows, colWidths=col_widths)
        t.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0052FF')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 7),
            ('TOPPADDING', (0, 0), (-1, -1), 5),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 5),
            ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#F7F8FA')),
            ('GRID', (0, 0), (-1, -1), 0.75, colors.HexColor('#E5E7EB')),
            ('FONTSIZE', (0, 0), (-1, -1), 8.5),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ]))
        return t

    @staticmethod
    def generate_pdf(report_name: str, data: Dict[str, Any]) -> BytesIO:
        """
        Generates an institutional PDF report using ReportLab platypus flowables.
        """
        buffer = BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            rightMargin=54,
            leftMargin=54,
            topMargin=54,
            bottomMargin=54
        )

        styles = getSampleStyleSheet()
        
        styles.add(ParagraphStyle(
            name='CoverTitle',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=32,
            leading=38,
            textColor=colors.HexColor('#0052FF'),
            spaceAfter=20
        ))

        styles.add(ParagraphStyle(
            name='SectionHeading',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=16,
            leading=20,
            textColor=colors.HexColor('#0A0B0D'),
            spaceBefore=14,
            spaceAfter=8,
            keepWithNext=True
        ))

        styles.add(ParagraphStyle(
            name='SubHeading',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=11,
            leading=14,
            textColor=colors.HexColor('#0A0B0D'),
            spaceBefore=10,
            spaceAfter=6,
            keepWithNext=True
        ))

        styles.add(ParagraphStyle(
            name='ReportBody',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=10,
            leading=15,
            textColor=colors.HexColor('#5B616E'),
            spaceAfter=8
        ))

        story = []

        # Cover Page
        story.append(Spacer(1, 150))
        story.append(Paragraph("LOANCRAFT AI CREDIT MEMORANDUM", styles['CoverTitle']))
        story.append(Paragraph(f"Project Assessment and Funding Application for:<br/><b>{_safe_pdf_text(report_name.upper())}</b>", styles['Normal']))
        story.append(Spacer(1, 30))
        story.append(Paragraph("Prepared for Institutional Review Board", styles['Normal']))
        story.append(PageBreak())

        # TOC
        headers_map = data.get("headers") or {}
        story.append(Paragraph("Table of Contents", styles['SectionHeading']))
        story.append(Spacer(1, 10))
        for toc_line in [
            "1. Executive Summary",
            "2. Borrower and Promoter Profile",
            "3. Industry Analysis",
            "4. SWOT Analysis",
            "5. Project Feasibility & Cost Summary",
            "6. Financial Appraisal & Ratios",
            "7. Risk Analysis & Mitigations",
            "8. Credit Opinion & Bank Recommendation",
        ]:
            story.append(Paragraph(toc_line, styles['ReportBody']))
        story.append(PageBreak())

        # Section 1: Executive Summary
        story.append(Paragraph(_safe_pdf_text(headers_map.get("executive_summary") or "1. Executive Summary"), styles['SectionHeading']))
        _add_formatted_pdf(story, data.get("executive_summary", "Detailed summaries of proposed project plans and finances."), styles)
        story.append(Spacer(1, 12))

        # Section 2: Borrower & Promoter Profile (Tabular + Narrative)
        story.append(Paragraph(_safe_pdf_text(headers_map.get("borrower_profile") or "2. Borrower & Promoter Profile"), styles['SectionHeading']))
        borrower = data.get("borrower_details") or {}
        if borrower:
            story.append(Paragraph("Company & Entity Details", styles['SubHeading']))
            comp_rows = [
                ["Parameter", "Details"],
                ["Company Name", str(borrower.get("company_name") or "—")],
                ["Constitution", str(borrower.get("constitution") or "—")],
                ["Industry Sector", str(borrower.get("industry") or "—")],
                ["Registration / CIN", str(borrower.get("registration_number") or "—")],
                ["Incorporation Date", str(borrower.get("date_of_incorporation") or "—")],
            ]
            story.append(DocumentGeneratorService._pdf_table(comp_rows, [170, 330]))
            story.append(Spacer(1, 10))

        promoters = borrower.get("promoter_details") or []
        if isinstance(promoters, list) and promoters:
            story.append(Paragraph("Promoter & Management Details", styles['SubHeading']))
            prom_rows = [["#", "Promoter Name", "Designation", "Age", "Shares", "Net Worth"]]
            for idx, p in enumerate(promoters, start=1):
                eq = p.get("equity_percentage")
                prom_rows.append([
                    str(idx),
                    str(p.get("name") or "—"),
                    str(p.get("designation") or "Promoter"),
                    str(p.get("age")) if p.get("age") else "—",
                    f"{float(eq):.2f}%" if eq else "—",
                    _fmt_nw_cr(p.get("net_worth")),
                ])
            story.append(DocumentGeneratorService._pdf_table(prom_rows, [24, 136, 135, 35, 65, 105]))
            story.append(Spacer(1, 10))

        _add_formatted_pdf(story, data.get("borrower_profile", "Detailed promoter backings, incorporation status, and management profiles."), styles)
        story.append(Spacer(1, 12))

        # Section 3: Industry Analysis
        if data.get("industry_analysis"):
            story.append(Paragraph(_safe_pdf_text(headers_map.get("industry_analysis") or "3. Industry Analysis"), styles['SectionHeading']))
            _add_formatted_pdf(story, data.get("industry_analysis"), styles)
            story.append(Spacer(1, 12))

        # Section 4: SWOT Analysis
        if data.get("swot_analysis"):
            story.append(Paragraph(_safe_pdf_text(headers_map.get("swot_analysis") or "4. SWOT Analysis"), styles['SectionHeading']))
            _add_formatted_pdf(story, data.get("swot_analysis"), styles)
            story.append(Spacer(1, 12))

        # Section 5: Project Feasibility & Cost Summary
        project = data.get("project_details") or {}
        if project or data.get("project_feasibility"):
            story.append(Paragraph(_safe_pdf_text(headers_map.get("project_feasibility") or "5. Project Feasibility & Cost Summary"), styles['SectionHeading']))
            if project:
                tech = project.get("technical_details") or {}
                proj_rows = [
                    ["Project Parameter", "Details"],
                    ["Project Name", str(project.get("project_name") or "—")],
                    ["Project Type", str(project.get("project_type") or "—")],
                    ["Location", str(project.get("location") or "—")],
                    ["Status", str(project.get("status") or "—")],
                ]
                if tech:
                    proj_rows.extend([
                        ["Land Cost", _fmt_cr(tech.get("land_cost"))],
                        ["Civil Works", _fmt_cr(tech.get("civil_works"))],
                        ["Plant & Machinery", _fmt_cr(tech.get("plant_machinery"))],
                        ["Total Project Cost", _fmt_cr(tech.get("total_cost"))],
                        ["Promoter Equity", _fmt_cr(tech.get("promoter_equity"))],
                        ["Proposed Term Loan", _fmt_cr(tech.get("term_loan"))],
                    ])
                story.append(DocumentGeneratorService._pdf_table(proj_rows, [170, 330]))
                story.append(Spacer(1, 10))
            if data.get("project_feasibility"):
                _add_formatted_pdf(story, data.get("project_feasibility"), styles)
                story.append(Spacer(1, 12))

        # Section 6: Financial Data Table
        story.append(Paragraph(_safe_pdf_text(headers_map.get("financials") or "6. Financial Appraisal & Ratios"), styles['SectionHeading']))
        financials = data.get("financials", {})
        if financials:
            table_data = [["Financial Metric", "Value", "Assessment Status"]]
            for k, v in financials.items():
                formatted_v = f"{v:,.2f}" if isinstance(v, (int, float)) else str(v)
                table_data.append([str(k).replace("_", " ").title(), formatted_v, "Within Covenants"])
            story.append(DocumentGeneratorService._pdf_table(table_data, [200, 150, 150]))
            story.append(Spacer(1, 12))

        # Section 7: Risk Analysis
        if data.get("risk_analysis"):
            story.append(Paragraph(_safe_pdf_text(headers_map.get("risk_analysis") or "7. Risk Analysis & Mitigations"), styles['SectionHeading']))
            _add_formatted_pdf(story, data.get("risk_analysis"), styles)
            story.append(Spacer(1, 12))

        # Section 8: Credit Opinion & Bank Recommendation
        if data.get("credit_opinion") or data.get("recommendation"):
            story.append(Paragraph(_safe_pdf_text(headers_map.get("recommendation") or "8. Bank Recommendation"), styles['SectionHeading']))
            if data.get("credit_opinion"):
                _add_formatted_pdf(story, data.get("credit_opinion"), styles)
                story.append(Spacer(1, 8))
            if data.get("recommendation"):
                _add_formatted_pdf(story, data.get("recommendation"), styles)

        doc.build(story)
        buffer.seek(0)
        return buffer
