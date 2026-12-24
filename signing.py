"""Signs WebDriverAgent with your Apple developer account, on this PC. Called by iphonectl-main.ps1.

The private key is made here and never leaves this PC. Apple gets only the signing request, and gives back
a certificate and a provisioning profile, which lists the phones that may run the app.
"""

import base64
import hashlib
import io
import os
import plistlib
import re
import struct
import sys
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import pkcs7
from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID

FOLDER = Path.home() / ".iphonectl" / "signing"
KEY, REQUEST = FOLDER / "private-key.pem", FOLDER / "iphonectl.certSigningRequest"
CERTIFICATE, ISSUER = FOLDER / "certificate.cer", FOLDER / "issuer.cer"
PROFILE, APP = FOLDER / "profile.mobileprovision", FOLDER / "WebDriverAgent.ipa"
BUNDLE = "br.dev.nullbyte.wda.xctrunner"  # what .github/workflows/wda.yml builds

# The certificate "Apple Root CA", which is public. Without it, iOS 15 starts the app but iOS 16.7 did not
# ("does not pass CT evaluation"). Apple's codesign also puts the whole chain in the signature.
# SHA-256: b0b1730ecbc7ff4505142c49f1295e6eda6bcaed7e2c68c5be91b5a11001f024
APPLE_ROOT = base64.b64decode("""
MIIEuzCCA6OgAwIBAgIBAjANBgkqhkiG9w0BAQUFADBiMQswCQYDVQQGEwJVUzETMBEGA1UEChMKQXBwbGUgSW5jLjEmMCQGA1UECxMdQXBwbG
UgQ2VydGlmaWNhdGlvbiBBdXRob3JpdHkxFjAUBgNVBAMTDUFwcGxlIFJvb3QgQ0EwHhcNMDYwNDI1MjE0MDM2WhcNMzUwMjA5MjE0MDM2WjBi
MQswCQYDVQQGEwJVUzETMBEGA1UEChMKQXBwbGUgSW5jLjEmMCQGA1UECxMdQXBwbGUgQ2VydGlmaWNhdGlvbiBBdXRob3JpdHkxFjAUBgNVBA
MTDUFwcGxlIFJvb3QgQ0EwggEiMA0GCSqGSIb3DQEBAQUAA4IBDwAwggEKAoIBAQDkkakJH5HbHkdQ6wXtXnmELes2oldMVeyLGYne+Uts9Qer
IjAC6Bg++FAJ039BqJj50cpmnCRrEdCju+QbKsMflZ56DKRHi1vUFjczy8QPTc4UadHJGXL1XQ7Vf1+b8iUDulWPTV0N8WQ1IxVLFVkds5T39p
yez1C6wVhQZ48ItCD3y6wsIG9wtj8BMIy3Q88PnT3zK0koGsj+zrW5DtleHNbLPbU6rfQPDgCSC7EhFi501TwN22IWq6NxkkdTVcGvL0Gz+Pvj
cM3mo0xFfh9Ma1CWQYnEdGILEINBhzOKgbEwWOxaBDKMaLOPHd5lc/9nXmW8Sdh2nzMUZaF3lMktAgMBAAGjggF6MIIBdjAOBgNVHQ8BAf8EBA
MCAQYwDwYDVR0TAQH/BAUwAwEB/zAdBgNVHQ4EFgQUK9BpR5R2Cf70a40uQKb3R01/CF4wHwYDVR0jBBgwFoAUK9BpR5R2Cf70a40uQKb3R01/
CF4wggERBgNVHSAEggEIMIIBBDCCAQAGCSqGSIb3Y2QFATCB8jAqBggrBgEFBQcCARYeaHR0cHM6Ly93d3cuYXBwbGUuY29tL2FwcGxlY2EvMI
HDBggrBgEFBQcCAjCBthqBs1JlbGlhbmNlIG9uIHRoaXMgY2VydGlmaWNhdGUgYnkgYW55IHBhcnR5IGFzc3VtZXMgYWNjZXB0YW5jZSBvZiB0
aGUgdGhlbiBhcHBsaWNhYmxlIHN0YW5kYXJkIHRlcm1zIGFuZCBjb25kaXRpb25zIG9mIHVzZSwgY2VydGlmaWNhdGUgcG9saWN5IGFuZCBjZX
J0aWZpY2F0aW9uIHByYWN0aWNlIHN0YXRlbWVudHMuMA0GCSqGSIb3DQEBBQUAA4IBAQBcNplMLXi37Yyb3PN3m/J20ncwT8EfhYOFG5k9Rzfy
qZtAjizUsZAS2L70c5vu0mQPy3lPNNiiPvl4/2vIB+x9OYOLUyDTOMSxv5pPCmv/K/xZpwUJfBdAVhEedNO3iyM7R6PVbyTi69G3cN8PReEnyv
FteO3ntRcXqNx+IjXKJdXZD9Zr1KIkIxH3oayPc4FgxhtbCS+SsvhESPBgOJ4V9T0mZyCKM2r3DYLP3uujL/lTaltkwGMzd/c6ByxW69oPIQ7a
unMZT7XZNn/Bh1XZp5m5MkL72NVxnn6hUrcbvZNCJBIqxw8dtk2cXmPIS4AXUKqK1drk/NAJBzewdXUh
""")


class SigningError(Exception):
    pass


# ---- DER, the encoding used in signatures


def der(tag, *parts):
    body = b"".join(parts)
    if len(body) < 128:
        return bytes([tag, len(body)]) + body
    size = len(body).to_bytes((len(body).bit_length() + 7) // 8, "big")
    return bytes([tag, 0x80 | len(size)]) + size + body


def der_int(n):
    return der(0x02, n.to_bytes(n.bit_length() // 8 + 1, "big"))


def der_oid(text):
    first, second, *rest = map(int, text.split("."))
    out = bytearray([first * 40 + second])
    for n in rest:
        groups = [n & 0x7F]
        while n := n >> 7:
            groups.append(0x80 | n & 0x7F)
        out += bytes(reversed(groups))
    return der(0x06, bytes(out))


def der_value(v):
    """Entitlements as iOS 15 and later read them."""
    if isinstance(v, bool):
        return der(0x01, b"\xff" if v else b"\0")
    if isinstance(v, int):
        return der_int(v)
    if isinstance(v, str):
        return der(0x0C, v.encode())
    if isinstance(v, list):
        return der(0x30, *map(der_value, v))
    if isinstance(v, dict):
        return der(0xB0, *(der(0x30, der_value(k), der_value(v[k])) for k in sorted(v)))
    raise SigningError(f"cannot sign an entitlement of type {type(v).__name__}")


# ---- One program file


SHA256 = "2.16.840.1.101.3.4.2.1"


def cms(directory, key, certificates):
    """The signature itself: a detached CMS message over the code directory, as Apple's codesign makes it."""
    leaf, digest = certificates[0], hashlib.sha256(directory).digest()
    sha256 = der(0x30, der_oid(SHA256))
    plist = plistlib.dumps({"cdhashes": [digest[:20]]})
    now = datetime.now(timezone.utc).strftime("%y%m%d%H%M%SZ").encode()

    def attribute(oid, value):
        return der(0x30, der_oid(oid), der(0x31, value))

    attributes = b"".join(sorted([
        attribute("1.2.840.113549.1.9.3", der_oid("1.2.840.113549.1.7.1")),
        attribute("1.2.840.113549.1.9.5", der(0x17, now)),
        attribute("1.2.840.113549.1.9.4", der(0x04, digest)),
        attribute("1.2.840.113635.100.9.1", der(0x04, plist)),
        attribute("1.2.840.113635.100.9.2", der(0x30, der_oid(SHA256), der(0x04, digest))),
    ]))
    signature = key.sign(der(0x31, attributes), padding.PKCS1v15(), hashes.SHA256())
    signer = der(
        0x30, der_int(1), der(0x30, leaf.issuer.public_bytes(), der_int(leaf.serial_number)), sha256,
        der(0xA0, attributes), der(0x30, der_oid("1.2.840.113549.1.1.1"), der(0x05)), der(0x04, signature),
    )
    signed = der(
        0x30, der_int(1), der(0x31, sha256), der(0x30, der_oid("1.2.840.113549.1.7.1")),
        der(0xA0, *sorted(c.public_bytes(serialization.Encoding.DER) for c in certificates)), der(0x31, signer),
    )
    return der(0x30, der_oid("1.2.840.113549.1.7.2"), der(0xA0, signed))


def blob(magic, data):
    return struct.pack(">II", magic, len(data) + 8) + data


def sign_program(data, identifier, team, key, certificates, info=None, resources=None, entitlements=None):
    """Returns the program with a new signature. It must be plain arm64, with room for a signature."""
    if data[:4] != b"\xcf\xfa\xed\xfe":
        raise SigningError(f"{identifier} is not a plain 64-bit program")
    data = bytearray(data)
    kind, count = struct.unpack_from("<II", data, 12)
    text = linkedit = place = None
    at = 32
    for _ in range(count):
        command, size = struct.unpack_from("<II", data, at)
        if command == 0x19:  # LC_SEGMENT_64
            name = bytes(data[at + 8:at + 24]).rstrip(b"\0")
            if name == b"__TEXT":
                text = struct.unpack_from("<QQ", data, at + 40)
            elif name == b"__LINKEDIT":
                linkedit = at
        elif command == 0x1D:  # LC_CODE_SIGNATURE
            place = at
        at += size
    if None in (text, linkedit, place):
        raise SigningError(f"{identifier} has no room for a signature. Use the file from the GitHub build")

    limit = struct.unpack_from("<I", data, place + 8)[0]
    del data[limit:]
    main = kind == 2
    special = {2: blob(0xFADE0C01, struct.pack(">I", 0))}  # no requirements of our own
    if entitlements is not None:
        special[5] = blob(0xFADE7171, plistlib.dumps(entitlements))
        special[7] = blob(0xFADE7172, der(0x70, der_int(1), der_value(entitlements)))
    hashed = {**special, **{n: v for n, v in ((1, info), (3, resources)) if v is not None}}
    slots = max(hashed)

    # The size of the signature is part of what gets signed, so reserve enough for it first.
    pages = (limit + 4095) // 4096
    names = identifier.encode() + b"\0" + team.encode() + b"\0"
    header = 88
    directory_size = header + len(names) + 32 * (slots + pages)
    room = directory_size + sum(map(len, special.values())) + 8192 + sum(
        len(c.public_bytes(serialization.Encoding.DER)) for c in certificates)
    room = (room + 15) // 16 * 16
    struct.pack_into("<I", data, place + 12, room)
    file_offset = struct.unpack_from("<Q", data, linkedit + 40)[0]
    in_file = limit + room - file_offset
    struct.pack_into("<Q", data, linkedit + 48, in_file)
    struct.pack_into("<Q", data, linkedit + 32, (in_file + 16383) // 16384 * 16384)

    # execSegFlags: the main program, and that a debugger may attach (get-task-allow)
    flags = (1 | (0x10 if (entitlements or {}).get("get-task-allow") else 0)) if main else 0
    directory = struct.pack(
        ">IIIIIIIIIBBBBIIIIQQQQ", 0xFADE0C02, directory_size, 0x20400, 0, header + len(names) + 32 * slots, header,
        slots, pages, limit, 32, 2, 0, 12, 0, 0, header + len(identifier.encode()) + 1, 0, 0, text[0], text[1], flags,
    ) + names
    directory += b"".join(hashlib.sha256(hashed[n]).digest() if n in hashed else bytes(32) for n in range(slots, 0, -1))
    directory += b"".join(hashlib.sha256(data[n:n + 4096]).digest() for n in range(0, limit, 4096))
    assert len(directory) == directory_size

    parts = [(0, directory), *sorted(special.items()), (0x10000, blob(0xFADE0B01, cms(directory, key, certificates)))]
    index, body, offset = b"", b"", 12 + 8 * len(parts)
    for slot, part in parts:
        index += struct.pack(">II", slot, offset + len(body))
        body += part
    signature = struct.pack(">III", 0xFADE0CC0, offset + len(body), len(parts)) + index + body
    if len(signature) > room:
        raise SigningError("the signature did not fit")
    return bytes(data) + signature.ljust(room, b"\0")


# ---- The whole app


RULES = {"^.*": True, "^.*\\.lproj/": {"optional": True, "weight": 1000.0},
         "^.*\\.lproj/locversion.plist$": {"omit": True, "weight": 1100.0},
         "^Base\\.lproj/": {"weight": 1010.0}, "^version.plist$": True}
RULES2 = {**{k: v for k, v in RULES.items() if k != "^version.plist$"},
          ".*\\.dSYM($|/)": {"weight": 11.0}, "^(.*/)?\\.DS_Store$": {"omit": True, "weight": 2000.0},
          "^Info\\.plist$": {"omit": True, "weight": 20.0}, "^PkgInfo$": {"omit": True, "weight": 20.0},
          "^embedded\\.provisionprofile$": {"weight": 20.0}, "^version\\.plist$": {"weight": 20.0}}


def seal(files, program):
    """CodeResources: the hash of every file in a bundle except its own program."""
    old, new = {}, {}
    for name, data in sorted(files.items()):
        if name == program or name.startswith("_CodeSignature/") or name.endswith("/locversion.plist"):
            continue
        if name.split("/")[-1] == ".DS_Store":
            continue
        sha1, sha256 = hashlib.sha1(data).digest(), hashlib.sha256(data).digest()
        optional = ".lproj/" in name and not name.startswith("Base.lproj/")
        old[name] = {"hash": sha1, "optional": True} if optional else sha1
        if name not in ("Info.plist", "PkgInfo"):
            new[name] = {"hash2": sha256, **({"optional": True} if optional else {})}
    return plistlib.dumps({"files": old, "files2": new, "rules": RULES, "rules2": RULES2})


def sign_app(files, team, key, certificates, entitlements):
    """files: {path inside the .app: content}, changed in place. Inner bundles are signed before outer ones."""
    folders = {""} | {m.group(0) for name in files for m in re.finditer(r"^(?:.*?/)?[^/]+\.(?:framework|xctest|appex|bundle)(?=/)", name)}
    for name in list(files):  # also bundles inside bundles, which one search per name cannot find
        parts = name.split("/")[:-1]
        folders |= {"/".join(parts[:n + 1]) for n, p in enumerate(parts) if p.endswith((".framework", ".xctest", ".appex", ".bundle"))}
    for name in [n for n in files if n.endswith(".dylib")]:
        files[name] = sign_program(files[name], Path(name).stem, team, key, certificates)
    for folder in sorted(folders, key=lambda f: -len(f)):
        start = f"{folder}/" if folder else ""
        inside = {n[len(start):]: d for n, d in files.items() if n.startswith(start)}
        info = inside.get("Info.plist")
        program = plistlib.loads(info).get("CFBundleExecutable") if info else None
        if program not in inside:
            continue  # only pictures and texts
        resources = seal(inside, program)
        files[f"{start}_CodeSignature/CodeResources"] = resources
        files[start + program] = sign_program(
            inside[program], plistlib.loads(info)["CFBundleIdentifier"], team, key, certificates,
            info, resources, None if folder else entitlements)


# ---- Files from Apple


def read_certificate(data):
    return (x509.load_pem_x509_certificate if data.lstrip().startswith(b"-----") else x509.load_der_x509_certificate)(data)


def read_profile(data):
    start, end = data.find(b"<?xml"), data.find(b"</plist>")
    if start < 0 or end < 0:
        raise SigningError("this is not a provisioning profile")
    return plistlib.loads(data[start:end + len(b"</plist>")])


def app_id(profile):
    """The bundle ID to use, and the rule in the profile that has to allow it."""
    rule = profile["Entitlements"]["application-identifier"].split(".", 1)[1]
    if not rule.endswith("*"):
        return rule
    if not BUNDLE.startswith(rule[:-1]):
        raise SigningError(f"the profile is for {rule}, which does not include {BUNDLE}")
    return BUNDLE


def check_profile(profile, certificate):
    der_form = certificate.public_bytes(serialization.Encoding.DER)
    if not profile["Entitlements"].get("get-task-allow") or not profile.get("ProvisionedDevices"):
        raise SigningError("this is not a development profile. On Apple's page, choose iOS App Development")
    if der_form not in [bytes(c) for c in profile.get("DeveloperCertificates", [])]:
        raise SigningError("this profile does not include your certificate. Edit it on Apple's page, select the certificate, and download it again")
    if profile["ExpirationDate"].replace(tzinfo=timezone.utc) < datetime.now(timezone.utc):
        raise SigningError("this profile has expired. Renew it on Apple's page and download it again")
    app_id(profile)


def fetch(url):
    if not re.match(r"https?://[a-z.]+\.apple\.com/", url):
        raise SigningError("the certificate does not say where Apple's intermediate certificate is")
    with urllib.request.urlopen(url, timeout=30) as answer:
        return answer.read(1 << 20)


def find_issuer(certificate):
    """Apple's intermediate certificate. It comes over plain HTTP, so its signature on yours is what counts."""
    try:
        places = certificate.extensions.get_extension_for_class(x509.AuthorityInformationAccess).value
        url = next(p.access_location.value for p in places if p.access_method == AuthorityInformationAccessOID.CA_ISSUERS)
    except (x509.ExtensionNotFound, StopIteration):
        unit = certificate.issuer.get_attributes_for_oid(NameOID.ORGANIZATIONAL_UNIT_NAME)
        url = f"https://www.apple.com/certificateauthority/AppleWWDRCA{unit[0].value if unit else 'G3'}.cer"
    issuer = read_certificate(fetch(url))
    certificate.verify_directly_issued_by(issuer)
    return issuer


def with_root(certificates):
    """The whole chain. Newer intermediates of Apple can come from another root, and then it stays as it is."""
    root = x509.load_der_x509_certificate(APPLE_ROOT)
    try:
        certificates[-1].verify_directly_issued_by(root)
    except (ValueError, TypeError, InvalidSignature):
        return certificates
    return [*certificates, root]


def load():
    """Everything needed to sign, checked."""
    missing = [what for file, what in ((KEY, "the private key"), (CERTIFICATE, "the certificate"), (ISSUER, "the certificate"),
                                       (PROFILE, "the provisioning profile"), (APP, "WebDriverAgent.ipa")) if not file.exists()]
    if missing:
        raise SigningError(f"signing is not set up yet: {missing[0]} is missing. Run: iphonectl signing")
    key = serialization.load_pem_private_key(KEY.read_bytes(), None)
    certificates = [read_certificate(CERTIFICATE.read_bytes()), read_certificate(ISSUER.read_bytes())]
    if certificates[0].not_valid_after_utc < datetime.now(timezone.utc):
        raise SigningError("your certificate has expired. Run: iphonectl signing request")
    profile = read_profile(PROFILE.read_bytes())
    check_profile(profile, certificates[0])
    return key, with_root(certificates), profile


def sign_ipa(ipa, key, certificates, profile_data):
    """Returns the signed .ipa, its bundle ID and the oldest iOS version that it runs on."""
    profile = read_profile(profile_data)
    team, bundle = profile["TeamIdentifier"][0], app_id(profile)
    files, others = {}, {}
    with zipfile.ZipFile(io.BytesIO(ipa)) as archive:
        for item in archive.infolist():
            m = re.match(r"(Payload/[^/]+\.app/)(.+)", item.filename)
            if m and not item.is_dir():
                root, files[m.group(2)] = m.group(1), archive.read(item)
            elif not item.is_dir():
                others[item.filename] = archive.read(item)
    info = plistlib.loads(files["Info.plist"])
    info["CFBundleIdentifier"] = bundle
    files["Info.plist"] = plistlib.dumps(info, fmt=plistlib.FMT_BINARY)
    files["embedded.mobileprovision"] = profile_data
    prefix = profile["ApplicationIdentifierPrefix"][0]
    entitlements = {"application-identifier": f"{prefix}.{bundle}", "com.apple.developer.team-identifier": team,
                    "get-task-allow": True, "keychain-access-groups": [f"{prefix}.{bundle}"]}
    sign_app(files, team, key, certificates, entitlements)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in {**others, **{root + n: d for n, d in files.items()}}.items():
            item = zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0))
            item.compress_type = zipfile.ZIP_DEFLATED
            item.create_system = 3  # so that the permissions below count
            item.external_attr = (0o100755 if data[:4] == b"\xcf\xfa\xed\xfe" else 0o100644) << 16
            archive.writestr(item, data)
    versions = [plistlib.loads(d).get("MinimumOSVersion", "0") for n, d in files.items() if n.endswith("Info.plist")]
    oldest = max([*versions, "15.0"], key=lambda v: [int(n) for n in v.split(".")])  # our build is made for iOS 15
    return out.getvalue(), bundle, oldest


# ---- iphonectl signing


def new_request():
    FOLDER.mkdir(parents=True, exist_ok=True)
    if KEY.exists():
        key = serialization.load_pem_private_key(KEY.read_bytes(), None)
    else:
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        with open(os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "iphonectl")])
    request = x509.CertificateSigningRequestBuilder().subject_name(name).sign(key, hashes.SHA256())
    REQUEST.write_bytes(request.public_bytes(serialization.Encoding.PEM))


def add_file(path):
    """Recognizes a downloaded file by its content, checks it and keeps a copy. Returns what it was."""
    data = Path(path).read_bytes()
    FOLDER.mkdir(parents=True, exist_ok=True)
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if "WebDriverAgent.ipa" in names:  # GitHub wraps the file in a zip of its own
                data = archive.read("WebDriverAgent.ipa")
            elif not any(n.endswith("-Runner.app/Info.plist") for n in names):
                raise SigningError("this zip holds no WebDriverAgent")
        APP.write_bytes(data)
        return "WebDriverAgent"
    if b"<key>ProvisionedDevices</key>" in data or b"<key>DeveloperCertificates</key>" in data:
        if not CERTIFICATE.exists():
            raise SigningError("add the certificate first, then the profile")
        profile = read_profile(data)
        check_profile(profile, read_certificate(CERTIFICATE.read_bytes()))
        PROFILE.write_bytes(data)
        return f"profile \"{profile['Name']}\" with {len(profile['ProvisionedDevices'])} registered device(s)"
    try:
        certificate = read_certificate(data)
    except ValueError:
        raise SigningError("this is not a certificate, a provisioning profile or the WebDriverAgent zip") from None
    if not KEY.exists():
        raise SigningError("this PC has no private key yet. Run: iphonectl signing request")
    key = serialization.load_pem_private_key(KEY.read_bytes(), None)
    if certificate.public_key().public_numbers() != key.public_key().public_numbers():
        raise SigningError("this certificate was made from another signing request, so this PC cannot sign with it")
    issuer = find_issuer(certificate)
    CERTIFICATE.write_bytes(data)
    ISSUER.write_bytes(issuer.public_bytes(serialization.Encoding.DER))
    return "certificate"


def show():
    print(f"Folder: {FOLDER}")
    certificate = read_certificate(CERTIFICATE.read_bytes()) if CERTIFICATE.exists() else None
    profile = read_profile(PROFILE.read_bytes()) if PROFILE.exists() else None
    print("1. Private key:    ", "ok" if KEY.exists() else "missing. Run: iphonectl signing request")
    print("2. Certificate:    ", f"ok until {certificate.not_valid_after_utc:%Y-%m-%d}" if certificate
          else "missing. Create an Apple Development certificate from the request, download it, and run: iphonectl signing <file.cer>")
    if profile:
        print("3. Profile:        ", f"ok until {profile['ExpirationDate']:%Y-%m-%d}, {len(profile['ProvisionedDevices'])} registered device(s), app ID {app_id(profile)}")
    else:
        print("3. Profile:         missing. Create an iOS App Development profile, download it, and run: iphonectl signing <file.mobileprovision>")
    print("4. WebDriverAgent: ", "ok" if APP.exists() else "missing. Download it from the GitHub build, and run: iphonectl signing <file.zip>")
    soon = datetime.now(timezone.utc) + timedelta(days=30)
    if (certificate and certificate.not_valid_after_utc < soon) or (profile and profile["ExpirationDate"].replace(tzinfo=timezone.utc) < soon):
        print("Renew what ends soon: after that date, WebDriverAgent no longer starts.")


def main(words):
    if words == ["request"]:
        new_request()
        print(f"Upload this file to Apple: {REQUEST}\nIt holds no secret, but the private key next to it must stay on this PC.")
    elif words:
        print(f"added: {add_file(words[0])}")
    show()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except Exception as e:
        print(f"error: {str(e) or type(e).__name__}", file=sys.stderr)
        sys.exit(1)
