import os
import re
import glob
import sys
import fitz  # PyMuPDF
from playwright.sync_api import sync_playwright

# ------------------------------------------------------------------
# CONFIGURATION & STYLING OVERRIDES FOR CLEAN PDF PRINTING
# ------------------------------------------------------------------
PRINT_CSS = """
  /* Hide web-only navigation and interactive chrome */
  #quarto-sidebar, .sidebar, #active-section-nav, #TOC,
  .section-footer, .quarto-page-breadcrumbs, nav.navbar,
  .quarto-title-meta, details > summary {
    display: none !important;
  }

  /* Force answer keys open so students get solutions in PDFs */
  details {
    display: block !important;
  }
  details > *:not(summary) {
    display: block !important;
  }

  /* Clean white page & ink-friendly blocks for PDF export */
  html, body, main.content, #quarto-document-content {
    background-color: #ffffff !important;
    color: #0f172a !important;
    margin: 0 !important;
    padding: 0 !important;
    max-width: 100% !important;
    width: 100% !important;
    display: block !important;
  }

  h1, h2, h3, h4, p, li, td, th {
    color: #0f172a !important;
  }

  .block-definition, .block-theorem, .block-example,
  .block-exercise, .block-preview, .block-attention,
  .block-solution, .visual-wrapper {
    background-color: #f8fafc !important;
    color: #0f172a !important;
  }

  .block-definition p, .block-theorem p, .block-example p,
  .block-exercise p, .block-preview p, .block-attention p,
  .block-solution p, .block-exercise li, .block-preview li, .block-attention li {
    color: #1e293b !important;
  }


  /* Prevent ugly mid-box page splits */
  .block-definition, .block-theorem, .block-example,
  .block-exercise, .block-preview, .block-attention,
  .visual-wrapper, table {
    break-inside: avoid !important;
    page-break-inside: avoid !important;
  }

  /* Subtle hidden anchor tag to track exact page numbers in merged PDF */
  .pdf-sec-marker {
    color: transparent !important;
    font-size: 1px !important;
    line-height: 1px !important;
    height: 1px !important;
    overflow: hidden !important;
    margin: 0 !important;
    padding: 0 !important;
  }

  @page {
    size: A4 portrait;
    margin: 12mm 12mm 14mm 12mm;
  }
"""

ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]


def sanitize_filename(name):
    m = re.match(r"^(\d+)\.\s*(.+)$", name.strip())
    if m:
        num = int(m.group(1))
        title = re.sub(r"[^\w\s-]", "", m.group(2)).strip()
        title = re.sub(r"[\s-]+", "_", title)
        return f"{num:02d}_{title}"
    clean = re.sub(r"[^\w\s-]", "", name.strip())
    return re.sub(r"[\s-]+", "_", clean)


def prepare_html_and_sections(html_path, out_folder, part_idx):
    """Reads rendered HTML, injects hidden page-tracking tags, and returns section metadata."""
    with open(html_path, "r", encoding="utf-8") as f:
        html = f.read()

    h2_pattern = re.compile(r"(<h2\b[^>]*>)(.*?)(</h2>)", re.DOTALL | re.IGNORECASE)
    sections = []
    counter = 0

    def replacer(match):
        nonlocal counter
        open_tag, inner_html, close_tag = match.groups()
        text = re.sub(r"<[^>]+>", "", inner_html).strip()
        if not text or "Chapter Contents" in text:
            return match.group(0)

        counter += 1
        tag = f"@@SEC_{part_idx}_{counter:02d}@@"
        clean_name = sanitize_filename(text)
        sections.append({
            "index": counter,
            "title": text,
            "cleanName": clean_name,
            "tag": tag,
            "openTag": open_tag,
            "innerHtml": inner_html,
            "closeTag": close_tag
        })
        marker = f'<div class="pdf-sec-marker">{tag}</div>'
        return f"{marker}{open_tag}{inner_html}{close_tag}"

    modified_html = h2_pattern.sub(replacer, html)
    return modified_html, sections


def extract_mathjax_scripts(full_html):
    """Extracts MathJax config and library <script> tags from the bottom of Quarto's <body>."""
    scripts = re.findall(r"<script\b[^>]*>.*?</script>", full_html, re.DOTALL | re.IGNORECASE)
    mj_scripts = [s for s in scripts if "mathjax" in s.lower()]
    return "\n".join(mj_scripts)


def render_html_string_to_pdf(page, html_str, base_dir, pdf_out_path):
    """Writes temporary HTML beside original so relative CSS/assets resolve, then prints PDF."""
    temp_html = os.path.join(base_dir, "_temp_print.html")
    with open(temp_html, "w", encoding="utf-8") as f:
        f.write(html_str)

    try:
        file_url = "file://" + os.path.abspath(temp_html)
        page.goto(file_url, wait_until="networkidle")
        page.wait_for_function("() => Boolean(window.MathJax && window.MathJax.typesetPromise)", timeout=15000)
        page.evaluate("async () => { await window.MathJax.typesetPromise(); }")
        page.wait_for_timeout(500)
        page.add_style_tag(content=PRINT_CSS)
        page.pdf(
            path=pdf_out_path,
            format="A4",
            print_background=True,
            margin={"top": "12mm", "bottom": "14mm", "left": "12mm", "right": "12mm"}
        )
    finally:
        if os.path.exists(temp_html):
            os.remove(temp_html)


def build_clean_chapter_html(full_html):
    """Wraps all chapter sections in the clean <main> shell with MathJax scripts preserved."""
    head_match = re.search(r"(<head\b.*?</head>)", full_html, re.DOTALL | re.IGNORECASE)
    head_html = head_match.group(1) if head_match else "<head><meta charset='utf-8'></head>"
    mj_html = extract_mathjax_scripts(full_html)

    main_match = re.search(
        r"(<div class=\"pdf-sec-marker\">@@SEC_.*?)(?=</main>)",
        full_html,
        re.DOTALL | re.IGNORECASE
    )
    body_html = main_match.group(1) if main_match else ""

    return f"""<!DOCTYPE html>
<html lang="en">
{head_html}
<body>
  <main class="content" id="quarto-document-content">
    {body_html}
  </main>
  {mj_html}
</body>
</html>"""


def build_section_only_html(full_html, target_sec):
    """Extracts just ONE specific H2 section with MathJax scripts preserved."""
    head_match = re.search(r"(<head\b.*?</head>)", full_html, re.DOTALL | re.IGNORECASE)
    head_html = head_match.group(1) if head_match else "<head><meta charset='utf-8'></head>"
    mj_html = extract_mathjax_scripts(full_html)

    pattern = re.compile(
        re.escape(f'<div class="pdf-sec-marker">{target_sec["tag"]}</div>') +
        r"(.*?)(?=<div class=\"pdf-sec-marker\">@@SEC_|</main>)",
        re.DOTALL | re.IGNORECASE
    )
    m = pattern.search(full_html)
    sec_body = m.group(1) if m else ""

    return f"""<!DOCTYPE html>
<html lang="en">
{head_html}
<body>
  <main class="content" id="quarto-document-content">
    {sec_body}
  </main>
  {mj_html}
</body>
</html>"""


def export_part(docs_part_dir, out_folder, merged_pdf_name):
    os.makedirs(out_folder, exist_ok=True)
    html_files = sorted(glob.glob(os.path.join(docs_part_dir, "*", "*.html")))

    if not html_files:
        print(f"⚠️  No rendered HTML chapters found in {docs_part_dir}")
        return

    merged_doc = fitz.open()
    toc_entries = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1100, "height": 900})

        for idx, html_path in enumerate(html_files):
            base_dir = os.path.dirname(html_path)
            chap_folder_name = os.path.basename(base_dir)
            print(f"📘 Processing chapter: {chap_folder_name}/{os.path.basename(html_path)}")
            modified_html, sections = prepare_html_and_sections(html_path, out_folder, idx + 1)

            # 1. Render clean full-chapter PDF for standalone chapter + merged book
            clean_chap_html = build_clean_chapter_html(modified_html)
            temp_pdf = os.path.join(out_folder, f"_temp_chap_{idx}.pdf")
            render_html_string_to_pdf(page, clean_chap_html, base_dir, temp_pdf)

            if os.path.exists(temp_pdf):
                chap_doc = fitz.open(temp_pdf)
                start_page = len(merged_doc) + 1

                roman_num = ROMAN[idx] if idx < len(ROMAN) else str(idx + 1)
                toc_entries.append([1, f"Part {roman_num}", start_page])

                tag_to_page = {}
                chap_toc = []
                for pno in range(len(chap_doc)):
                    page_text = chap_doc[pno].get_text("text")
                    for sec in sections:
                        if sec["tag"] in page_text and sec["tag"] not in tag_to_page:
                            tag_to_page[sec["tag"]] = start_page + pno
                            chap_toc.append([1, sec["cleanName"], pno + 1])

                for sec in sections:
                    sec_page = tag_to_page.get(sec["tag"], start_page)
                    toc_entries.append([2, sec["cleanName"], sec_page])

                chap_pdf_path = os.path.join(out_folder, f"{chap_folder_name}.pdf")
                if chap_toc:
                    chap_doc.set_toc(chap_toc)
                chap_doc.save(chap_pdf_path)
                print(f"📄 Built chapter PDF: {chap_folder_name}.pdf ({len(chap_doc)} pages)")

                merged_doc.insert_pdf(chap_doc)
                chap_doc.close()
                os.remove(temp_pdf)

            # 2. Export individual section PDFs into Part I / Part II / ... folders
            roman_num = ROMAN[idx] if idx < len(ROMAN) else str(idx + 1)
            part_folder = os.path.join(out_folder, f"Part {roman_num}")
            os.makedirs(part_folder, exist_ok=True)

            for sec in sections:
                sec_html = build_section_only_html(modified_html, sec)
                sec_pdf_path = os.path.join(part_folder, f"{sec['cleanName']}.pdf")
                render_html_string_to_pdf(page, sec_html, base_dir, sec_pdf_path)
                print(f"   ✅ Saved Part {roman_num}/{sec['cleanName']}.pdf")

        browser.close()

    if len(merged_doc) > 0:
        if toc_entries:
            merged_doc.set_toc(toc_entries)
        merged_path = os.path.join(out_folder, merged_pdf_name)
        merged_doc.save(merged_path)
        print(f"🎉 Built merged PDF with bookmarks: {merged_path} ({len(merged_doc)} pages)")
    merged_doc.close()

if __name__ == "__main__":
    if len(sys.argv) >= 4:
        export_part(sys.argv[1], sys.argv[2], sys.argv[3])
    else:
        base_out = os.path.expanduser("~/Documents/Math Notes/Curriculum/S6M5_Quarto")
        parts = [
            ("docs/1_Algebra", os.path.join(base_out, "1_Algebra"), "S6M5_Algebra.pdf"),
            ("docs/2_Geometry", os.path.join(base_out, "2_Geometry"), "S6M5_Geometry.pdf"),
            ("docs/3_Stochastics", os.path.join(base_out, "3_Stochastics"), "S6M5_Stochastics.pdf"),
        ]
        for docs_dir, out_dir, pdf_name in parts:
            if os.path.isdir(docs_dir):
                export_part(docs_dir, out_dir, pdf_name)
