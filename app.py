#!/usr/bin/env python3
"""
EFFector .eml Converter — Streamlit Web App
Upload an EFFector .eml file and download plain text and HTML fragment outputs.
"""

import copy
import email
import json
import re
import tempfile
import textwrap
import urllib.parse
from email import policy
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import streamlit as st
from bs4 import BeautifulSoup


# ─────────────────────────────────────────────────────────────
# Shared: URL unwrapping
# ─────────────────────────────────────────────────────────────

def unwrap_url(href: str) -> str:
    if not href:
        return ""
    if "msdynmkt_target" in href:
        parsed = urlparse(href)
        qs = parse_qs(parsed.query)
        targets = qs.get("msdynmkt_target", [])
        if targets:
            try:
                target_data = json.loads(unquote(targets[0]))
                real = target_data.get("TargetUrl", "")
                if real:
                    return unquote(real)
            except (json.JSONDecodeError, KeyError):
                pass
    return href


# ═════════════════════════════════════════════════════════════
# PLAIN TEXT CONVERSION
# ═════════════════════════════════════════════════════════════

DIVIDER = ": . : . : . : . : . : . : . : . : . : . : . : . : . : . :"

EFF_ASCII_HEADER = """\
|  ____||  ____||  ____|___  __ | |_  ___  _ _
|  ____||  ____|| ____|/ -_)/ _||  _|/ _  | '_|
|______||_|     |_|     ___| __|  __| ___/|_|"""


class EFFectorHTMLParser(HTMLParser):
    SKIP_TAGS = {"style", "script", "head"}
    BLOCK_TAGS = {"p", "div", "tr", "li", "h1", "h2", "h3", "h4", "h5",
                  "br", "hr", "td", "th", "section", "article", "header",
                  "footer", "blockquote"}

    def __init__(self):
        super().__init__()
        self.lines: list[str] = []
        self._buf: str = ""
        self._skip_depth: int = 0
        self._link_urls: list[str] = []
        self._pending_urls: list[str] = []
        self._in_link = False
        self._last_href = ""

    def _flush(self):
        text = self._buf.strip()
        if text:
            self.lines.append(text)
        self._buf = ""

    def _emit_pending_urls(self):
        for url in self._pending_urls:
            self.lines.append(url)
        self._pending_urls.clear()

    @staticmethod
    def _is_divider_element(tag: str, attrs_dict: dict) -> bool:
        if tag != "th":
            return False
        style = attrs_dict.get("style", "").replace(" ", "")
        return "border-top-style:solid" in style

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        attrs_dict = dict(attrs)
        if self._is_divider_element(tag, attrs_dict):
            self._flush()
            self._emit_pending_urls()
            self.lines.append(DIVIDER)
            return
        if tag == "a":
            href = unwrap_url(attrs_dict.get("href", ""))
            self._link_urls.append(href)
            self._last_href = href
            self._in_link = True
        elif tag in self.BLOCK_TAGS:
            self._flush()
            self._emit_pending_urls()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag == "a":
            if self._link_urls:
                url = self._link_urls.pop()
                if url and url.startswith("http"):
                    self._pending_urls.append(url)
            self._in_link = bool(self._link_urls)
        elif tag in self.BLOCK_TAGS:
            self._flush()
            self._emit_pending_urls()

    def handle_data(self, data):
        if self._skip_depth:
            return
        data = data.replace("\u200c", "").replace("\xa0", " ")
        self._buf += data

    def handle_entityref(self, name):
        pass

    def get_lines(self) -> list[str]:
        self._flush()
        self._emit_pending_urls()
        return self.lines


def clean_lines(raw_lines: list[str]) -> list[str]:
    cleaned = []
    prev_blank = False
    spacer_re = re.compile(r"^[\s\u200c\u00ad\u200b]*$")
    for line in raw_lines:
        line = line.strip()
        if spacer_re.match(line):
            if not prev_blank and cleaned:
                cleaned.append("")
                prev_blank = True
            continue
        if line == DIVIDER and cleaned and cleaned[-1] == DIVIDER:
            continue
        cleaned.append(line)
        prev_blank = (line == "")
    return cleaned


def dedupe_dividers(lines: list[str]) -> list[str]:
    result = []
    for line in lines:
        if line == DIVIDER and result and result[-1] == DIVIDER:
            continue
        result.append(line)
    return result


def build_header(subject: str, vol_issue: str, editor: str) -> list[str]:
    lines = [EFF_ASCII_HEADER, ""]
    if vol_issue:
        lines.append(f"EFFector {vol_issue}  {editor}")
    lines += [
        "",
        "A Publication of the Electronic Frontier Foundation",
        "ISSN 1062-9424",
        "",
        "effector: n, Computer Sci. A device for producing a desired change.",
        "",
        DIVIDER,
        "",
    ]
    if subject:
        lines.append(subject)
        lines.append("")
    return lines


def extract_vol_issue(html_text: str) -> str:
    m = re.search(r"Volume\s+(\d+),\s+Issue\s+(\d+)", html_text, re.IGNORECASE)
    if m:
        return f"Vol. {m.group(1)}, No. {m.group(2)}"
    m = re.search(r"EFFector\s+(\d+)\.(\d+)", html_text, re.IGNORECASE)
    if m:
        return f"Vol. {m.group(1)}, No. {m.group(2)}"
    return ""


def convert_to_txt(eml_bytes: bytes) -> str:
    msg = email.message_from_bytes(eml_bytes, policy=policy.default)

    from email.header import decode_header, make_header
    subject_raw = msg.get("subject", "")
    subject = str(make_header(decode_header(subject_raw)))
    subject = re.sub(r"^\[.*?\]\s*", "", subject).strip()

    editor = msg.get("reply-to", msg.get("from", "editor@eff.org"))
    m = re.search(r"[\w.+-]+@[\w.-]+", editor)
    editor_email = m.group(0) if m else editor

    html_body = ""
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            html_body = part.get_content()
            break

    if not html_body:
        for part in msg.walk():
            if part.get_content_type() == "text/plain":
                return part.get_content()
        return ""

    parser = EFFectorHTMLParser()
    parser.feed(html_body)
    raw_lines = parser.get_lines()

    vol_issue = extract_vol_issue(html_body)
    lines = clean_lines(raw_lines)

    def is_redundant(line):
        if line == subject:
            return True
        if re.match(r"EFFector\s+\d+\.\d+\s*$", line):
            return True
        if re.match(r"EFFector\s+Volume\s+\d+,\s+Issue\s+\d+\s*$", line, re.IGNORECASE):
            return True
        return False

    lines = [l for l in lines if not is_redundant(l)]
    lines = dedupe_dividers(lines)

    header = build_header(subject, vol_issue, editor_email)
    all_lines = header + lines

    output_lines = []
    for line in all_lines:
        if line.startswith("http") or line == DIVIDER or not line or line.startswith("|"):
            output_lines.append(line)
        else:
            output_lines.append(textwrap.fill(line, width=72,
                                               break_long_words=False,
                                               break_on_hyphens=False))

    spaced = []
    for i, line in enumerate(output_lines):
        spaced.append(line)
        if line and (i + 1 >= len(output_lines) or output_lines[i + 1] != ""):
            spaced.append("")

    final = []
    prev_blank = False
    for line in spaced:
        if line == "":
            if not prev_blank:
                final.append(line)
            prev_blank = True
        else:
            final.append(line)
            prev_blank = False

    return "\n".join(final)


# ═════════════════════════════════════════════════════════════
# HTML FRAGMENT CONVERSION
# ═════════════════════════════════════════════════════════════

LI_STYLE = (
    "margin-left:40px; padding:0; line-height:1.4; "
    "font-family:Lato,'Trebuchet MS',sans-serif; font-size:16px; "
    "color:#000; font-weight:400; text-align:left"
)

UNSUBSCRIBE_URL = (
    "https://assets-usa.mkt.dynamics.com/94400758-7964-ef11-a66d-6045bd003934"
    "/digitalassets/standaloneforms/4a1a4f18-6a86-ef11-ac21-0022480ae97e"
)
OPT_OUT_URL = UNSUBSCRIBE_URL


def extract_html_from_bytes(eml_bytes: bytes) -> str:
    msg = email.message_from_bytes(eml_bytes)
    for part in msg.walk():
        if part.get_content_type() == "text/html":
            charset = part.get_content_charset() or "utf-8"
            return part.get_payload(decode=True).decode(charset)
    raise ValueError("No text/html part found in the .eml file.")


def transform_tag(tag) -> None:
    if not hasattr(tag, "attrs"):
        return
    if "class" in tag.attrs:
        tag["class"] = ["x_" + c for c in tag["class"]]
    if "style" in tag.attrs:
        tag["style"] = re.sub(r";(?! )", "; ", tag["style"])
    name = getattr(tag, "name", None)
    if name == "li":
        tag["style"] = LI_STYLE
    if name == "b" and not tag.get("style"):
        tag["style"] = "font-weight:700"
    if name == "ol":
        current = tag.get("style", "")
        if "list-style-type" not in current:
            tag["style"] = (current.rstrip("; ") + "; list-style-type:disc").lstrip("; ")
    if name == "i" and not tag.get("style"):
        tag["style"] = "font-style: italic;"
    for child in tag.children:
        transform_tag(child)


def apply_string_rules(html: str) -> str:
    html = re.sub(r"<h1(\s)", r"<h2\1", html)
    html = html.replace("</h1>", "</h2>")
    html = html.replace("line-height:inherit; ", "")
    html = re.sub(
        r'<div style="background-color:transparent; margin:0 20px 0 30px">'
        r'(<h5 style="[^"]*?)margin-bottom:15px;( text-align)',
        r'<div style="background-color:transparent;">\1margin:0 20px 0 30px;\2',
        html
    )
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a"):
        for attr in ("href", "title"):
            val = a.get(attr, "")
            if "mkt.dynamics.com" in val:
                a[attr] = unwrap_url(val)
        text = a.get_text().strip().lower()
        if "unsubscribe" in text:
            a["href"] = UNSUBSCRIBE_URL
            if "title" in a.attrs:
                a["title"] = UNSUBSCRIBE_URL
        elif "opt out" in text or "opt-out" in text:
            a["href"] = OPT_OUT_URL
            if "title" in a.attrs:
                a["title"] = OPT_OUT_URL
    return str(soup)


def convert_to_html(eml_bytes: bytes) -> str:
    raw_html = extract_html_from_bytes(eml_bytes)
    soup = BeautifulSoup(raw_html, "html.parser")

    wrap_sections = soup.find_all("div", class_="wrap-section")
    if not wrap_sections:
        raise ValueError("No 'wrap-section' divs found. This .eml may not match the expected template structure.")

    output_parts = []
    for section in wrap_sections:
        col = section.find(class_="columnContainer")
        if col is None:
            continue
        children = [c for c in col.children if hasattr(c, "name") and c.name]
        for child in children:
            element = copy.copy(child)
            transform_tag(element)
            output_parts.append(str(element))

    return apply_string_rules("".join(output_parts))


# ═════════════════════════════════════════════════════════════
# STREAMLIT UI
# ═════════════════════════════════════════════════════════════

st.set_page_config(
    page_title="EFFector EML Converter",
    page_icon="📧",
    layout="centered",
)

st.title("📧 EFFector EML Converter")
st.markdown(
    "Upload an EFFector `.eml` file to convert it to **plain text** and **HTML fragment** outputs."
)

uploaded_file = st.file_uploader("Choose an .eml file", type=["eml"])

if uploaded_file is not None:
    eml_bytes = uploaded_file.read()
    stem = Path(uploaded_file.name).stem

    st.divider()

    col1, col2 = st.columns(2)

    # ── Plain text ──────────────────────────────────────────
    with col1:
        st.subheader("Plain Text")
        with st.spinner("Converting to plain text…"):
            try:
                txt_content = convert_to_txt(eml_bytes)
                st.success("✓ Converted successfully")
                st.download_button(
                    label="⬇ Download plain text",
                    data=txt_content.encode("utf-8"),
                    file_name=f"{stem}plain.txt",
                    mime="text/plain",
                )
                with st.expander("Preview"):
                    st.text(txt_content[:3000] + ("…" if len(txt_content) > 3000 else ""))
            except Exception as e:
                st.error(f"Plain text conversion failed: {e}")

    # ── HTML fragment ───────────────────────────────────────
    with col2:
        st.subheader("HTML Fragment")
        with st.spinner("Converting to HTML…"):
            try:
                html_content = convert_to_html(eml_bytes)
                st.success("✓ Converted successfully")
                st.download_button(
                    label="⬇ Download HTML fragment",
                    data=html_content.encode("utf-8"),
                    file_name=f"{stem}html.txt",
                    mime="text/html",
                )
                with st.expander("Preview"):
                    st.code(html_content[:3000] + ("…" if len(html_content) > 3000 else ""), language="html")
            except Exception as e:
                st.error(f"HTML conversion failed: {e}")
