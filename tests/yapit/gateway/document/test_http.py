"""What a fetched file is, read off its first bytes, and the pictures a page wrote as HTML."""

import pytest

from yapit.gateway.document.http import resolve_relative_urls, sniff_content_type


@pytest.mark.parametrize(
    ("content", "content_type"),
    [
        (b"PK\x03\x04" + b"\0" * 26 + b"mimetypeapplication/epub+zip", "application/epub+zip"),
        (b"PK\x03\x04" + b"\0" * 26 + b"word/document.xml", None),
        (b"%PDF-1.7", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n\0\0", "image/png"),
        (b"\xff\xd8\xff\xe0", "image/jpeg"),
        (b"GIF89a", "image/gif"),
        (b"RIFF\x10\0\0\0WEBPVP8 ", "image/webp"),
        (b"RIFF\x10\0\0\0WAVEfmt ", None),
        (b"\n  <!DOCTYPE html>", "text/html"),
        (b"Once upon a time", None),
    ],
)
def test_a_files_type_is_read_off_its_first_bytes(content, content_type):
    assert sniff_content_type(content) == content_type


@pytest.mark.parametrize(
    ("tag", "image"),
    [
        ('<img src="/a b.png" alt="A cat">', "![A cat](https://example.com/a%20b.png)"),
        ("<img class=x src='c.png' alt='A dog'>", "![A dog](https://example.com/walk/c.png)"),
        ("<img src=c.png alt=Dog >", "![Dog](https://example.com/walk/c.png)"),
        ('<img src="https://cdn.example/c.png">', "![](https://cdn.example/c.png)"),
        ('<img src="data:image/png;base64,AA=" alt="">', "![](data:image/png;base64,AA=)"),
    ],
)
def test_an_html_picture_becomes_a_markdown_one_with_its_whole_url(tag, image):
    assert resolve_relative_urls(tag, "https://example.com/walk/") == image


@pytest.mark.parametrize(
    ("link", "resolved"),
    [
        ("[up](#top)", "[up](#top)"),
        ("![dot](data:image/png;base64,AA=)", "![dot](data:image/png;base64,AA=)"),
        ("![cat](https://cdn.example/a.png)", "![cat](https://cdn.example/a.png)"),
        ("[part](/walk/#two)", "[part](#two)"),
        ("![cat](a.png)", "![cat](https://example.com/walk/a.png)"),
    ],
)
def test_links_and_pictures_in_markdown(link, resolved):
    assert resolve_relative_urls(link, "https://example.com/walk/") == resolved
