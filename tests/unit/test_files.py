import codecs
import io
import zipfile

import docx
import pytest

from actwise.ingest.files import MAX_UNZIPPED, FileTooLarge, UnsupportedFile, extract_text


def word_file(*paragraphs):
    """A .docx file holding these paragraphs."""
    document = docx.Document()
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def zip_bomb(unzipped: int) -> bytes:
    """A .docx-shaped zip whose one entry inflates to `unzipped` bytes: tiny on the wire."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b" " * unzipped)
    return buffer.getvalue()


def test_extract_text():
    """TXT and DOCX give their text, cut at `max_chars`; a broken file gives none; .exe raises."""
    word = word_file("A chatbot for customers.", "It says that it is an AI.")

    assert extract_text("system.TXT", codecs.BOM_UTF8 + b"A CV-screening tool.\n", 100) == (
        "A CV-screening tool."
    )
    assert (
        extract_text("system.docx", word, 100)
        == "A chatbot for customers.\nIt says that it is an AI."
    )
    assert extract_text("long.md", b"x" * 50, 20) == "x" * 20
    assert extract_text("broken.pdf", b"not a pdf", 100) == ""
    with pytest.raises(UnsupportedFile):
        extract_text("setup.exe", b"MZ", 100)


def test_docx_that_unpacks_too_far_is_refused():
    """A small .docx that would inflate past MAX_UNZIPPED is refused before it is parsed."""
    bomb = zip_bomb(MAX_UNZIPPED + 1)
    assert len(bomb) < 100_000  # it passes the 2 MB upload limit

    with pytest.raises(FileTooLarge):
        extract_text("bomb.docx", bomb, 100)
