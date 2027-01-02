"""Synthetic Classic obstacle metadata, bundles and image decryption."""

import base64
import hashlib
import io
import json
import os
import tarfile
import unittest
from datetime import UTC, datetime
from typing import cast

import httpx2
from cryptography.hazmat.primitives import padding as symmetric_padding
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from roombapy_cloud import (
    AppInfo,
    GigyaIdentity,
    ObstacleApprovalStatus,
    ObstacleFileType,
    ObstacleImageMetadata,
    ObstacleReviewStatus,
    RoombaCloudClient,
    RoombaCloudServiceError,
)
from roombapy_cloud._cloud import Gateway
from roombapy_cloud.account import read_inventory
from roombapy_cloud.obstacles import (
    parse_obstacle_bundle,
    parse_obstacle_image_metadata,
)
from tests.fixtures import login_response


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _encrypt_aes(key: bytes, iv: bytes, plaintext: bytes) -> bytes:
    padder = symmetric_padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return encryptor.update(padded) + encryptor.finalize()


def _image_record(
    image_id: str, *, include_optionals: bool
) -> dict[str, object]:
    record: dict[str, object] = {
        "event_id": f"event-{image_id}",
        "image_id": image_id,
        "timestamp_us": "1700000000000000",
        "pmap_id": "map-1",
        "pose": {"x": 1.5, "y": 2.0, "theta": 0.25},
        "confidence": 0.75,
        "event_type": "obstacle",
        "bounding_box": {"h": 100, "x": 10, "y": 20, "w": 80},
        "taxonomy_name": "furniture",
        "class_label": "chair",
        "width": 640,
        "height": 480,
    }
    if include_optionals:
        record["pmap_version_id"] = "version-1"
        record["region_id"] = "3"
        record["zone_id"] = "4"
    return record


def _build_bundle(
    *,
    app_id: str = "ANDROID-install",
    image_data: dict[str, bytes] | None = None,
    bad_image_hash: bool = False,
    bad_edek_hash: bool = False,
    omit_image_file: bool = False,
    private_key: rsa.RSAPrivateKey | None = None,
) -> tuple[bytes, dict[str, bytes], rsa.RSAPrivateKey, dict[str, object]]:
    if private_key is None:
        private_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
    public_key = private_key.public_key()
    images = image_data or {"image-1": b"first image bytes"}
    kek = os.urandom(32)
    edek_list_iv = os.urandom(16)
    dek_entries: list[dict[str, str]] = []
    manifest_files: list[dict[str, object]] = []
    contents: dict[str, bytes] = {}
    for image_id, plaintext in images.items():
        filename = f"{image_id}.bin"
        dek = os.urandom(32)
        dek_iv = os.urandom(16)
        plaintext_hash = _b64(hashlib.sha256(plaintext).digest())
        if bad_image_hash:
            plaintext_hash = _b64(hashlib.sha256(b"wrong").digest())
        dek_entries.append(
            {
                "dek": _b64(dek),
                "dek_iv": _b64(dek_iv),
                "image_id": image_id,
                "image_hash": plaintext_hash,
            }
        )
        contents[filename] = _encrypt_aes(dek, dek_iv, plaintext)
        manifest_files.append(
            {
                "name": filename,
                "type": "image",
                "image": _image_record(
                    image_id, include_optionals=image_id == "image-1"
                ),
            }
        )
        if omit_image_file and image_id == next(iter(images)):
            del contents[filename]
    dek_plaintext = json.dumps(dek_entries, separators=(",", ":")).encode()
    encrypted_deks = _encrypt_aes(kek, edek_list_iv, dek_plaintext)
    edek_hash = _b64(hashlib.sha256(dek_plaintext).digest())
    if bad_edek_hash:
        edek_hash = _b64(hashlib.sha256(b"wrong").digest())
    edek_list = {
        "edek_list": _b64(encrypted_deks),
        "edek_list_hash": edek_hash,
        "edek_list_iv": _b64(edek_list_iv),
    }
    contents["keys.json"] = json.dumps(
        edek_list, separators=(",", ":")
    ).encode()
    contents["app-key.bin"] = public_key.encrypt(kek, padding.PKCS1v15())
    contents["ml.bin"] = b"model"
    contents["mission.json"] = b"{}"
    contents["telemetry.json"] = b"{}"
    contents["unknown.dat"] = b"unknown"
    manifest_files.extend(
        [
            {"name": "keys.json", "type": "edek_list"},
            {
                "name": "app-key.bin",
                "type": "edek_list_kek",
                "edek_list_kek": {"association_id": app_id},
            },
            {
                "name": "ml.bin",
                "type": "ml_bundle",
                "ml_bundle": {"bundle_id": "bundle-1"},
            },
            {"name": "mission.json", "type": "mission"},
            {"name": "telemetry.json", "type": "telemetry"},
            {"name": "unknown.dat", "type": "vendor_extra"},
        ]
    )
    manifest: dict[str, object] = {
        "schema_version": 1,
        "files": manifest_files,
    }
    contents["manifest.json"] = json.dumps(
        manifest, separators=(",", ":")
    ).encode()
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, data in contents.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return output.getvalue(), images, private_key, manifest


def _metadata(
    manifest: dict[str, object],
    *,
    approval_status: str | None = "approved",
) -> dict[str, object]:
    record: dict[str, object] = {
        "manifest": manifest,
        "creation_time": 1700000000,
    }
    if approval_status is not None:
        record["approval_status"] = approval_status
    return record


class ObstacleParsing(unittest.TestCase):
    def test_metadata_retains_images_files_and_optional_fields(self):
        manifest: dict[str, object] = {
            "schema_version": 1,
            "files": [
                {
                    "name": "one.bin",
                    "type": "image",
                    "image": _image_record("image-1", include_optionals=True),
                },
                {
                    "name": "two.bin",
                    "type": "image",
                    "image": _image_record("image-2", include_optionals=False),
                },
                {
                    "name": "ml.bin",
                    "type": "ml_bundle",
                    "ml_bundle": {"bundle_id": "bundle-1"},
                },
                {
                    "name": "key.bin",
                    "type": "edek_list_kek",
                    "edek_list_kek": {"association_id": "ANDROID-install"},
                },
                {"name": "extra.dat", "type": "vendor_extra"},
            ],
        }
        metadata = parse_obstacle_image_metadata(_metadata(manifest))
        self.assertIsInstance(metadata, ObstacleImageMetadata)
        self.assertEqual(
            metadata.created_at, datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
        )
        self.assertIs(
            metadata.approval_status, ObstacleApprovalStatus.APPROVED
        )
        self.assertIsNone(metadata.manifest.error)
        self.assertEqual(metadata.manifest.schema_version, 1)
        first, second = metadata.images
        self.assertEqual(first.image_id, "image-1")
        self.assertEqual(first.event_id, "event-image-1")
        self.assertEqual(first.timestamp_us, 1700000000000000)
        self.assertEqual(first.pmap_id, "map-1")
        self.assertEqual(first.event_type, "obstacle")
        self.assertEqual(first.taxonomy_name, "furniture")
        self.assertEqual(first.class_label, "chair")
        self.assertEqual(first.width, 640)
        self.assertEqual(first.height, 480)
        self.assertEqual(second.image_id, "image-2")
        self.assertEqual(first.pose.x, 1.5)
        self.assertEqual(first.pose.y, 2.0)
        self.assertEqual(first.pose.theta, 0.25)
        self.assertEqual(first.bounding_box.height, 100)
        self.assertEqual(first.bounding_box.x, 10)
        self.assertEqual(first.bounding_box.y, 20)
        self.assertEqual(first.bounding_box.width, 80)
        self.assertEqual(first.confidence, 0.75)
        self.assertEqual(first.pmap_version_id, "version-1")
        self.assertEqual(first.region_id, "3")
        self.assertEqual(first.zone_id, "4")
        self.assertIsNone(second.pmap_version_id)
        self.assertIsNone(second.region_id)
        self.assertIsNone(second.zone_id)
        files = metadata.manifest.files
        self.assertIs(files[2].file_type, ObstacleFileType.ML_BUNDLE)
        self.assertEqual(files[2].bundle_id, "bundle-1")
        self.assertEqual(files[3].association_id, "ANDROID-install")
        self.assertIs(files[4].file_type, ObstacleFileType.UNKNOWN)
        self.assertEqual(files[4].raw_file_type, "vendor_extra")
        self.assertIsNone(files[4].image)

    def test_review_window_and_approval_precedence(self) -> None:
        # Classic SecureImageMetaData evaluates a seven-day window in microseconds.
        before = datetime(2023, 11, 21, 22, 13, 19, 999999, tzinfo=UTC)
        end = datetime(2023, 11, 21, 22, 13, 20, tzinfo=UTC)
        manifest: dict[str, object] = {
            "schema_version": 1,
            "error": "SUCCESS",
            "files": [
                {
                    "name": "one.bin",
                    "type": "image",
                    "image": _image_record("one", include_optionals=False),
                }
            ],
        }
        pending = parse_obstacle_image_metadata(
            _metadata(manifest, approval_status="unapproved")
        )
        self.assertIs(
            pending.approval_status, ObstacleApprovalStatus.UNAPPROVED
        )
        self.assertEqual(pending.review_expires_at, end)
        self.assertIs(
            pending.review_status_at(before),
            ObstacleReviewStatus.READY_FOR_REVIEW,
        )
        self.assertIs(
            pending.review_status_at(end), ObstacleReviewStatus.TIME_EXPIRED
        )
        for code, status in (
            ("approved", ObstacleReviewStatus.COMPLETED),
            ("error", ObstacleReviewStatus.ERROR),
        ):
            result = parse_obstacle_image_metadata(
                _metadata(manifest, approval_status=code)
            )
            self.assertIs(result.review_status_at(end), status)

    def test_review_distinguishes_no_images_from_upload_error(self) -> None:
        created = datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC)
        manifest: dict[str, object] = {"schema_version": 1, "files": []}
        empty = parse_obstacle_image_metadata(
            _metadata(manifest, approval_status=None)
        )
        self.assertIsNone(empty.approval_status)
        self.assertIs(
            empty.review_status_at(created), ObstacleReviewStatus.NO_IMAGES
        )
        manifest["error"] = "upload failed"
        failed = parse_obstacle_image_metadata(
            _metadata(manifest, approval_status="future")
        )
        self.assertIs(failed.approval_status, ObstacleApprovalStatus.UNKNOWN)
        self.assertEqual(failed.raw_approval_status, "future")
        self.assertIs(
            failed.review_status_at(created), ObstacleReviewStatus.ERROR
        )

    def test_metadata_image_timestamp_preserves_integer_precision(self):
        record = _image_record("image-1", include_optionals=False)
        record["timestamp_us"] = "9007199254740993"
        manifest: dict[str, object] = {
            "schema_version": 1,
            "files": [{"name": "one.bin", "type": "image", "image": record}],
        }
        metadata = parse_obstacle_image_metadata(_metadata(manifest))
        self.assertEqual(metadata.images[0].timestamp_us, 9007199254740993)
        record["timestamp_us"] = "not a timestamp"
        with self.assertRaises(ValueError):
            parse_obstacle_image_metadata(_metadata(manifest))

    def test_metadata_preserves_error_and_missing_approval(self):
        manifest: dict[str, object] = {
            "schema_version": 2,
            "error": "upload failed",
            "files": [],
        }
        metadata = parse_obstacle_image_metadata(
            _metadata(manifest, approval_status=None)
        )
        self.assertEqual(metadata.manifest.error, "upload failed")
        self.assertIsNone(metadata.approval_status)
        self.assertEqual(metadata.images, ())

    def test_parse_bundle_reads_manifest_and_unknown_files(self):
        data, _, _, manifest = _build_bundle()
        bundle = parse_obstacle_bundle(data)
        self.assertEqual(bundle.manifest.schema_version, 1)
        self.assertEqual(
            [image.image_id for image in bundle.manifest.images],
            ["image-1"],
        )
        self.assertEqual(bundle.files["unknown.dat"], b"unknown")
        self.assertEqual(bundle.files["ml.bin"], b"model")
        self.assertEqual(json.loads(bundle.files["manifest.json"]), manifest)

    def test_decrypt_bundle_images_and_selection(self):
        data, images, private_key, manifest = _build_bundle(
            image_data={
                "image-1": b"first image bytes",
                "image-2": b"second image bytes",
            }
        )
        bundle = parse_obstacle_bundle(data)
        decoded = bundle.decrypt_images(
            app_id="ANDROID-install", private_key=private_key
        )
        self.assertEqual(
            [(item.image_id, item.data) for item in decoded],
            list(images.items()),
        )
        (selected,) = bundle.decrypt_images(
            app_id="ANDROID-install",
            private_key=private_key,
            image_ids=["image-2"],
        )
        self.assertEqual(
            (selected.image_id, selected.data),
            ("image-2", images["image-2"]),
        )
        self.assertEqual(
            bundle.decrypt_images(
                app_id="ANDROID-install",
                private_key=private_key,
                image_ids=[],
            ),
            (),
        )
        with self.assertRaisesRegex(ValueError, "not present in the manifest"):
            bundle.decrypt_images(
                app_id="ANDROID-install",
                private_key=private_key,
                image_ids=["missing-image"],
            )
        self.assertEqual(manifest["schema_version"], 1)

    def test_metadata_repr_includes_image_details(self) -> None:
        manifest: dict[str, object] = {
            "schema_version": 1,
            "files": [
                {
                    "name": "one.bin",
                    "type": "image",
                    "image": _image_record("image-1", include_optionals=True),
                }
            ],
        }
        metadata = parse_obstacle_image_metadata(_metadata(manifest))
        text = repr(metadata)
        for detail in (
            "image-1",
            "event-image-1",
            "map-1",
            "1700000000000000",
        ):
            self.assertIn(detail, text)

    def test_decrypt_empty_manifest_needs_no_key(self):
        empty = parse_obstacle_bundle(_empty_bundle())
        private_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        self.assertEqual(
            empty.decrypt_images(
                app_id="ANDROID-install", private_key=private_key
            ),
            (),
        )

    def test_decrypt_rejects_wrong_association_and_checksum(self):
        data, _, private_key, _ = _build_bundle()
        bundle = parse_obstacle_bundle(data)
        with self.assertRaisesRegex(
            RoombaCloudServiceError, "No obstacle image key"
        ):
            bundle.decrypt_images(
                app_id="ANDROID-other", private_key=private_key
            )
        other_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        with self.assertRaisesRegex(
            RoombaCloudServiceError,
            "Could not decrypt|Invalid obstacle image key",
        ):
            bundle.decrypt_images(
                app_id="ANDROID-install", private_key=other_key
            )
        bad_image, _, bad_image_key, _ = _build_bundle(bad_image_hash=True)
        with self.assertRaisesRegex(
            RoombaCloudServiceError, "Checksum mismatch for obstacle image"
        ):
            parse_obstacle_bundle(bad_image).decrypt_images(
                app_id="ANDROID-install", private_key=bad_image_key
            )
        bad_edek, _, bad_edek_key, _ = _build_bundle(bad_edek_hash=True)
        with self.assertRaisesRegex(
            RoombaCloudServiceError, "Checksum mismatch for obstacle DEK list"
        ):
            parse_obstacle_bundle(bad_edek).decrypt_images(
                app_id="ANDROID-install", private_key=bad_edek_key
            )
        missing_image, _, missing_key, _ = _build_bundle(omit_image_file=True)
        with self.assertRaisesRegex(
            RoombaCloudServiceError, "missing an image file"
        ):
            parse_obstacle_bundle(missing_image).decrypt_images(
                app_id="ANDROID-install", private_key=missing_key
            )

    def test_parse_bundle_rejects_missing_manifest_and_bad_archive(self):
        with self.assertRaisesRegex(ValueError, "Invalid obstacle bundle"):
            parse_obstacle_bundle(b"not a tar")
        missing = io.BytesIO()
        with tarfile.open(fileobj=missing, mode="w:gz") as archive:
            info = tarfile.TarInfo("other.bin")
            info.size = 1
            archive.addfile(info, io.BytesIO(b"x"))
        with self.assertRaisesRegex(ValueError, "missing manifest.json"):
            parse_obstacle_bundle(missing.getvalue())


def _empty_bundle() -> bytes:
    manifest: dict[str, object] = {"schema_version": 1, "files": []}
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        data = json.dumps(manifest).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return output.getvalue()


class ObstacleGateway(unittest.IsolatedAsyncioTestCase):
    async def test_metadata_url_and_bundle_use_cloud_https_only(self):
        bundle_bytes, images, private_key, manifest = _build_bundle()
        metadata_json = _metadata(manifest)
        seen: list[tuple[str, str]] = []

        def respond(request: httpx2.Request) -> httpx2.Response:
            seen.append((request.method, str(request.url)))
            if request.url.host == "gateway.example":
                self.assertEqual(
                    request.url.params["association_id"], "ANDROID-install"
                )
                self.assertEqual(request.url.params["mission_num"], "12")
                if request.url.path.endswith("/imageupload/metadata"):
                    return httpx2.Response(200, json=metadata_json)
                if request.url.path.endswith("/imageupload/imagesurl"):
                    return httpx2.Response(
                        200,
                        json={
                            "images_url": "https://bundle.example/object?sig=abc"
                        },
                    )
            self.assertEqual(
                str(request.url), "https://bundle.example/object?sig=abc"
            )
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("cookie", request.headers)
            return httpx2.Response(200, content=bundle_bytes)

        robots = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "user_cert": True,
                    }
                }
            }
        ).robots
        (robot,) = robots
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond),
            base_url="https://gateway.example",
        ) as http:
            client = Gateway(http, app_id="ANDROID-install")
            metadata = await client.obstacle_image_metadata(robot, 12)
            self.assertEqual(metadata.images[0].image_id, "image-1")
            self.assertIs(
                metadata.review_status, ObstacleReviewStatus.COMPLETED
            )
            url = await client.obstacle_image_url(robot, 12)
            self.assertEqual(url, "https://bundle.example/object?sig=abc")
            bundle = await client.obstacle_image_bundle(robot, 12)
            decoded = bundle.decrypt_images(
                app_id=client.application_id, private_key=private_key
            )
            self.assertEqual(
                [(item.image_id, item.data) for item in decoded],
                list(images.items()),
            )
        query = "?association_id=ANDROID-install&mission_num=12"
        base = "https://gateway.example/v1/robots/unit/imageupload"
        self.assertEqual(
            [url for _, url in seen],
            [
                f"{base}/metadata{query}",
                f"{base}/imagesurl{query}",
                f"{base}/imagesurl{query}",
                "https://bundle.example/object?sig=abc",
            ],
        )

    async def test_requires_user_registration_certificate(self):
        requested = False

        def respond(_request: httpx2.Request) -> httpx2.Response:
            nonlocal requested
            requested = True
            return httpx2.Response(500)

        (robot,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "user_cert": False,
                    }
                }
            }
        ).robots
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond),
            base_url="https://gateway.example",
        ) as http:
            client = Gateway(http, app_id="ANDROID-install")
            for call in (
                client.obstacle_image_metadata,
                client.obstacle_image_url,
                client.obstacle_image_bundle,
            ):
                with (
                    self.subTest(call=call.__name__),
                    self.assertRaisesRegex(
                        RoombaCloudServiceError,
                        "registration certificate",
                    ),
                ):
                    await call(robot, 1)
        self.assertFalse(requested)

    async def test_client_provisions_app_certificate_and_decrypts_images(
        self,
    ):
        private_key = rsa.generate_private_key(
            public_exponent=65537, key_size=2048
        )
        bundle_bytes, images, _, _ = _build_bundle(
            app_id="ANDROID-test", private_key=private_key
        )
        identity = GigyaIdentity("user-id", "gigya-signature", 1700000000)

        async def get_identity() -> GigyaIdentity:
            return identity

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.host == "disc-prod.iot.irobotapi.com":
                return httpx2.Response(
                    200,
                    json={
                        "current_deployment": "main",
                        "deployments": {
                            "main": {
                                "awsRegion": "us-east-1",
                                "httpBase": "https://public.example/stage",
                                "httpBaseAuth": (
                                    "https://gateway.example/stage"
                                ),
                                "httpProdSecBaseAuth": (
                                    "https://certificate.example"
                                ),
                            }
                        },
                        "gigya": {
                            "api_key": "test-key",
                            "datacenter_domain": "us1.gigya.com",
                        },
                    },
                )
            if request.url.host == "public.example":
                response = login_response()
                response["robots"] = {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "user_cert": True,
                    }
                }
                return httpx2.Response(200, json=response)
            if request.url.host == "certificate.example":
                self.assertEqual(request.method, "POST")
                self.assertEqual(request.url.path, "/CreateAppCertificate")
                self.assertEqual(
                    request.headers["content-type"], "application/json;"
                )
                self.assertNotIn("authorization", request.headers)
                self.assertNotIn("cookie", request.headers)
                body = cast(
                    "dict[str, object]",
                    cast("object", json.loads(request.content)),
                )
                certification = cast(
                    "dict[str, object]", body["certification"]
                )
                parameters = cast(
                    "list[dict[str, object]]",
                    certification["parameters"],
                )
                self.assertEqual(
                    parameters[0],
                    {"token": "appId", "value": "ANDROID-test"},
                )
                self.assertEqual(body["cloudEnv"], "Production")
                gigya = cast("dict[str, object]", body["gigya"])
                self.assertEqual(gigya["uid"], "user-id")
                return httpx2.Response(
                    200,
                    json={
                        "parameters": [],
                        "certification": "app-certificate",
                    },
                )
            if request.url.host == "gateway.example":
                self.assertEqual(request.method, "GET")
                self.assertEqual(
                    request.url.path,
                    "/stage/v1/robots/unit/imageupload/imagesurl",
                )
                self.assertEqual(
                    request.url.params["association_id"], "ANDROID-test"
                )
                self.assertEqual(request.url.params["mission_num"], "12")
                return httpx2.Response(
                    200,
                    json={"images_url": "https://bundle.example/bundle"},
                )
            self.assertEqual(str(request.url), "https://bundle.example/bundle")
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("cookie", request.headers)
            return httpx2.Response(200, content=bundle_bytes)

        async with (
            httpx2.AsyncClient(
                transport=httpx2.MockTransport(respond)
            ) as http,
            RoombaCloudClient(
                get_identity=get_identity,
                country_code="US",
                http=http,
                app=AppInfo("ANDROID-test", "1.0", "en", "test-device"),
                app_private_key=private_key,
            ) as cloud,
        ):
            self.assertEqual(cloud.app_certificate, "app-certificate")
            (robot,) = await cloud.robots()
            decoded = await cloud.obstacle_images(robot, 12)
            self.assertEqual(
                [(item.image_id, item.data) for item in decoded],
                list(images.items()),
            )

    async def test_obstacle_images_require_app_key_and_certificate(self):
        (robot,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "user_cert": True,
                    }
                }
            }
        ).robots
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(
                lambda _request: httpx2.Response(500)
            ),
            base_url="https://gateway.example",
        ) as http:
            without_key = Gateway(http, app_id="ANDROID-test")
            with self.assertRaisesRegex(
                RoombaCloudServiceError, "RSA private key"
            ):
                await without_key.obstacle_images(robot, 1)
            without_cert = Gateway(
                http,
                app_id="ANDROID-test",
                app_private_key=key,
            )
            with self.assertRaisesRegex(
                RoombaCloudServiceError, "application certificate"
            ):
                await without_cert.obstacle_images(robot, 1)

    async def test_rejects_non_https_bundle_url_and_bad_mission_number(self):
        (robot,) = read_inventory(
            {
                "robots": {
                    "unit": {
                        "sku": "i710020",
                        "password": "dummy",
                        "user_cert": True,
                    }
                }
            }
        ).robots

        def respond(request: httpx2.Request) -> httpx2.Response:
            if request.url.path.endswith("/imagesurl"):
                return httpx2.Response(
                    200, json={"images_url": "http://bundle.example/file"}
                )
            return httpx2.Response(500)

        async with httpx2.AsyncClient(
            transport=httpx2.MockTransport(respond),
            base_url="https://gateway.example",
        ) as http:
            client = Gateway(http, app_id="ANDROID-install")
            with self.assertRaisesRegex(
                RoombaCloudServiceError, "Invalid obstacle image bundle URL"
            ):
                await client.obstacle_image_url(robot, 1)
            with self.assertRaises(TypeError):
                await client.obstacle_image_metadata(robot, True)
