import os
import re
import glob
import fitz  # PyMuPDF
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

SUBJECTS = {
    "1_Algebra": "S6M5_Algebra.pdf",
    "2_Geometry": "S6M5_Geometry.pdf",
    "3_Stochastics": "S6M5_Stochastics.pdf",
}

ROMAN = ["I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"]

def build_subject_pdfs(book_dir="docs", target_base=None):
    if target_base is None:
        target_base = os.path.expanduser("~/Documents/Math Notes/Curriculum/S6M5_Quarto")

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()

        for folder, master_pdf_name in SUBJECTS.items():
            html_files = sorted(glob.glob(os.path.join(book_dir, folder, "*", "ch*.html")))
            if not html_files:
                continue

            out_folder = os.path.join(target_base, folder)
            os.makedirs(out_folder, exist_ok=True)
            master_pdf_path = os.path.join(out_folder, master_pdf_name)

            merged_doc = fitz.open()
            toc_entries = []

            for idx, html_path in enumerate(html_files):
                abs_url = "file://" + os.path.abspath(html_path)
                page.goto(abs_url, wait_until="networkidle")

                # Wait for MathJax to finish typesetting
                page.evaluate("() => window.MathJax && MathJax.startup ? MathJax.startup.promise : Promise.resolve()")
                page.wait_for_timeout(400)

                # Inject an invisible, 1px transparent marker inside each numbered h2
                # so PyMuPDF finds the exact page after print reflow with 100% accuracy
                sections = page.evaluate("""() => {
                    const results = [];
                    const headings = document.querySelectorAll('main.content h2');
                    headings.forEach((h2, i) => {
                        if (h2.closest('#TOC')) return;
                        const text = h2.innerText.replace(/\\s+/g, ' ').trim();
                        const m = text.match(/^(\\d+)\\.?\\s+(.*)$/);
                        if (!m) return;
                        const secNum = parseInt(m[1], 10);
                        const cleanName = String(secNum).padStart(2, '0') + ' ' + m[2];
                        const tag = `@@SEC_${String(secNum).padStart(2, '0')}@@`;
                        const span = document.createElement('span');
                        span.textContent = tag;
                        span.style.cssText = 'font-size:1px;color:transparent;position:absolute;left:0;top:0;';
                        h2.style.position = 'relative';
                        h2.prepend(span);
                        results.push({ tag, cleanName });
                    });
                    return results;
                }""")

                temp_pdf = html_path + ".tmp.pdf"
                page.pdf(
                    path=temp_pdf,
                    format="A4",
                    print_background=True,
                    margin={"top": "15mm", "bottom": "15mm", "left": "14mm", "right": "14mm"},
                )

                chap_doc = fitz.open(temp_pdf)
                start_page = len(merged_doc) + 1  # 1-based page number for PyMuPDF TOC

                roman_num = ROMAN[idx] if idx < len(ROMAN) else str(idx + 1)
                toc_entries.append([1, f"Part {roman_num}", start_page])

                # Map each @@SEC_XX@@ tag to its exact PDF page
                tag_to_page = {}
                for pno in range(len(chap_doc)):
                    page_text = chap_doc[pno].get_text("text")
                    for sec in sections:
                        if sec["tag"] in page_text and sec["tag"] not in tag_to_page:
                            tag_to_page[sec["tag"]] = start_page + pno

                for sec in sections:
                    sec_page = tag_to_page.get(sec["tag"], start_page)
                    toc_entries.append([2, sec["cleanName"], sec_page])

                merged_doc.insert_pdf(chap_doc)
                chap_doc.close()
                os.remove(temp_pdf)

            if len(merged_doc) > 0:
                merged_doc.set_toc(toc_entries)
                merged_doc.save(master_pdf_path)
                print(f"✅ Built {master_pdf_name} ({len(merged_doc)} pages) -> {out_folder}")
            merged_doc.close()

        browser.close()

if __name__ == "__main__":
    build_subject_pdfs()
