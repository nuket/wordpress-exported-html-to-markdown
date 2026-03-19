# WordPress Blog → Markdown Converter

`convert.py` — a single-file Python script that batch-converts a WordPress blog export (static HTML files) to Markdown.

## Pipeline

1. **Input discovery** — recursively finds all `*.html` files in `blog-input/`, skipping month-level index pages (`YYYY/MM/index.html`)
2. **HTML parsing** (BeautifulSoup) — extracts title, date, categories, and post content from WordPress HTML structure
3. **Image handling** — unwraps linked thumbnails to full-size images, strips gallery divs down to plain `<img>` tags
4. **Preprocessing** — replaces Crayon Syntax Highlighter blocks with placeholders before handing to pandoc
5. **Pandoc conversion** — calls `pandoc --from=html --to=markdown` on the content HTML
6. **Post-processing pipeline** (11 steps):
   - Restore Crayon code blocks as backtick fences
   - Re-join word-wrapped links/images
   - Strip `<span>` tags inside fences
   - Fix blockquote artifacts between fences
   - Remove empty fences / trim blank lines inside fences
   - Remove WordPress `<!--more-->` artifacts
   - Word-wrap copyright/license comment blocks at 80 chars
   - Remove lone backslashes and trailing backslashes after formatting markers
   - Fix spacing around opening formatting markers (`**`, `*`, `_`, etc.)
   - Ensure blank line before headers
7. **YAML frontmatter** — outputs `title`, `date`, `tags` at the top of each `.md` file
8. **Parallel execution** — uses `ProcessPoolExecutor` with all CPU cores

## Usage

Place the WordPress static HTML export in `blog-input/`, then run:

```
python convert.py
```

Converted Markdown files are written to `blog-output/`, mirroring the input directory structure.
