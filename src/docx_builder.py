"""Generate a styled .docx matching the CafeBiz Digest reference layout."""

from __future__ import annotations

import io
import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image

from .scraper import Article

logger = logging.getLogger(__name__)

VN_TZ = timezone(timedelta(hours=7))

FONT_NAME = "Calibri"

# Category visual themes matching the uploaded sample image:
# - KINH DOANH: teal/green bar + soft green-teal tint
# - CÔNG NGHỆ: purple bar + soft lavender tint
# - VĨ MÔ: deep blue bar + soft sky tint
# - SỐNG: warm amber bar + soft cream tint
CATEGORY_THEMES = {
    "KINH DOANH": {
        "accent": "0F766E",
        "accent_rgb": RGBColor(0x0F, 0x76, 0x6E),
        "bg": "E6F4F1",
        "label_rgb": RGBColor(0x0F, 0x76, 0x6E),
    },
    "CÔNG NGHỆ": {
        "accent": "6D28D9",
        "accent_rgb": RGBColor(0x6D, 0x28, 0xD9),
        "bg": "EFE9FE",
        "label_rgb": RGBColor(0x6D, 0x28, 0xD9),
    },
    "VĨ MÔ": {
        "accent": "1D4ED8",
        "accent_rgb": RGBColor(0x1D, 0x4E, 0xD8),
        "bg": "EBF3FF",
        "label_rgb": RGBColor(0x1D, 0x4E, 0xD8),
    },
    "SỐNG": {
        "accent": "B45309",
        "accent_rgb": RGBColor(0xB4, 0x53, 0x09),
        "bg": "FEF4E6",
        "label_rgb": RGBColor(0xB4, 0x53, 0x09),
    },
}

DEFAULT_THEME = CATEGORY_THEMES["KINH DOANH"]


def _set_cell_shading(cell, fill_hex: str) -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tcPr.append(shd)


def _set_cell_margins(cell, top=80, bottom=80, left=140, right=140) -> None:
    """Set inner cell margins in twips (1 pt = 20 twips)."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for edge, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{edge}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_cell_borders(cell, left=None, right=None, top=None, bottom=None) -> None:
    """Each border arg is a tuple (val, sz_eighths_pt, color_hex) or None for none."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = tcPr.find(qn("w:tcBorders"))
    if tcBorders is None:
        tcBorders = OxmlElement("w:tcBorders")
        tcPr.append(tcBorders)

    for edge, spec in (("left", left), ("right", right), ("top", top), ("bottom", bottom)):
        existing = tcBorders.find(qn(f"w:{edge}"))
        if existing is not None:
            tcBorders.remove(existing)
        el = OxmlElement(f"w:{edge}")
        if spec is None:
            el.set(qn("w:val"), "none")
        else:
            val, sz, color = spec
            el.set(qn("w:val"), val)
            el.set(qn("w:sz"), str(sz))
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), color)
        tcBorders.append(el)


def _set_table_borders_none(table) -> None:
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:left w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:bottom w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:right w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:insideH w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:insideV w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        "</w:tblBorders>"
    )
    tblPr.append(borders)


def _set_table_fixed_width(table, total_inches: float) -> None:
    tblPr = table._tbl.tblPr
    tblW = OxmlElement("w:tblW")
    tblW.set(qn("w:w"), str(int(total_inches * 1440)))
    tblW.set(qn("w:type"), "dxa")
    tblPr.append(tblW)
    tblLayout = OxmlElement("w:tblLayout")
    tblLayout.set(qn("w:type"), "fixed")
    tblPr.append(tblLayout)


def _set_para_left_border(paragraph, color_hex: str, sz: int = 18, space: int = 8) -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'<w:left w:val="single" w:sz="{sz}" w:space="{space}" w:color="{color_hex}"/>'
        "</w:pBdr>"
    )
    pPr.append(pBdr)


def _set_para_bottom_border(paragraph, color_hex: str = "E5E7EB", sz: int = 6, space: int = 4) -> None:
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="{space}" w:color="{color_hex}"/>'
        "</w:pBdr>"
    )
    pPr.append(pBdr)


def _add_bookmark(paragraph, bookmark_name: str, bookmark_id: int) -> None:
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(bookmark_id))
    start.set(qn("w:name"), bookmark_name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(bookmark_id))
    paragraph._p.insert(0, start)
    paragraph._p.append(end)


def _add_hyperlink(paragraph, url: str, text: str, color_hex: str = "0F766E", size_pt: float = 8.5, bold: bool = True) -> None:
    part = paragraph.part
    r_id = part.relate_to(
        url,
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink",
        is_external=True,
    )
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)

    new_run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), FONT_NAME)
    rFonts.set(qn("w:hAnsi"), FONT_NAME)
    rFonts.set(qn("w:cs"), FONT_NAME)
    rPr.append(rFonts)

    c = OxmlElement("w:color")
    c.set(qn("w:val"), color_hex)
    rPr.append(c)

    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(size_pt * 2)))
    rPr.append(sz)

    szCs = OxmlElement("w:szCs")
    szCs.set(qn("w:val"), str(int(size_pt * 2)))
    rPr.append(szCs)

    if bold:
        rPr.append(OxmlElement("w:b"))

    u = OxmlElement("w:u")
    u.set(qn("w:val"), "none")
    rPr.append(u)

    new_run.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


def _add_internal_link(
    paragraph,
    anchor: str,
    text: str,
    color_hex: str = "64748B",
    size_pt: float = 8.5,
    bold: bool = False,
) -> None:
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("w:anchor"), anchor)

    new_run = OxmlElement("w:r")
    rPr = OxmlElement("w:rPr")

    rFonts = OxmlElement("w:rFonts")
    rFonts.set(qn("w:ascii"), FONT_NAME)
    rFonts.set(qn("w:hAnsi"), FONT_NAME)
    rFonts.set(qn("w:cs"), FONT_NAME)
    rPr.append(rFonts)

    c = OxmlElement("w:color")
    c.set(qn("w:val"), color_hex)
    rPr.append(c)

    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(size_pt * 2)))
    rPr.append(sz)

    szCs = OxmlElement("w:szCs")
    szCs.set(qn("w:val"), str(int(size_pt * 2)))
    rPr.append(szCs)

    if bold:
        rPr.append(OxmlElement("w:b"))

    u = OxmlElement("w:u")
    u.set(qn("w:val"), "none")
    rPr.append(u)

    new_run.append(rPr)
    t = OxmlElement("w:t")
    t.text = text
    new_run.append(t)
    hyperlink.append(new_run)
    paragraph._p.append(hyperlink)


def _style_run(run, size_pt: float = 9.5, bold: bool = False, italic: bool = False, color: RGBColor | None = None) -> None:
    run.font.name = FONT_NAME
    run._element.rPr.rFonts.set(qn("w:eastAsia"), FONT_NAME)
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    if color is not None:
        run.font.color.rgb = color


def _fit_image_dimensions(image_bytes: bytes, max_width_in: float = 5.4, max_height_in: float = 3.15) -> tuple[float, float]:
    with Image.open(io.BytesIO(image_bytes)) as img:
        w, h = img.size
    if w <= 0 or h <= 0:
        return max_width_in, max_height_in
    ratio = min(max_width_in / w, max_height_in / h)
    return w * ratio, h * ratio


def _setup_running_header(section, total_count: int) -> None:
    header = section.header
    p = header.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(6)
    _set_para_bottom_border(p, "E5E7EB", sz=6, space=4)

    r1 = p.add_run("CAFEBIZ DIGEST")
    _style_run(r1, size_pt=8.5, bold=True, color=RGBColor(0x37, 0x41, 0x51))
    r2 = p.add_run("  |  ")
    _style_run(r2, size_pt=8.5, color=RGBColor(0x9C, 0xA3, 0xAF))
    r3 = p.add_run(f"Bản tin tổng hợp {total_count} bài báo mới nhất (Kinh doanh • Vĩ mô • Công nghệ • Sống)")
    _style_run(r3, size_pt=8.0, color=RGBColor(0x6B, 0x72, 0x80))


def _build_toc_page(doc: Document, articles: list[Article], generated_at: datetime, content_width_in: float) -> None:
    # Banner title block
    banner = doc.add_table(rows=1, cols=1)
    banner.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_fixed_width(banner, content_width_in)
    _set_table_borders_none(banner)
    cell = banner.cell(0, 0)
    _set_cell_shading(cell, "0F172A")
    _set_cell_margins(cell, top=220, bottom=220, left=260, right=260)

    p_kicker = cell.paragraphs[0]
    p_kicker.paragraph_format.space_before = Pt(0)
    p_kicker.paragraph_format.space_after = Pt(4)
    rk = p_kicker.add_run("BẢN TIN TỔNG HỢP TỰ ĐỘNG • CAFEBIZ.VN")
    _style_run(rk, size_pt=8.5, bold=True, color=RGBColor(0x5E, 0xEA, 0xD4))

    p_title = cell.add_paragraph()
    p_title.paragraph_format.space_before = Pt(0)
    p_title.paragraph_format.space_after = Pt(4)
    rt = p_title.add_run("CAFEBIZ DIGEST")
    _style_run(rt, size_pt=24, bold=True, color=RGBColor(0xFF, 0xFF, 0xFF))

    p_sub = cell.add_paragraph()
    p_sub.paragraph_format.space_before = Pt(0)
    p_sub.paragraph_format.space_after = Pt(0)
    rs = p_sub.add_run(
        f"{len(articles)} bài báo mới nhất  •  Cập nhật ngày {generated_at.strftime('%d/%m/%Y %H:%M')} (GMT+7)"
    )
    _style_run(rs, size_pt=9.5, color=RGBColor(0xCB, 0xD5, 0xE1))

    # Mục lục heading with bookmark
    p_toc_h = doc.add_paragraph()
    p_toc_h.paragraph_format.space_before = Pt(14)
    p_toc_h.paragraph_format.space_after = Pt(6)
    _set_para_bottom_border(p_toc_h, "0F766E", sz=12, space=3)
    rh = p_toc_h.add_run("MỤC LỤC")
    _style_run(rh, size_pt=12, bold=True, color=RGBColor(0x0F, 0x17, 0x2A))
    _add_bookmark(p_toc_h, "muc_luc", 0)

    # Compact TOC list (fits cleanly across 1–2 pages)
    toc_table = doc.add_table(rows=0, cols=3)
    toc_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_fixed_width(toc_table, content_width_in)
    _set_table_borders_none(toc_table)

    col_widths = [0.62, 1.05, content_width_in - 1.67]

    for idx, art in enumerate(articles, start=1):
        theme = CATEGORY_THEMES.get(art.category, DEFAULT_THEME)
        row = toc_table.add_row()
        c_num, c_cat, c_title = row.cells
        for c, w in zip((c_num, c_cat, c_title), col_widths):
            c.width = Inches(w)
            _set_cell_margins(c, top=32, bottom=32, left=40, right=40)
            _set_cell_borders(c, bottom=("single", 4, "E5E7EB"))
            c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER

        p_n = c_num.paragraphs[0]
        p_n.paragraph_format.space_before = Pt(0)
        p_n.paragraph_format.space_after = Pt(0)
        rn = p_n.add_run(f"{idx:02d}/{len(articles):02d}")
        _style_run(rn, size_pt=8.0, bold=True, color=RGBColor(0x37, 0x41, 0x51))

        p_c = c_cat.paragraphs[0]
        p_c.paragraph_format.space_before = Pt(0)
        p_c.paragraph_format.space_after = Pt(0)
        rc = p_c.add_run(art.category)
        _style_run(rc, size_pt=7.5, bold=True, color=theme["label_rgb"])

        p_t = c_title.paragraphs[0]
        p_t.paragraph_format.space_before = Pt(0)
        p_t.paragraph_format.space_after = Pt(0)
        _add_internal_link(
            p_t,
            anchor=f"bai_{idx:02d}",
            text=art.title,
            color_hex="111827",
            size_pt=8.3,
            bold=False,
        )

    doc.add_page_break()


def _build_article_page(
    doc: Document,
    article: Article,
    idx: int,
    total_count: int,
    content_width_in: float,
    is_last: bool,
) -> None:
    theme = CATEGORY_THEMES.get(article.category, DEFAULT_THEME)

    # 1. Top tinted category banner bar (matches reference image exactly)
    bar = doc.add_table(rows=1, cols=2)
    bar.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_fixed_width(bar, content_width_in)
    _set_table_borders_none(bar)

    left_w = content_width_in - 1.35
    right_w = 1.35
    c_left, c_right = bar.rows[0].cells
    c_left.width = Inches(left_w)
    c_right.width = Inches(right_w)

    for c in (c_left, c_right):
        _set_cell_shading(c, theme["bg"])
        _set_cell_margins(c, top=85, bottom=85, left=140, right=140)
        c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER

    _set_cell_borders(c_left, left=("single", 24, theme["accent"]))
    _set_cell_borders(c_right)

    p_meta = c_left.paragraphs[0]
    p_meta.paragraph_format.space_before = Pt(0)
    p_meta.paragraph_format.space_after = Pt(0)
    _add_bookmark(p_meta, f"bai_{idx:02d}", idx)

    rm1 = p_meta.add_run(f"BÀI {idx:02d}/{total_count:02d}")
    _style_run(rm1, size_pt=8.5, bold=True, color=RGBColor(0x11, 0x18, 0x27))
    rm_dot1 = p_meta.add_run("  •  ")
    _style_run(rm_dot1, size_pt=8.5, color=RGBColor(0x6B, 0x72, 0x80))
    rm2 = p_meta.add_run(article.category)
    _style_run(rm2, size_pt=8.5, bold=True, color=theme["label_rgb"])
    rm_dot2 = p_meta.add_run("  •  ")
    _style_run(rm_dot2, size_pt=8.5, color=RGBColor(0x6B, 0x72, 0x80))
    rm3 = p_meta.add_run(article.published_str)
    _style_run(rm3, size_pt=8.5, color=RGBColor(0x4B, 0x55, 0x63))

    p_link = c_right.paragraphs[0]
    p_link.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_link.paragraph_format.space_before = Pt(0)
    p_link.paragraph_format.space_after = Pt(0)
    _add_hyperlink(
        p_link,
        url=article.url,
        text="Đọc bài gốc ↗",
        color_hex=theme["accent"],
        size_pt=8.5,
        bold=True,
    )

    # 2. Article Headline
    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_before = Pt(12)
    p_title.paragraph_format.space_after = Pt(8)
    p_title.paragraph_format.line_spacing = 1.15
    rt = p_title.add_run(article.title)
    _style_run(rt, size_pt=16.5, bold=True, color=RGBColor(0x11, 0x18, 0x27))

    # 3. Sapo / Lead paragraph with colored vertical left bar
    if article.sapo:
        p_sapo = doc.add_paragraph()
        p_sapo.paragraph_format.left_indent = Inches(0.12)
        p_sapo.paragraph_format.space_before = Pt(2)
        p_sapo.paragraph_format.space_after = Pt(10)
        p_sapo.paragraph_format.line_spacing = 1.18
        _set_para_left_border(p_sapo, theme["accent"], sz=18, space=8)
        rs = p_sapo.add_run(article.sapo)
        _style_run(rs, size_pt=9.8, bold=True, italic=True, color=RGBColor(0x1F, 0x29, 0x37))

    # 4. Centered hero image + italic caption
    if article.image_bytes:
        try:
            w_in, h_in = _fit_image_dimensions(article.image_bytes, max_width_in=5.55, max_height_in=3.1)
            p_img = doc.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.paragraph_format.space_before = Pt(2)
            p_img.paragraph_format.space_after = Pt(3)
            run_img = p_img.add_run()
            run_img.add_picture(io.BytesIO(article.image_bytes), width=Inches(w_in), height=Inches(h_in))

            if article.image_caption:
                p_cap = doc.add_paragraph()
                p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p_cap.paragraph_format.space_before = Pt(0)
                p_cap.paragraph_format.space_after = Pt(9)
                rcap = p_cap.add_run(article.image_caption)
                _style_run(rcap, size_pt=8.2, italic=True, color=RGBColor(0x4B, 0x55, 0x63))
        except Exception as exc:
            logger.debug("Skipping image embed for article %d: %s", idx, exc)

    # 5. "ĐIỂM NỔI BẬT" Callout Box
    box = doc.add_table(rows=1, cols=1)
    box.alignment = WD_TABLE_ALIGNMENT.CENTER
    _set_table_fixed_width(box, content_width_in)
    _set_table_borders_none(box)
    bcell = box.cell(0, 0)
    _set_cell_shading(bcell, "F9FAFB")
    _set_cell_margins(bcell, top=100, bottom=100, left=160, right=150)
    _set_cell_borders(
        bcell,
        left=("single", 24, theme["accent"]),
        top=("single", 4, "D1D5DB"),
        right=("single", 4, "D1D5DB"),
        bottom=("single", 4, "D1D5DB"),
    )

    p_bh = bcell.paragraphs[0]
    p_bh.paragraph_format.space_before = Pt(0)
    p_bh.paragraph_format.space_after = Pt(4)
    rbh = p_bh.add_run("ĐIỂM NỔI BẬT")
    _style_run(rbh, size_pt=8.8, bold=True, color=theme["label_rgb"])

    for hl in article.highlights:
        ph = bcell.add_paragraph()
        ph.paragraph_format.left_indent = Inches(0.14)
        ph.paragraph_format.first_line_indent = Inches(-0.10)
        ph.paragraph_format.space_before = Pt(1.5)
        ph.paragraph_format.space_after = Pt(2)
        ph.paragraph_format.line_spacing = 1.15
        rb_dot = ph.add_run("•  ")
        _style_run(rb_dot, size_pt=9.0, bold=True, color=theme["label_rgb"])
        rb_txt = ph.add_run(hl)
        _style_run(rb_txt, size_pt=9.0, color=RGBColor(0x1F, 0x29, 0x37))

    # 6. Body summary paragraphs
    for i, para_txt in enumerate(article.summary_paragraphs):
        p_body = doc.add_paragraph()
        p_body.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        p_body.paragraph_format.space_before = Pt(10 if i == 0 else 5)
        p_body.paragraph_format.space_after = Pt(4)
        p_body.paragraph_format.line_spacing = 1.18
        rbody = p_body.add_run(para_txt)
        _style_run(rbody, size_pt=9.6, color=RGBColor(0x1F, 0x29, 0x37))

    # 7. Footer back-to-TOC link
    p_back = doc.add_paragraph()
    p_back.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_back.paragraph_format.space_before = Pt(8)
    p_back.paragraph_format.space_after = Pt(0)
    _add_internal_link(
        p_back,
        anchor="muc_luc",
        text="↑ Quay lại Mục lục",
        color_hex="64748B",
        size_pt=8.2,
        bold=False,
    )

    if not is_last:
        doc.add_page_break()


def build_digest_docx(articles: list[Article], output_path: str | Path) -> Path:
    """Build the complete CafeBiz Digest .docx and save it to output_path."""
    generated_at = datetime.now(VN_TZ)
    doc = Document()

    # Configure A4 page with balanced margins so every article fits nicely on 1 page
    section = doc.sections[0]
    section.page_width = Inches(8.27)
    section.page_height = Inches(11.69)
    section.top_margin = Inches(0.6)
    section.bottom_margin = Inches(0.5)
    section.left_margin = Inches(0.65)
    section.right_margin = Inches(0.65)
    section.header_distance = Inches(0.28)
    section.different_first_page_header_footer = True

    content_width_in = 8.27 - 0.65 - 0.65  # ~6.97 inches

    _setup_running_header(section, len(articles))

    # Base Normal style
    normal = doc.styles["Normal"]
    normal.font.name = FONT_NAME
    normal.font.size = Pt(9.5)

    # Cover + clickable Table of Contents
    _build_toc_page(doc, articles, generated_at, content_width_in)

    # One page per article
    total = len(articles)
    for idx, art in enumerate(articles, start=1):
        _build_article_page(
            doc,
            article=art,
            idx=idx,
            total_count=total,
            content_width_in=content_width_in,
            is_last=(idx == total),
        )

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    logger.info("Saved digest docx to %s (%.2f MB)", out, out.stat().st_size / (1024 * 1024))
    return out
