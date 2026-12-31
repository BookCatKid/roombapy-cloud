"""Classic app installation certificate request and parsing."""

import base64
import unittest
from typing import cast

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from roombapy_cloud.certificates import (
    build_app_certificate_request,
    cloud_account_name,
    parse_app_certificate_response,
)
from roombapy_cloud.login import GigyaIdentity


class AppCertificateProtocol(unittest.TestCase):
    def test_cloud_environment_names_match_classic_mapping(self):
        cases = {
            "prod": "Production",
            "prod-cn": "Production CN",
            "int-test": "int-test",
            "test-qual.test": "test-qual",
            "eng-sand-01.test": "eng-sbx-01",
            "eng-sand-29.test": "eng-sbx-29",
            "unknown": "Unknown",
            "eng-sand-00.test": "Unknown",
            "eng-sand-30.test": "Unknown",
        }
        for environment, expected in cases.items():
            with self.subTest(environment=environment):
                self.assertEqual(cloud_account_name(environment), expected)

    def test_request_contains_signed_app_public_key_and_gigya_identity(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        identity = GigyaIdentity("user-id", "gigya-signature", 1700000000)
        request = build_app_certificate_request(
            app_id="ANDROID-install",
            identity=identity,
            private_key=key,
            environment="prod",
            datacenter_domain="us1.gigya.com",
        )
        certification = cast("dict[str, object]", request["certification"])
        parameters = cast("list[object]", certification["parameters"])
        public_key = key.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        public_key_text = base64.b64encode(public_key).decode("ascii")
        self.assertEqual(
            parameters,
            [
                {"token": "AppId", "value": "ANDROID-install"},
                {"token": "userId", "value": "user-id"},
                {"token": "epoch", "value": "1"},
                {"token": "key", "value": public_key_text},
            ],
        )
        self.assertEqual(
            certification["algorithmInfo"], "MA0GCSqGSIb3DQEBCwUA"
        )
        self.assertEqual(
            certification["signedParameters"],
            ["AppId", "userId", "epoch", "key"],
        )
        self.assertEqual(certification["replyKeys"], ["userId", "AppId"])
        signed = f"AppIdANDROID-installuserIduser-idepoch1key{public_key_text}"
        signature = cast("str", certification["signature"])
        key.public_key().verify(
            base64.b64decode(signature),
            signed.encode("utf-8"),
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
        self.assertEqual(request["cloudEnv"], "Production")
        self.assertEqual(
            request["gigya"],
            {
                "uid": "user-id",
                "signature": "gigya-signature",
                "timestamp": "1700000000",
                "dc": "us1.gigya.com",
            },
        )

    def test_parse_certificate_response_requires_certification(self):
        self.assertEqual(
            parse_app_certificate_response(
                {"parameters": [], "certification": "certificate"}
            ),
            "certificate",
        )
        with self.assertRaisesRegex(ValueError, "Missing application"):
            parse_app_certificate_response(
                {"parameters": [], "certification": ""}
            )
