"""Opens what suppliers send. Anything can arrive here, so nothing is trusted and nothing may crash the pipeline."""

import io
import threading
from dataclasses import dataclass, field

import pypdfium2 as pdfium
from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 60_000_000
PDFIUM = threading.Lock()  # pdfium is not thread safe
IMAGE_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "TIFF": "image/tiff"}


class Unreadable(Exception):
    pass


@dataclass
class Document:
    kind: str  # "pdf" or "image"
    raw: bytes
    media_type: str
    pages: int
    text: str = ""
    page_images: list = field(default_factory=list)


def open_document(raw: bytes, max_pages: int) -> Document:
    if not raw:
        raise Unreadable("the file is empty or is not a document that can be downloaded")
    if raw[:1024].lstrip().startswith(b"%PDF"):
        try:
            with PDFIUM:
                pdf = pdfium.PdfDocument(raw)
                try:
                    pages = len(pdf)
                    if not pages:
                        raise Unreadable("the PDF has no pages")
                    if pages > max_pages:
                        raise Unreadable(f"the PDF has {pages} pages, the limit is {max_pages}")
                    text = "\n".join(page.get_textpage().get_text_range() for page in pdf)
                finally:
                    pdf.close()
        except pdfium.PdfiumError as e:
            raise Unreadable("the PDF is damaged or protected by a password") from e
        return Document("pdf", raw, "application/pdf", pages, text.strip())
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in IMAGE_TYPES:
                raise Unreadable(f"{img.format} images are not supported")
            # Re-encoding drops anything hidden in the file, applies the phone's rotation, and fits the model's limits.
            clean = ImageOps.exif_transpose(img).convert("RGB")
            clean.thumbnail((2400, 2400))
            out = io.BytesIO()
            clean.save(out, "JPEG", quality=92)
    except Unreadable:
        raise
    except Exception as e:  # Pillow raises many types for damaged files
        raise Unreadable(f"the file is not a PDF or an image that can be opened ({type(e).__name__})") from e
    return Document("image", out.getvalue(), "image/jpeg", 1)


def page_image(raw: bytes, number: int) -> bytes:
    """One page as a picture for the review screen."""
    out = io.BytesIO()
    if raw[:1024].lstrip().startswith(b"%PDF"):
        with PDFIUM:
            pdf = pdfium.PdfDocument(raw)
            try:
                if not 0 <= number < len(pdf):
                    raise Unreadable("no such page")
                pdf[number].render(scale=1.7).to_pil().convert("RGB").save(out, "PNG")
            finally:
                pdf.close()
        return out.getvalue()
    with Image.open(io.BytesIO(raw)) as img:
        clean = ImageOps.exif_transpose(img).convert("RGB")
        clean.thumbnail((1600, 1600))
        clean.save(out, "PNG")
    return out.getvalue()
