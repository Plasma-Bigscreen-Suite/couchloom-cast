"""QR codes and artwork: drawn and kept in memory, served to QML by image providers."""

from __future__ import annotations

import base64

from couchloom_cast_tv.images import QUIET_ZONE, ArtProvider, ArtStore, QrProvider, qr_image, qr_matrix

INVITE = "https://cast.home.example/g#i=fixture-invite-not-a-secret"


def png(colour: str = "#2f8f83", width: int = 8, height: int = 4) -> str:
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QColor, QImage

    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(colour))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")
    return base64.b64encode(bytes(buffer.data())).decode()


def test_the_qr_matrix_has_its_quiet_zone_and_finder_patterns():
    matrix = qr_matrix(INVITE)
    size = len(matrix)
    assert all(len(row) == size for row in matrix)
    assert not any(matrix[0]) and not any(row[0] for row in matrix)  # light border
    q = QUIET_ZONE
    # the top-left finder: a 7 x 7 dark ring right after the quiet zone
    assert all(matrix[q][q : q + 7]) and all(matrix[q + 6][q : q + 7])
    assert not matrix[q + 1][q + 1] and matrix[q + 2][q + 2]


def test_the_qr_image_is_black_on_white_at_a_whole_scale(qapp):
    from PySide6.QtGui import QColor

    matrix = qr_matrix(INVITE)
    image = qr_image(INVITE, 300)
    scale = image.width() // len(matrix)
    assert image.width() == image.height() == len(matrix) * scale and scale >= 1
    assert image.width() <= 300
    assert QColor(image.pixel(0, 0)) == QColor("white")
    q = QUIET_ZONE * scale
    assert QColor(image.pixel(q, q)) == QColor("black")
    # asked smaller than the code: one pixel per module, never cut
    assert qr_image(INVITE, 4).width() == len(matrix)


def test_the_qr_provider_reports_its_size(qapp):
    from PySide6.QtCore import QSize

    provider = QrProvider()
    modules = len(qr_matrix("https://cast.home.example/g"))
    size = QSize()
    image = provider.requestImage("https%3A%2F%2Fcast.home.example%2Fg", size, QSize(-1, -1))
    # 256 when no size is asked for, at the largest whole scale that fits
    assert 256 - modules < image.width() <= 256
    assert (size.width(), size.height()) == (image.width(), image.height())
    bigger = provider.requestImage("https%3A%2F%2Fcast.home.example%2Fg", None, QSize(600, 400))
    assert 600 - modules < bigger.width() <= 600


def test_a_code_too_long_shows_nothing_rather_than_a_wrong_code(qapp, caplog):
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QColor

    size = QSize()
    image = QrProvider().requestImage("x" * 5000, size, QSize(256, 256))
    assert (image.width(), image.height()) == (1, 1) == (size.width(), size.height())
    assert QColor(image.pixel(0, 0)) == QColor("white")
    assert "Could not encode a QR code" in caplog.text


def test_art_is_kept_in_memory_up_to_the_limit(qapp):
    store = ArtStore(limit=2)
    assert not store.has("/api/v1/art/a") and store.get("/api/v1/art/a") is None
    assert store.put("/api/v1/art/a", png())
    assert store.put("/api/v1/art/b", png("#ffcd99"))
    assert store.get("/api/v1/art/a").width() == 8  # used: now the most recent
    assert store.put("/api/v1/art/c", png("#bab5ff"))
    assert store.has("/api/v1/art/a") and store.has("/api/v1/art/c")
    assert not store.has("/api/v1/art/b")  # the least recently used went


def test_bytes_that_are_not_a_picture_are_refused(qapp):
    store = ArtStore()
    assert not store.put("/api/v1/art/x", base64.b64encode(b"not a picture").decode())
    assert not store.has("/api/v1/art/x")


def test_fixture_pictures_come_from_the_artwork_folder_only(qapp, tmp_path):
    from PySide6.QtGui import QImage

    (tmp_path / "alpine-light.png").write_bytes(base64.b64decode(png()))
    store = ArtStore(tmp_path)
    assert store.has("fixture:alpine-light.png")
    picture = store.get("fixture:../../alpine-light.png")  # only the file name counts
    assert isinstance(picture, QImage) and picture.width() == 8
    assert store.get("fixture:alpine-light.png") is not None
    assert store.get("fixture:missing.png") is None
    assert not ArtStore().has("fixture:alpine-light.png")  # not in fixture mode
    assert ArtStore().get("fixture:alpine-light.png") is None


def test_the_art_provider_scales_to_fill_or_gives_a_transparent_pixel(qapp):
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QColor

    store = ArtStore()
    store.put("/api/v1/art/a b", png())
    provider = ArtProvider(store)
    size = QSize()
    image = provider.requestImage("%2Fapi%2Fv1%2Fart%2Fa%20b#3", size, QSize(16, 16))
    # KeepAspectRatioByExpanding: 8 x 4 filling 16 x 16 becomes 32 x 16
    assert (image.width(), image.height()) == (32, 16) == (size.width(), size.height())
    natural = provider.requestImage("%2Fapi%2Fv1%2Fart%2Fa%20b", None, QSize(-1, -1))
    assert (natural.width(), natural.height()) == (8, 4)
    missing = provider.requestImage("%2Fapi%2Fv1%2Fart%2Fnone", size, QSize(16, 16))
    assert (missing.width(), missing.height()) == (1, 1) == (size.width(), size.height())
    assert QColor.fromRgba(missing.pixel(0, 0)).alpha() == 0


def test_a_zero_request_keeps_the_natural_size(qapp):
    from PySide6.QtCore import QSize

    store = ArtStore()
    store.put("r", png())
    image = ArtProvider(store).requestImage("r", None, QSize(0, 0))
    assert (image.width(), image.height()) == (8, 4)
