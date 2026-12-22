"""Image providers: pairing and guest QR codes, and artwork.

QR codes are drawn here with segno (black on white, four-module quiet zone, error correction
M), so the code on the TV is exact and scannable at any size. Artwork comes from the receiver
(permission-checked there) and is kept only in memory; fixture pictures come from
design/Artwork and exist only in fixture mode.
"""

from __future__ import annotations

import base64
import logging
from collections import OrderedDict
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtQuick import QQuickImageProvider

log = logging.getLogger(__name__)

QUIET_ZONE = 4  # modules, as the QR standard asks


def qr_matrix(text: str) -> list[list[bool]]:
    """The modules of the QR code for `text`, quiet zone included (True is dark)."""
    import segno

    code = segno.make(text, error="m", micro=False, boost_error=False)
    return [[bool(cell) for cell in row] for row in code.matrix_iter(scale=1, border=QUIET_ZONE)]


def qr_image(text: str, size: int) -> QImage:
    matrix = qr_matrix(text)
    count = len(matrix)
    side = max(size, count)
    scale = max(1, side // count)
    image = QImage(count * scale, count * scale, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("black"))
    for y, row in enumerate(matrix):
        for x, dark in enumerate(row):
            if dark:
                painter.drawRect(x * scale, y * scale, scale, scale)
    painter.end()
    return image


class QrProvider(QQuickImageProvider):
    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)

    def requestImage(self, ident: str, size: QSize, requested: QSize) -> QImage:
        text = unquote(ident)
        want = max(requested.width(), requested.height(), 256)
        try:
            image = qr_image(text, want)
        except Exception:  # a code too long to encode: show nothing rather than a wrong code
            log.warning("Could not encode a QR code")
            image = QImage(1, 1, QImage.Format.Format_RGB32)
            image.fill(QColor("white"))
        if size is not None:
            size.setWidth(image.width())
            size.setHeight(image.height())
        return image


class ArtStore:
    """Artwork by reference, in memory only (at most `limit` pictures)."""

    def __init__(self, artwork_dir: Path | None = None, limit: int = 96) -> None:
        self.artwork_dir = artwork_dir
        self.limit = limit
        self._images: OrderedDict[str, QImage] = OrderedDict()

    def has(self, ref: str) -> bool:
        return ref in self._images or (ref.startswith("fixture:") and self.artwork_dir is not None)

    def put(self, ref: str, data_b64: str) -> bool:
        image = QImage()
        if not image.loadFromData(base64.b64decode(data_b64)):
            return False
        self._images[ref] = image
        self._images.move_to_end(ref)
        while len(self._images) > self.limit:
            self._images.popitem(last=False)
        return True

    def get(self, ref: str) -> QImage | None:
        if ref in self._images:
            self._images.move_to_end(ref)
            return self._images[ref]
        if ref.startswith("fixture:") and self.artwork_dir is not None:
            name = Path(ref.removeprefix("fixture:")).name  # no path tricks, even in fixtures
            image = QImage(str(self.artwork_dir / name))
            if not image.isNull():
                self._images[ref] = image
                return image
        return None


class ArtProvider(QQuickImageProvider):
    def __init__(self, store: ArtStore) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self.store = store

    def requestImage(self, ident: str, size: QSize, requested: QSize) -> QImage:
        ref = unquote(ident.split("#", 1)[0])
        image = self.store.get(ref)
        if image is None:
            image = QImage(1, 1, QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
        elif requested.isValid() and (requested.width() > 0 or requested.height() > 0):
            image = image.scaled(
                requested,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
        if size is not None:
            size.setWidth(image.width())
            size.setHeight(image.height())
        return image
