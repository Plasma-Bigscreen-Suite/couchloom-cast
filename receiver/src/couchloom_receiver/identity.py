"""The TV's stable identity: a UUID and a long-lived self-signed P-256 certificate.

Phones pin the certificate's public key (SPKI SHA-256, base64url) at pairing. Renewing the
certificate keeps the key, so the pin and every pairing survive. Rotating the key changes the
pin: phones paired natively must then pair again explicitly.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .util import b64url, new_uuid, read_json, write_json_private, write_private

VALIDITY_DAYS = 3650
IDENTITY_HOST = "couchloom-cast.local"  # the certificate's name; a verifying proxy asks for it


class Identity:
    def __init__(self, state_dir: Path):
        self.dir = state_dir
        self.meta_path = state_dir / "tv.json"
        self.key_path = state_dir / "identity.key.pem"
        self.cert_path = state_dir / "identity.cert.pem"
        meta = read_json(self.meta_path, {})
        self.tv_id: str = meta.get("tv_id") or new_uuid()
        self.generation: int = int(meta.get("generation", 1))
        if not self.key_path.exists() or not self.cert_path.exists():
            self._new_key()
        else:
            self._load()
        self._save_meta()

    # -- key material -------------------------------------------------------------------------------

    def _new_key(self) -> None:
        key = ec.generate_private_key(ec.SECP256R1())
        write_private(
            self.key_path,
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ),
        )
        self._key = key
        self._issue()

    def _load(self) -> None:
        self._key = serialization.load_pem_private_key(self.key_path.read_bytes(), password=None)
        self._cert = x509.load_pem_x509_certificate(self.cert_path.read_bytes())

    def _issue(self) -> None:
        now = dt.datetime.now(dt.UTC)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Couchloom Cast {self.tv_id}")])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(self._key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=VALIDITY_DAYS))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(IDENTITY_HOST)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(self._key, hashes.SHA256())
        )
        write_private(self.cert_path, cert.public_bytes(serialization.Encoding.PEM))
        self._cert = cert

    def _save_meta(self) -> None:
        write_json_private(self.meta_path, {"tv_id": self.tv_id, "generation": self.generation})

    # -- public -------------------------------------------------------------------------------------

    @property
    def pin(self) -> str:
        """SPKI SHA-256 of the certificate's public key, base64url without padding (43 chars)."""
        spki = self._cert.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        return b64url(hashlib.sha256(spki).digest())

    @property
    def certificate_pem(self) -> str:
        return self._cert.public_bytes(serialization.Encoding.PEM).decode()

    @property
    def certificate_b64(self) -> str:
        """The certificate (DER) in base64, one line: what Caddy's ``trust_der`` takes."""
        return base64.b64encode(self._cert.public_bytes(serialization.Encoding.DER)).decode()

    @property
    def not_after(self) -> dt.datetime:
        return self._cert.not_valid_after_utc

    def renew(self) -> None:
        """New certificate, same key: the pin is unchanged."""
        self._issue()

    def rotate(self) -> None:
        """New key and certificate: the pin changes."""
        self.generation += 1
        self._new_key()
        self._save_meta()

    def ssl_context(self) -> ssl.SSLContext:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(self.cert_path), str(self.key_path))
        return context
