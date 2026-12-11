"""Content-type sniffing and URL handling for fetched documents."""

import re
from urllib.parse import urljoin, urlparse


def sniff_content_type(content: bytes) -> str | None:
    """Detect content type from magic bytes. Returns None if unknown."""
    # EPUB: ZIP with uncompressed mimetype file containing "application/epub+zip" per spec
    if content[:2] == b"PK" and b"application/epub+zip" in content[:100]:
        return "application/epub+zip"
    if content.startswith(b"%PDF"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    head = content[:1024].lstrip()
    if head.startswith((b"<!DOCTYPE", b"<html", b"<HTML")):
        return "text/html"
    return None


# [text](destination "title"), the title in any CommonMark form: "…", '…' or (…)
_LINK = (
    r"""\[(?P<text>[^\]]*)\]\((?P<url>(?:\\.|[^()\\]|\([^()]*\))+?)(?P<title>\s+(?:"[^"]*"|'[^']*'|\([^()]*\)))?\s*\)"""
)

# What the markdown parser keeps verbatim, so a link inside it is no link: an escape (so \$ opens
# nothing), fenced code, a code span, and TeX as dollarmath reads it, $$display$$ or $inline$ within
# one paragraph.
_VERBATIM = (
    r"""\\."""
    r"""|(?ms:^ {0,3}(?P<fence>`{3,}|~{3,}).*?^ {0,3}(?P=fence))"""
    r"""|(?P<ticks>`+)(?:[^\n]|\n(?![ \t]*\n))+?(?<!`)(?P=ticks)(?!`)"""
    r"""|\$\$(?s:.+?)\$\$"""
    r"""|\$(?:\\.|[^$\\\n]|\n(?![ \t]*\n))+?\$"""
)


def resolve_relative_urls(markdown: str, base_url: str) -> str:
    """Resolve relative URLs in markdown images and links to absolute URLs.

    Converted webpages keep their URLs as-is. Relative paths
    like `/images/foo.png` would resolve to Yapit's domain when rendered in the browser.
    This function resolves them to absolute URLs using the source webpage's URL.

    Also:
    - Encodes spaces in URLs since markdown parsers don't handle unencoded spaces
    - Converts same-page links (https://site.com/page/#section) to anchor links (#section)
    """
    parsed_base = urlparse(base_url)
    base_without_fragment = f"{parsed_base.scheme}://{parsed_base.netloc}{parsed_base.path}"
    base_normalized = base_without_fragment.rstrip("/")

    def resolve(match: re.Match) -> str:
        if match.group("verbatim"):
            return match.group("verbatim")
        is_image = bool(match.group("bang"))
        text, url, title = match.group("text"), match.group("url").strip(), match.group("title") or ""
        url_encoded = url.replace(" ", "%20")

        if url.startswith(("#", "data:")):
            prefix = "!" if is_image else ""
            return f"{prefix}[{text}]({url_encoded}{title})"

        # Check if it's an absolute URL pointing to same page with fragment
        if url.startswith(("http://", "https://")):
            parsed = urlparse(url)
            url_without_fragment = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
            if url_without_fragment == base_normalized and parsed.fragment:
                # Same page anchor - convert to just the fragment
                return f"[{text}](#{parsed.fragment}{title})"
            # Different page - keep as external link
            prefix = "!" if is_image else ""
            return f"{prefix}[{text}]({url_encoded}{title})"

        # Relative URL - resolve against base
        resolved = urljoin(base_url, url_encoded)
        # Check if resolved URL points to same page (for relative anchors like /page/#section)
        parsed_resolved = urlparse(resolved)
        resolved_without_fragment = f"{parsed_resolved.scheme}://{parsed_resolved.netloc}{parsed_resolved.path}".rstrip(
            "/"
        )
        if resolved_without_fragment == base_normalized and parsed_resolved.fragment:
            return f"[{text}](#{parsed_resolved.fragment}{title})"
        prefix = "!" if is_image else ""
        return f"{prefix}[{text}]({resolved}{title})"

    markdown = re.sub(f"(?P<verbatim>{_VERBATIM})|(?P<bang>!)?{_LINK}", resolve, markdown)

    # HTML <img> tags → markdown image syntax (our parser handles ![alt](url) but not <img>)
    def img_to_markdown(match: re.Match) -> str:
        url = match.group(1) or match.group(2) or match.group(3)
        alt = ""
        alt_match = re.search(r'alt=(?:"([^"]*)"|\'([^\']*)\'|(\S+))', match.group(0))
        if alt_match:
            alt = alt_match.group(1) or alt_match.group(2) or alt_match.group(3) or ""
        if not url.startswith(("http://", "https://", "data:")):
            url = urljoin(base_url, url.replace(" ", "%20"))
        return f"![{alt}]({url})"

    markdown = re.sub(
        r"<img\s[^>]*?src=(?:\"([^\"]+)\"|'([^']+)'|([^\s>]+))[^>]*?>",
        img_to_markdown,
        markdown,
    )
    return markdown
