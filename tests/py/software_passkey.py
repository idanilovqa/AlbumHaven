"""A passkey kept in memory: it answers the server's questions the way a browser and its device do."""

import hashlib
import json
import secrets

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from webauthn.helpers import bytes_to_base64url

USER_PRESENT, USER_VERIFIED, HAS_KEY = 0x01, 0x04, 0x40
WINDOWS_HELLO = "08987058cadc4b81b6e130de50dcbe96"


class SoftwarePasskey:
    def __init__(self, *, host="music.example.test", origin="https://music.example.test", aaguid=WINDOWS_HELLO):
        self.host, self.origin, self.aaguid = host, origin, bytes.fromhex(aaguid)
        self.id = secrets.token_bytes(32)
        self.verifies_person = True
        self._key = ec.generate_private_key(ec.SECP256R1())

    def create(self, options_json):
        options = json.loads(options_json)
        assert options["rp"]["id"] == self.host
        point = self._key.public_key().public_numbers()
        key = cbor2.dumps({1: 2, 3: -7, -1: 1, -2: point.x.to_bytes(32, "big"), -3: point.y.to_bytes(32, "big")})
        data = self._data(HAS_KEY) + self.aaguid + len(self.id).to_bytes(2, "big") + self.id + key
        return self._answer(
            self._client("webauthn.create", options["challenge"]),
            attestationObject=cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": data}), transports=["internal"])

    def use(self, challenge):
        """Answers a sign-in's or a confirmation's question, given as the browser gets it."""
        client, data = self._client("webauthn.get", challenge), self._data()
        signature = self._key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return self._answer(client, authenticatorData=data, signature=signature)

    def _data(self, more=0):
        flags = USER_PRESENT | more | (USER_VERIFIED if self.verifies_person else 0)
        return hashlib.sha256(self.host.encode()).digest() + bytes([flags]) + (0).to_bytes(4, "big")

    def _client(self, kind, challenge):
        return json.dumps({"type": kind, "challenge": challenge, "origin": self.origin, "crossOrigin": False}).encode()

    def _answer(self, client, **response):
        named = bytes_to_base64url(self.id)
        return {"id": named, "rawId": named, "type": "public-key", "clientExtensionResults": {}, "response": {
            "clientDataJSON": bytes_to_base64url(client),
            **{key: bytes_to_base64url(value) if isinstance(value, bytes) else value for key, value in response.items()}}}


def question(options_json):
    return json.loads(options_json)["challenge"]


def asked(token):
    """The question the sign-in page asks: its one-time token."""
    return bytes_to_base64url(token)
