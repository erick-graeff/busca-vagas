"""Renderiza o currículo: Markdown (na convenção de domain/resume.py) -> HTML -> PDF.

O cabeçalho (nome, contato, links) vem de um JSON local e nunca passa pela IA. O HTML usa um
template com CSS próprio para impressão, em uma coluna e sem tabelas nem ícones, o que os
sistemas de triagem (ATS) leem melhor. O PDF é gerado pelo WeasyPrint.
"""

import html
import json
import re
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)")


class HtmlPdfRenderer:
    def __init__(self, contact: Mapping[str, Any], template: str | None = None, pdf: bool = True):
        self.contact = contact
        self.template = template or default_template()
        self.pdf = pdf

    @classmethod
    def from_files(cls, contact: Path, template: Path | None = None, pdf: bool = True) -> "HtmlPdfRenderer":
        data = json.loads(contact.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not data.get("name"):
            raise ValueError(f"{contact}: o contato precisa ser um objeto JSON com ao menos 'name'")
        return cls(data, template.read_text(encoding="utf-8") if template else None, pdf=pdf)

    def render(self, markdown: str, lang: str, out_stem: Path) -> list[Path]:
        out_stem.parent.mkdir(parents=True, exist_ok=True)
        md_path = out_stem.with_suffix(".md")
        html_path = out_stem.with_suffix(".html")
        md_path.write_text(markdown, encoding="utf-8")
        page = self.to_html(markdown, lang)
        html_path.write_text(page, encoding="utf-8")
        files = [md_path, html_path]
        if self.pdf:
            from weasyprint import HTML  # import tardio: pesado e só necessário aqui

            pdf_path = out_stem.with_suffix(".pdf")
            HTML(string=page, base_url=str(out_stem.parent)).write_pdf(pdf_path)
            files.append(pdf_path)
        return files

    def to_html(self, markdown: str, lang: str) -> str:
        headline, body = markdown_to_html(markdown)
        name = html.escape(self.contact["name"])
        values = {
            "{{lang}}": "pt-BR" if lang == "pt" else lang,
            "{{title}}": name,
            "{{header}}": self._header(headline),
            "{{body}}": body,
        }
        page = self.template
        for placeholder, value in values.items():
            page = page.replace(placeholder, value)
        return page

    def _header(self, headline: str) -> str:
        c = self.contact
        items = [html.escape(c[k]) for k in ("location", "phone") if c.get(k)]
        if c.get("email"):
            email = html.escape(c["email"])
            items.append(f'<a href="mailto:{email}">{email}</a>')
        for link in c.get("links") or []:
            url = html.escape(link.get("url", ""))
            label = html.escape(link.get("label") or _short_url(link.get("url", "")))
            items.append(f'<a href="{url}">{label}</a>')
        parts = [f'<h1 class="name">{html.escape(c["name"])}</h1>']
        if headline:
            parts.append(f'<p class="headline">{headline}</p>')
        if items:
            spans = [f'<span class="item">{item}</span>' for item in items]
            parts.append('<p class="contact">' + ' <span class="sep">·</span> '.join(spans) + "</p>")
        return "\n".join(parts)


def default_template() -> str:
    return resources.files("busca_vagas.templates").joinpath("curriculo.html").read_text("utf-8")


def markdown_to_html(markdown: str) -> tuple[str, str]:
    """Converte o Markdown do currículo. Devolve (título profissional, corpo em HTML)."""
    headline, out, paragraph, items = "", [], [], []

    def flush() -> None:
        if paragraph:
            out.append(f"<p>{inline(' '.join(paragraph))}</p>")
            paragraph.clear()
        if items:
            out.append("<ul>" + "".join(f"<li>{inline(i)}</li>" for i in items) + "</ul>")
            items.clear()

    for raw in markdown.splitlines():
        line = raw.strip()
        if not line:
            flush()
        elif line.startswith("### "):
            flush()
            out.append(entry_html(line[4:]))
        elif line.startswith("## "):
            flush()
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.startswith("# "):
            flush()
            headline = inline(line[2:])
        elif line.startswith(("- ", "* ")):
            if paragraph:
                flush()
            items.append(line[2:])
        elif items and raw.startswith((" ", "\t")):
            items[-1] += " " + line  # continuação de um item
        else:
            if items:
                flush()
            paragraph.append(line)
    flush()
    return headline, "\n".join(out)


def entry_html(text: str) -> str:
    """'Cargo | Empresa | Período' -> cabeçalho de entrada com o período à direita."""
    parts = [p.strip() for p in text.split("|")]
    if len(parts) >= 3:
        role, org, period = parts[0], " | ".join(parts[1:-1]), parts[-1]
        return (
            f'<div class="entry"><h3><span class="role">{inline(role)}</span>'
            f'<span class="org"> · {inline(org)}</span></h3>'
            f'<span class="period">{inline(period)}</span></div>'
        )
    if len(parts) == 2:
        return (
            f'<div class="entry"><h3><span class="role">{inline(parts[0])}</span></h3>'
            f'<span class="period">{inline(parts[1])}</span></div>'
        )
    return f'<div class="entry"><h3><span class="role">{inline(text)}</span></h3></div>'


def inline(text: str) -> str:
    text = html.escape(text, quote=False)
    text = _LINK.sub(lambda m: f'<a href="{html.escape(m.group(2))}">{m.group(1)}</a>', text)
    text = _BOLD.sub(r"<strong>\1</strong>", text)
    return _ITALIC.sub(r"<em>\1</em>", text)


def _short_url(url: str) -> str:
    return re.sub(r"^https?://(www\.)?", "", url).rstrip("/")
