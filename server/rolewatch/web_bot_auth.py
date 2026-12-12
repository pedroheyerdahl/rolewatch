"""Web Bot Auth: the crawler signs its requests so a site's bot protection can verify they come from Rolewatch.

Requests carry an RFC 9421 HTTP message signature over the target host and the Signature-Agent header, made with
an Ed25519 key. Rolewatch publishes the public key in a signed key directory at
https://rolewatch.app/.well-known/http-message-signatures-directory, which Cloudflare reads once Rolewatch's crawler
is registered as a verified bot. Without
ROLEWATCH_BOT_SIGNING_KEY nothing is signed and no directory is served."""
import base64
import hashlib
import json
import os
import secrets
import time
from functools import cache
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

SIGNATURE_AGENT = "https://rolewatch.app"
DIRECTORY_TYPE = "application/http-message-signatures-directory+json"
# A signature is made as its request is sent, so a minute covers the request and clock skew. Cloudflare checks no
# nonce, so a short lifetime is what limits replay.
LIFETIME_SECONDS = 60


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@cache
def signing_key():
    """The signing key from ROLEWATCH_BOT_SIGNING_KEY (the raw 32-byte Ed25519 seed, base64), or None. The API and
    worker read it at startup, so a malformed seed stops the deploy instead of failing reads and alerts later."""
    seed = os.getenv("ROLEWATCH_BOT_SIGNING_KEY", "").strip()
    if not seed:
        return None
    try:
        key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(seed + "=" * (-len(seed) % 4), altchars=b"-_"))
    except ValueError as error:
        raise RuntimeError("ROLEWATCH_BOT_SIGNING_KEY must be a base64 32-byte Ed25519 seed") from error
    jwk = {"crv": "Ed25519", "kty": "OKP",
           "x": _b64url(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))}
    # RFC 7638: the thumbprint hashes the required members in lexicographic order, without whitespace.
    keyid = _b64url(hashlib.sha256(json.dumps(jwk, separators=(",", ":"), sort_keys=True).encode()).digest())
    return key, keyid, jwk


def _signature(components, *, tag, nonce=False):
    """Signature-Input and Signature values for these (name, value) components, labelled sig1."""
    key, keyid, _ = signing_key()
    created = int(time.time())
    fields = [f"created={created}", f'keyid="{keyid}"', 'alg="ed25519"', f"expires={created + LIFETIME_SECONDS}"]
    if nonce:
        fields.append(f'nonce="{base64.b64encode(secrets.token_bytes(64)).decode()}"')
    fields.append(f'tag="{tag}"')
    signature_params = f"({' '.join(name for name, _ in components)});{';'.join(fields)}"
    base = "".join(f"{name}: {value}\n" for name, value in components) + f'"@signature-params": {signature_params}'
    signed = base64.b64encode(key.sign(base.encode())).decode()
    return {"Signature-Input": f"sig1={signature_params}", "Signature": f"sig1=:{signed}:"}


def request_headers(url):
    """Headers that sign a request to this URL, or none when signing is off. Plain HTTP stays unsigned, so a proof
    never travels where someone on the path could replay it."""
    parts = urlsplit(url)
    if signing_key() is None or parts.scheme != "https":
        return {}
    authority = parts.netloc.lower()
    agent = f'"{SIGNATURE_AGENT}"'
    return {"Signature-Agent": agent,
            **_signature([('"@authority"', authority), ('"signature-agent"', agent)], tag="web-bot-auth", nonce=True)}


def key_directory():
    """The key directory body and its headers, signed for requests to SIGNATURE_AGENT's host, or None when signing
    is off. Only that host is signed for, so no other site can serve the directory as its own."""
    if signing_key() is None:
        return None
    _, _, jwk = signing_key()
    authority = urlsplit(SIGNATURE_AGENT).netloc
    headers = {"Content-Type": DIRECTORY_TYPE, "Cache-Control": "no-store",
               **_signature([('"@authority";req', authority)], tag="http-message-signatures-directory")}
    return json.dumps({"keys": [jwk]}), headers
