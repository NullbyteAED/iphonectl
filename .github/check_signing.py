"""Used by the build: signs the app with a throwaway certificate, so that Apple's codesign can check signing.py."""

import io
import plistlib
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import signing  # noqa: E402

now = datetime.now(timezone.utc)


def make(name, issuer_name, issuer_key, ca):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name), x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "TESTTEAM01")])
    builder = x509.CertificateBuilder().subject_name(subject).issuer_name(issuer_name or subject).public_key(key.public_key())
    builder = builder.serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=9))
    builder = builder.add_extension(x509.BasicConstraints(ca, None), True)
    if not ca:
        builder = builder.add_extension(x509.KeyUsage(True, *[False] * 8), True)
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CODE_SIGNING]), True)
    return key, builder.sign(issuer_key or key, hashes.SHA256())


ca_key, ca = make("Throwaway CA", None, None, True)
key, leaf = make("Throwaway Developer", ca.subject, ca_key, False)
profile = plistlib.dumps({
    "Name": "Throwaway", "TeamIdentifier": ["TESTTEAM01"], "ApplicationIdentifierPrefix": ["TESTTEAM01"],
    "Entitlements": {"application-identifier": "TESTTEAM01.*", "get-task-allow": True},
    "ProvisionedDevices": ["x"], "DeveloperCertificates": [leaf.public_bytes(serialization.Encoding.DER)],
    "ExpirationDate": (now + timedelta(days=9)).replace(tzinfo=None),
})
signing.check_profile(signing.read_profile(profile), leaf)
data, bundle, oldest = signing.sign_ipa(Path(sys.argv[1]).read_bytes(), key, [leaf, ca], profile)
print("signed", bundle, "for iOS", oldest)
out = Path(sys.argv[2])
with zipfile.ZipFile(io.BytesIO(data)) as archive:
    archive.extractall(out)
    for item in archive.infolist():
        (out / item.filename).chmod(item.external_attr >> 16 & 0o777)
