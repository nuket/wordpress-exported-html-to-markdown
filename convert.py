#!/usr/bin/env python3
"""Convert WordPress blog HTML files to Markdown, preserving folder structure."""

import os
import re
import subprocess
import sys
import textwrap
from concurrent.futures import ProcessPoolExecutor, as_completed
from html import unescape
from pathlib import Path
from bs4 import BeautifulSoup

INPUT_DIR = Path("/home/max/blog-conversion/blog-input")
OUTPUT_DIR = Path("/home/max/blog-conversion/blog-output")


def preprocess_crayon(html: str) -> tuple[str, dict]:
    """Replace Crayon Syntax Highlighter blocks with unique placeholders.

    Returns the modified HTML and a dict mapping placeholder -> extracted code,
    so the caller can substitute backtick fences after pandoc runs.
    """
    pattern = re.compile(
        r'<!-- Crayon Syntax Highlighter.*?-->.*?<!-- \[Format Time:.*?\] -->',
        re.DOTALL,
    )
    code_map = {}

    def replace_block(match):
        block = match.group(0)
        textarea = re.search(r'<textarea[^>]*>(.*?)</textarea>', block, re.DOTALL)
        if textarea:
            code = textarea.group(1)
            while (unescaped := unescape(code)) != code:
                code = unescaped
            key = f'CRAYONPLACEHOLDER{len(code_map)}END'
            code_map[key] = code
            return key
        return ''

    processed = pattern.sub(replace_block, html)
    return processed, code_map


_COPYRIGHT_KEYWORDS = ['copyright', 'license', 'permission is hereby',
                       'redistribution', 'warranty', 'disclaimer',
                       'all rights reserved']


def _wrap_copyright_block(content: str) -> str:
    """Word-wrap long lines inside a single comment block at 80 characters."""
    if not any(kw in content.lower() for kw in _COPYRIGHT_KEYWORDS):
        return content
    lines = content.split('\n')
    result = []
    for line in lines:
        if len(line) <= 80:
            result.append(line)
            continue
        stripped = line.lstrip()
        indent = line[:len(line) - len(stripped)]
        if stripped.startswith('* '):
            initial  = indent + '* '
            subsequent = indent + '  '
            text = stripped[2:]
        elif stripped.startswith('// '):
            initial = subsequent = indent + '// '
            text = stripped[3:]
        elif stripped.startswith('# '):
            initial = subsequent = indent + '# '
            text = stripped[2:]
        else:
            initial = subsequent = indent
            text = stripped
        result.append(textwrap.fill(text, width=80, initial_indent=initial,
                                    subsequent_indent=subsequent))
    return '\n'.join(result)


def postprocess_copyright_wrapping(markdown: str) -> str:
    """Wrap long lines in copyright/license comment blocks inside code blocks."""
    def process_code_block(match):
        opening, code, closing = match.group(1), match.group(2), match.group(3)
        code = re.sub(r'/\*.*?\*/', lambda m: _wrap_copyright_block(m.group(0)),
                      code, flags=re.DOTALL)
        code = re.sub(r'""".*?"""', lambda m: _wrap_copyright_block(m.group(0)),
                      code, flags=re.DOTALL)
        return f'{opening}{code}{closing}'

    return re.sub(r'(```[^\n]*\n)(.*?)(```)', process_code_block, markdown,
                  flags=re.DOTALL)


def rejoin_broken_links(markdown: str) -> str:
    """Re-join link/image text that pandoc word-wrapped across lines."""
    lines = markdown.split('\n')
    result = []
    in_code_block = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith('```'):
            in_code_block = not in_code_block
            result.append(line)
            i += 1
            continue
        if in_code_block:
            result.append(line)
            i += 1
            continue
        # While there is an unclosed [ on the current line, join the next line
        while i + 1 < len(lines) and re.search(r'\[[^\]]*$', line):
            i += 1
            line = line + ' ' + lines[i]
        result.append(line)
        i += 1
    return '\n'.join(result)


def rejoin_broken_parens(markdown: str) -> str:
    """Re-join parenthesized content that pandoc word-wrapped across lines."""
    lines = markdown.split('\n')
    result = []
    in_code_block = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith('```'):
            in_code_block = not in_code_block
            result.append(line)
            i += 1
            continue
        if in_code_block:
            result.append(line)
            i += 1
            continue
        while i + 1 < len(lines) and line.count('(') > line.count(')'):
            i += 1
            line = line + ' ' + lines[i]
        result.append(line)
        i += 1
    return '\n'.join(result)


def postprocess_html_in_fences(markdown: str) -> str:
    """Strip span style tags from inside backtick code fences."""
    def strip_spans(match):
        opening, code, closing = match.group(1), match.group(2), match.group(3)
        code = re.sub(r'<span[^>]*>|</span>', '', code)
        return f'{opening}{code}{closing}'

    return re.sub(r'(```[^\n]*\n)(.*?)(```)', strip_spans, markdown, flags=re.DOTALL)


def postprocess_opening_marker_spacing(markdown: str) -> str:
    """Remove whitespace/newlines between an opening formatting marker and its content."""
    lines = markdown.split('\n')
    result = []
    in_fence = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith('```'):
            in_fence = not in_fence
            result.append(line)
            i += 1
            continue
        if in_fence:
            result.append(line)
            i += 1
            continue
        # Join when a line ends with (or is) an opening marker with nothing after it
        if i + 1 < len(lines) and re.search(r'(?:^|(?<=\s))(\*\*|\*|~~|__|_)$', line):
            i += 1
            line = line + lines[i]
        # Join when a line ends with \ and the next line is a lone closing marker
        if i + 1 < len(lines) and line.endswith('\\') and re.fullmatch(r'\*\*|\*|~~|__|_', lines[i + 1].strip()):
            line = line[:-1].rstrip()
            i += 1
            line = line + lines[i]
        # Strip inline whitespace between opening marker and content on the same line
        line = re.sub(r'((?:^|(?<=\s))(?:\*\*|\*|~~|__|_))[ \t]+', r'\1', line)
        result.append(line)
        i += 1
    return '\n'.join(result)



def postprocess_template_tags(markdown: str) -> str:
    """Escape Mustache/Handlebars/Nunjucks template tags so Nunjucks doesn't process them."""
    markdown = markdown.replace('{{', '{{ "{{" }}')
    markdown = markdown.replace('{%', '{{ "{%" }}')
    markdown = markdown.replace('{#', '{{ "{#" }}')
    return markdown


def postprocess_header_spacing(markdown: str) -> str:
    """Ensure every markdown header has a blank line before it."""
    lines = markdown.split('\n')
    result = []
    in_fence = False
    for i, line in enumerate(lines):
        if line.startswith('```'):
            in_fence = not in_fence
        if not in_fence and line.startswith('#') and i > 0 and result and result[-1].strip():
            result.append('')
        result.append(line)
    return '\n'.join(result)


def postprocess_lone_backslashes(markdown: str) -> str:
    """Remove lines consisting only of a backslash (outside code fences)."""
    lines = markdown.split('\n')
    result = []
    in_fence = False
    for line in lines:
        if line.startswith('```'):
            in_fence = not in_fence
        if not in_fence and re.fullmatch(r'\s*\\\s*', line):
            continue
        result.append(line)
    return '\n'.join(result)


def postprocess_fence_annotations(markdown: str) -> str:
    """Strip pandoc attribute annotations from code fence opening lines."""
    return re.sub(r'^(>?\s*```)\s*\{[^}]*\}', r'\1', markdown, flags=re.MULTILINE)


def postprocess_empty_fences(markdown: str) -> str:
    """Remove code fences that contain only whitespace."""
    return re.sub(r'```[^\n]*\n\s*```\n?', '', markdown)


def postprocess_fence_leading_trailing_blanks(markdown: str) -> str:
    """Remove leading and trailing blank/whitespace-only lines inside code fences."""
    def strip_blanks(match):
        opening, code, closing = match.group(1), match.group(2), match.group(3)
        # Split, drop leading/trailing lines that are empty or whitespace-only
        # (including blockquote-prefixed blank lines like "> ")
        lines = code.split('\n')
        while lines and not lines[0].strip(' \t\r\xa0>'):
            lines.pop(0)
        while lines and not lines[-1].strip(' \t\r\xa0>'):
            lines.pop()
        return f'{opening}{chr(10).join(lines)}\n{closing}'

    return re.sub(r'(```[^\n]*\n)(.*?)(```)', strip_blanks, markdown, flags=re.DOTALL)


def postprocess_blockquote_between_fences(markdown: str) -> str:
    """Remove stray blockquote markers left between consecutive code fences."""
    return re.sub(r'(```\n)(?:>[ \t]*\n)+(\s*```)', r'\1\n\2', markdown)


def postprocess_inpage_anchors(markdown: str) -> str:
    """Remove in-page anchor spans and links that break Nunjucks templating."""
    # []{#id} or [text]{#id} — anchor spans
    markdown = re.sub(r'\[[^\]]*\]\{#[^}]*\}', '', markdown)
    # [text](#id) — in-page anchor links
    markdown = re.sub(r'\[[^\]]*\]\(#[^)]*\)', '', markdown)
    return markdown


def postprocess_more_links(markdown: str) -> str:
    """Remove WordPress 'more' tag artifacts from converted markdown."""
    # Empty anchor spans: []{#more-123}
    markdown = re.sub(r'\[\]\{#more-\d+\}\n?', '', markdown)
    # "Continue reading" links: [Continue reading [Title]{.screen-reader-text}](url#more-123){.more-link}
    markdown = re.sub(r'\[Continue reading \[.*?\]\{\.screen-reader-text\}\]\([^)]*#more-\d+\)\{\.more-link\}\n?', '', markdown)
    return markdown


def postprocess_crayon(markdown: str, code_map: dict) -> str:
    """Replace placeholders inserted by preprocess_crayon with backtick code blocks."""
    for key, code in code_map.items():
        fence = f'```\n{code.strip()}\n```'
        # Pandoc wraps blockquote content with "> "; strip that prefix if present
        markdown = markdown.replace(f'> {key}', fence)
        markdown = markdown.replace(key, fence)
    return markdown


def html_to_markdown(html_content: str) -> str:
    """Convert HTML string to Markdown using pandoc."""
    result = subprocess.run(
        ["pandoc", "--from=html", "--to=markdown", "--wrap=auto", "--columns=100", "-"],
        input=html_content,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def extract_post_data(soup: BeautifulSoup) -> dict:
    """Extract title, date, and content from a WordPress page."""
    data = {}

    # Title: prefer entry-title h1/h2, fall back to <title> tag
    entry_title = soup.find(class_="entry-title")
    if entry_title:
        data["title"] = entry_title.get_text(strip=True)
    else:
        title_tag = soup.find("title")
        if title_tag:
            # Strip " - vilimblog" suffix
            title = title_tag.get_text(strip=True)
            data["title"] = title.replace(" - vilimblog", "").strip()

    # Date
    time_tag = soup.find("time", class_="entry-date")
    if time_tag:
        data["date"] = time_tag.get("datetime", "").split("T")[0]

    # Categories
    _TECH_TAGS = {
        "#FirstWorldProblems", "3D Printing", "Android", "Arduino", "CSS",
        "Django", "ESP8266", "Hardware Hacks", "Localization", "Mechanical",
        "Python", "Riotboard", "Startups", "emacs",
    }
    _FOOD_TAGS = {"Brewing"}
    _UNCATEGORIZED_TAGS = {"Quiz"}
    cat_links = soup.find(class_="cat-links")
    if cat_links:
        cats = [a.get_text(strip=True) for a in cat_links.find_all("a")]
        cats = ["Tech" if c in _TECH_TAGS else "Food" if c in _FOOD_TAGS else "Uncategorized" if c in _UNCATEGORIZED_TAGS else c for c in cats]
        seen = set()
        cats = [c for c in cats if not (c in seen or seen.add(c))]
        if "Tech" in cats:
            cats = ["Tech"]
        if cats:
            data["tags"] = cats

    # Replace gallery divs with plain img tags pointing to full-size images
    for gallery in soup.find_all("div", id=re.compile(r'^gallery-')):
        imgs = []
        for figure in gallery.find_all("figure", class_="gallery-item"):
            a = figure.find("a")
            img_tag = figure.find("img")
            if a and img_tag:
                full_src = a.get("href", "")
                alt = img_tag.get("alt", "") or a.get("title", "")
                p = soup.new_tag("p")
                p.append(soup.new_tag("img", src=full_src, alt=alt))
                imgs.append(p)
        gallery.replace_with(*imgs if imgs else [""])

    # Unwrap image links: <a href="full"><img src="thumb"></a> → <img src="full">
    for a in soup.find_all("a", href=True):
        children = [c for c in a.children if not (isinstance(c, str) and not c.strip())]
        if len(children) == 1 and getattr(children[0], 'name', None) == 'img':
            img = children[0]
            img['src'] = a['href']
            a.replace_with(img)

    # Convert figure tags to plain img + caption paragraph
    for figure in soup.find_all("figure"):
        img = figure.find("img")
        if not img:
            continue
        figcaption = figure.find("figcaption")
        img.extract()
        if figcaption:
            caption_text = figcaption.get_text(strip=True)
            if caption_text:
                # Wrap img and caption in one <p> with <br> so pandoc emits
                # them as consecutive lines (no blank line / paragraph gap).
                p = soup.new_tag("p")
                p.append(img)
                p.append(soup.new_tag("br"))
                p.append(caption_text)
                figure.replace_with(p)
                continue
        figure.replace_with(img)

    # Keep only essential attributes on img tags
    for img in soup.find_all("img"):
        img.attrs = {k: v for k, v in img.attrs.items()
                     if k in ("src", "alt")}

    # Content: prefer entry-content div (use inner HTML to avoid wrapper div)
    content_div = soup.find(class_="entry-content")
    if content_div:
        data["content_html"] = content_div.decode_contents()
    else:
        # Fall back to site-content or main
        site_content = soup.find(id="content") or soup.find("main") or soup.find("body")
        data["content_html"] = site_content.decode_contents() if site_content else ""

    return data


def build_frontmatter(data: dict) -> str:
    """Build YAML frontmatter string."""
    lines = ["---"]
    if "title" in data:
        # Escape quotes in title
        title = data["title"].replace('"', '\\"')
        lines.append(f'title: "{title}"')
    if "date" in data:
        lines.append(f'date: {data["date"]}')
    lines.append('author: "Max Vilimpoc"')
    if "tags" in data:
        cats = ", ".join(f'"{c}"' for c in data["tags"])
        lines.append(f"tags: [{cats}]")
    lines.append("---")
    return "\n".join(lines)


def convert_file(input_path: Path, output_path: Path) -> None:
    """Convert a single HTML file to Markdown."""
    html = input_path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")

    data = extract_post_data(soup)

    if "date" not in data:
        rel_parts = input_path.relative_to(INPUT_DIR).parts
        if len(rel_parts) >= 3 and rel_parts[0].isdigit() and rel_parts[1].isdigit() and rel_parts[2].isdigit():
            data["date"] = f"{rel_parts[0]}-{rel_parts[1]}-{rel_parts[2]}"

    if not data.get("content_html"):
        print(f"  SKIP (no content): {input_path.relative_to(INPUT_DIR)}")
        return

    try:
        processed_html, code_map = preprocess_crayon(data["content_html"])
        markdown_body = postprocess_crayon(html_to_markdown(processed_html), code_map)
        markdown_body = rejoin_broken_links(markdown_body)
        markdown_body = rejoin_broken_parens(markdown_body)
        markdown_body = postprocess_html_in_fences(markdown_body)
        markdown_body = postprocess_fence_annotations(markdown_body)
        markdown_body = postprocess_blockquote_between_fences(markdown_body)
        markdown_body = postprocess_empty_fences(markdown_body)
        markdown_body = postprocess_fence_leading_trailing_blanks(markdown_body)
        markdown_body = postprocess_inpage_anchors(markdown_body)
        markdown_body = postprocess_more_links(markdown_body)
        markdown_body = postprocess_copyright_wrapping(markdown_body)
        markdown_body = postprocess_lone_backslashes(markdown_body)
        markdown_body = postprocess_opening_marker_spacing(markdown_body)
        markdown_body = postprocess_header_spacing(markdown_body)
        markdown_body = postprocess_template_tags(markdown_body)
    except subprocess.CalledProcessError as e:
        print(f"  ERROR converting {input_path}: {e.stderr}")
        return

    parts = []
    frontmatter = build_frontmatter(data)
    parts.append(frontmatter)
    parts.append("")
    parts.append(markdown_body.strip())
    parts.append("")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(parts), encoding="utf-8")
    return data.get("tags", [])


def _convert_task(args: tuple) -> tuple[str, str | None, list]:
    """Worker function for parallel conversion. Returns (rel_path, error_or_None, tags)."""
    input_path, output_path = args
    try:
        tags = convert_file(Path(input_path), Path(output_path))
        return (input_path, None, tags)
    except Exception as e:
        return (input_path, str(e), [])


def main():
    html_files = sorted(INPUT_DIR.rglob("*.html"))
    total = len(html_files)
    print(f"Found {total} HTML files to convert.")

    tasks = []
    for input_path in html_files:
        rel = input_path.relative_to(INPUT_DIR)
        parts = rel.parts
        # Skip root index and listing pages
        if rel == Path("index.html") or parts[0] in ("author", "category", "tag"):
            continue
        if "page" in parts:
            continue
        # Skip month-level index pages: YYYY/MM/index.html
        if (len(parts) == 3 and parts[2] == "index.html"
                and parts[0].isdigit() and parts[1].isdigit()):
            continue
        output_path = OUTPUT_DIR / rel.with_suffix(".md")
        tasks.append((str(input_path), str(output_path)))

    completed = 0
    all_tags: set[str] = set()
    workers = os.cpu_count() or 4
    with ProcessPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(_convert_task, t): t for t in tasks}
        for future in as_completed(futures):
            completed += 1
            input_path, error, tags = future.result()
            rel = Path(input_path).relative_to(INPUT_DIR)
            if error:
                print(f"[{completed}/{total}] ERROR {rel}: {error}")
            else:
                print(f"[{completed}/{total}] {rel}")
            all_tags.update(tags)

    print(f"\nDone. Output in: {OUTPUT_DIR}")
    print(f"\nAll tags ({len(all_tags)}):")
    for tag in sorted(all_tags):
        print(f"  {tag}")


if __name__ == "__main__":
    main()
