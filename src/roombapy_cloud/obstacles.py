"""Classic obstacle-image metadata and encrypted mission bundles."""

import binascii
import hashlib
import json
import tarfile
from base64 import b64decode, b64encode
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from io import BytesIO
from math import isfinite
from types import MappingProxyType
from typing import cast, override

from cryptography.hazmat.primitives import padding as symmetric_padding
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .exceptions import RoombaCloudServiceError

_MANIFEST_FILE = "manifest.json"


class ObstacleFileType(StrEnum):
    """Manifest file categories read by the Classic obstacle-image code."""

    IMAGE = "image"
    ML_BUNDLE = "ml_bundle"
    EDEK_LIST = "edek_list"
    EDEK_LIST_KEK = "edek_list_kek"
    MISSION = "mission"
    TELEMETRY = "telemetry"
    UNKNOWN = "unknown"


class ObstacleApprovalStatus(StrEnum):
    """The gateway's approval result, independent of image availability."""

    APPROVED = "approved"
    UNAPPROVED = "unapproved"
    ERROR = "error"
    UNKNOWN = "unknown"


class ObstacleReviewStatus(StrEnum):
    """Review state determined from the metadata of one mission."""

    READY_FOR_REVIEW = "ready_for_review"
    TIME_EXPIRED = "time_expired"
    NO_IMAGES = "no_images"
    COMPLETED = "completed"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class ObstaclePose:
    """Image position and heading in the map frame, in metres and radians."""

    x: float
    y: float
    theta: float

    @override
    def __repr__(self) -> str:
        return "ObstaclePose(<redacted>)"


@dataclass(frozen=True, slots=True)
class ObstacleBoundingBox:
    """Image rectangle in pixels, measured from the top-left corner."""

    height: int
    x: int
    y: int
    width: int


@dataclass(frozen=True, slots=True)
class ObstacleImage:
    """One image entry from a Classic obstacle manifest."""

    event_id: str = field(repr=False)
    image_id: str = field(repr=False)
    timestamp_us: int = field(repr=False)
    pmap_id: str = field(repr=False)
    pose: ObstaclePose = field(repr=False)
    confidence: float
    event_type: str
    bounding_box: ObstacleBoundingBox
    taxonomy_name: str
    class_label: str
    width: int
    height: int
    pmap_version_id: str | None = field(default=None, repr=False)
    region_id: str | None = field(default=None, repr=False)
    zone_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ObstacleFile:
    """One file named in a Classic secure-data manifest."""

    name: str = field(repr=False)
    file_type: ObstacleFileType
    raw_file_type: str
    image: ObstacleImage | None = field(default=None, repr=False)
    bundle_id: str | None = field(default=None, repr=False)
    association_id: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ObstacleManifest:
    """Classic secure-data manifest, including unknown file categories."""

    schema_version: int
    files: tuple[ObstacleFile, ...]
    error: str | None = field(default=None, repr=False)

    @override
    def __repr__(self) -> str:
        return (
            f"ObstacleManifest(schema_version={self.schema_version}, "
            f"files={len(self.files)}, images={len(self.images)})"
        )

    @property
    def images(self) -> tuple[ObstacleImage, ...]:
        """Return image entries in manifest order."""
        return tuple(
            item.image
            for item in self.files
            if item.file_type == ObstacleFileType.IMAGE
            and item.image is not None
        )


@dataclass(frozen=True, slots=True)
class ObstacleImageMetadata:
    """The mission image metadata response from Classic."""

    manifest: ObstacleManifest
    created_at: datetime
    approval_status: ObstacleApprovalStatus | None
    raw_approval_status: str | None

    @property
    def review_expires_at(self) -> datetime:
        """End of Classic's seven-day review window in UTC."""
        return self.created_at + timedelta(days=7)

    @property
    def review_status(self) -> ObstacleReviewStatus:
        """Current review state without downloading images or sending feedback."""
        return self.review_status_at(datetime.now(UTC))

    def review_status_at(self, instant: datetime) -> ObstacleReviewStatus:
        """Evaluate the metadata at an aware instant.

        Approval and approval errors take precedence over expiry. This
        checks neither local review progress nor newer missions.
        """
        if self.approval_status is ObstacleApprovalStatus.APPROVED:
            return ObstacleReviewStatus.COMPLETED
        if self.approval_status is ObstacleApprovalStatus.ERROR:
            return ObstacleReviewStatus.ERROR
        if instant >= self.review_expires_at:
            return ObstacleReviewStatus.TIME_EXPIRED
        if self.manifest.error not in (None, "SUCCESS"):
            return ObstacleReviewStatus.ERROR
        if self.images:
            return ObstacleReviewStatus.READY_FOR_REVIEW
        return ObstacleReviewStatus.NO_IMAGES

    @property
    def images(self) -> tuple[ObstacleImage, ...]:
        """Image entries in manifest order, without downloading image data."""
        return self.manifest.images


@dataclass(frozen=True, slots=True)
class DecodedObstacleImage:
    """One checksum-verified decrypted image and its manifest image ID."""

    image_id: str = field(repr=False)
    data: bytes = field(repr=False)

    @override
    def __repr__(self) -> str:
        return f"DecodedObstacleImage(bytes={len(self.data)})"


@dataclass(frozen=True, slots=True)
class ObstacleImageBundle:
    """An unpacked Classic gzip-compressed tar image bundle."""

    manifest: ObstacleManifest
    files: Mapping[str, bytes] = field(repr=False, compare=False)

    def decrypt_images(
        self,
        *,
        app_id: str,
        private_key: rsa.RSAPrivateKey,
        image_ids: Iterable[str] | None = None,
    ) -> tuple[DecodedObstacleImage, ...]:
        """Decrypt manifest images with the app installation's RSA private key.

        app_id must match the bundle's edek_list_kek association_id. Pass
        image_ids to decrypt only selected manifest images. Every decrypted
        payload is checked against its SHA-256 hash before it is returned.
        """
        return decrypt_obstacle_images(
            self,
            app_id=app_id,
            private_key=private_key,
            image_ids=image_ids,
        )


def _mapping(value: object, what: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise TypeError(f"Expected an object for {what}")
    return cast("Mapping[str, object]", cast("object", value))


def _number(value: object, what: str) -> float:
    if type(value) not in (int, float):
        raise TypeError(f"Expected a numeric {what}")
    number = float(cast("int | float", value))
    if not isfinite(number):
        raise ValueError(f"Expected a finite {what}")
    return number


def _integer(value: object, what: str) -> int:
    if type(value) is not int:
        raise TypeError(f"Expected an integer {what}")
    return value


def _string(value: object, what: str) -> str:
    if type(value) is not str:
        raise TypeError(f"Expected a string {what}")
    return value


def _optional_string(value: object, what: str) -> str | None:
    if value is None:
        return None
    return _string(value, what)


def _parse_pose(record: Mapping[str, object]) -> ObstaclePose:
    return ObstaclePose(
        x=_number(record["x"], "pose x"),
        y=_number(record["y"], "pose y"),
        theta=_number(record["theta"], "pose theta"),
    )


def _parse_bounding_box(
    record: Mapping[str, object],
) -> ObstacleBoundingBox:
    return ObstacleBoundingBox(
        height=_integer(record["h"], "bounding box height"),
        x=_integer(record["x"], "bounding box x"),
        y=_integer(record["y"], "bounding box y"),
        width=_integer(record["w"], "bounding box width"),
    )


def _parse_image(record: Mapping[str, object]) -> ObstacleImage:
    width = _integer(record["width"], "image width")
    height = _integer(record["height"], "image height")
    if width < 0 or height < 0:
        raise ValueError("Image dimensions cannot be negative")
    return ObstacleImage(
        event_id=_string(record["event_id"], "event ID"),
        image_id=_string(record["image_id"], "image ID"),
        timestamp_us=int(_string(record["timestamp_us"], "image timestamp")),
        pmap_id=_string(record["pmap_id"], "map ID"),
        pose=_parse_pose(_mapping(record["pose"], "pose")),
        confidence=_number(record["confidence"], "confidence"),
        event_type=_string(record["event_type"], "event type"),
        bounding_box=_parse_bounding_box(
            _mapping(record["bounding_box"], "bounding box")
        ),
        taxonomy_name=_string(record["taxonomy_name"], "taxonomy name"),
        class_label=_string(record["class_label"], "class label"),
        width=width,
        height=height,
        pmap_version_id=_optional_string(
            record.get("pmap_version_id"), "map version ID"
        ),
        region_id=_optional_string(record.get("region_id"), "region ID"),
        zone_id=_optional_string(record.get("zone_id"), "zone ID"),
    )


def _parse_file(record: Mapping[str, object]) -> ObstacleFile:
    raw_type = _string(record["type"], "manifest file type")
    file_type = (
        ObstacleFileType(raw_type)
        if raw_type in ObstacleFileType
        else ObstacleFileType.UNKNOWN
    )
    image = None
    bundle_id = None
    association_id = None
    if file_type == ObstacleFileType.IMAGE:
        image = _parse_image(_mapping(record["image"], "image"))
    elif file_type == ObstacleFileType.ML_BUNDLE:
        bundle = _mapping(record["ml_bundle"], "ML bundle")
        bundle_id = _string(bundle["bundle_id"], "ML bundle ID")
    elif file_type == ObstacleFileType.EDEK_LIST_KEK:
        key = _mapping(record["edek_list_kek"], "key association")
        association_id = _string(key["association_id"], "key association ID")
    return ObstacleFile(
        name=_string(record["name"], "manifest file name"),
        file_type=file_type,
        raw_file_type=raw_type,
        image=image,
        bundle_id=bundle_id,
        association_id=association_id,
    )


def _parse_manifest(record: Mapping[str, object]) -> ObstacleManifest:
    schema_version = _integer(record["schema_version"], "manifest version")
    raw_files = record["files"]
    if not isinstance(raw_files, list):
        raise TypeError("Expected a manifest file list")
    files = tuple(
        _parse_file(_mapping(item, "manifest file"))
        for item in cast("list[object]", raw_files)
    )
    error = _optional_string(record.get("error"), "manifest error")
    return ObstacleManifest(schema_version, files, error)


def parse_obstacle_image_metadata(
    record: Mapping[str, object],
) -> ObstacleImageMetadata:
    """Read the Classic /imageupload/metadata JSON response."""
    raw = _optional_string(record.get("approval_status"), "approval status")
    approval = None
    if raw is not None:
        approval = (
            ObstacleApprovalStatus(raw)
            if raw in ObstacleApprovalStatus
            else ObstacleApprovalStatus.UNKNOWN
        )
    return ObstacleImageMetadata(
        manifest=_parse_manifest(_mapping(record["manifest"], "manifest")),
        created_at=datetime.fromtimestamp(
            _integer(record["creation_time"], "creation time"), UTC
        ),
        approval_status=approval,
        raw_approval_status=raw,
    )


def parse_obstacle_image_url(record: Mapping[str, object]) -> str:
    """Read the Classic /imageupload/imagesurl JSON response."""
    return _string(record["images_url"], "image bundle URL")


def _safe_member_name(name: str) -> str:
    if not name or name.startswith("/") or name.endswith("/"):
        raise ValueError("Invalid bundle member path")
    if "\\" in name or ".." in name.split("/"):
        raise ValueError("Unsafe bundle member path")
    return name


def parse_obstacle_bundle(data: bytes) -> ObstacleImageBundle:
    """Unpack a downloaded Classic obstacle bundle and read its manifest."""
    files: dict[str, bytes] = {}
    manifest_bytes: bytes | None = None
    try:
        with tarfile.open(fileobj=BytesIO(data), mode="r:gz") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                name = _safe_member_name(member.name)
                if name in files:
                    raise ValueError("Duplicate bundle member")
                extracted = archive.extractfile(member)
                if extracted is None:
                    raise ValueError("Missing bundle member contents")
                contents = extracted.read()
                files[name] = contents
                if name == _MANIFEST_FILE:
                    manifest_bytes = contents
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise ValueError("Invalid obstacle bundle archive") from exc
    if manifest_bytes is None:
        raise ValueError("Obstacle bundle is missing manifest.json")
    try:
        raw_manifest = cast("object", json.loads(manifest_bytes))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise ValueError("Invalid obstacle manifest JSON") from exc
    manifest = _parse_manifest(_mapping(raw_manifest, "manifest"))
    return ObstacleImageBundle(manifest, MappingProxyType(files))


def _decode_base64(value: str, what: str) -> bytes:
    try:
        return b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Invalid Base64 {what}") from exc


def _decrypt_aes_cbc(
    ciphertext: bytes,
    key: bytes,
    iv: bytes,
    expected_hash: str,
    what: str,
) -> bytes:
    if len(key) != 32:
        raise RoombaCloudServiceError(f"Invalid AES key length for {what}")
    if len(iv) != 16:
        raise RoombaCloudServiceError(f"Invalid AES IV length for {what}")
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = symmetric_padding.PKCS7(128).unpadder()
    try:
        plaintext = unpadder.update(padded) + unpadder.finalize()
    except ValueError as exc:
        raise RoombaCloudServiceError(f"Invalid padding for {what}") from exc
    digest = b64encode(hashlib.sha256(plaintext).digest()).decode("ascii")
    if digest != expected_hash:
        raise RoombaCloudServiceError(f"Checksum mismatch for {what}")
    return plaintext


def _parse_dek_list(
    record: Mapping[str, object],
) -> tuple[bytes, bytes, str]:
    return (
        _decode_base64(
            _string(record["edek_list"], "encrypted DEK list"),
            "encrypted DEK list",
        ),
        _decode_base64(
            _string(record["edek_list_iv"], "DEK list IV"),
            "DEK list IV",
        ),
        _string(record["edek_list_hash"], "DEK list hash"),
    )


def _find_file(bundle: ObstacleImageBundle, name: str, what: str) -> bytes:
    try:
        return bundle.files[name]
    except KeyError as exc:
        raise RoombaCloudServiceError(
            f"Obstacle bundle is missing {what}"
        ) from exc


def _kek_file(bundle: ObstacleImageBundle, app_id: str) -> ObstacleFile:
    for item in bundle.manifest.files:
        if (
            item.file_type == ObstacleFileType.EDEK_LIST_KEK
            and item.association_id == app_id
        ):
            return item
    raise RoombaCloudServiceError(
        "No obstacle image key is associated with this app installation"
    )


def _edek_list_file(bundle: ObstacleImageBundle) -> ObstacleFile:
    for item in bundle.manifest.files:
        if item.file_type == ObstacleFileType.EDEK_LIST:
            return item
    raise RoombaCloudServiceError("Obstacle bundle is missing its DEK list")


@dataclass(frozen=True, slots=True)
class _DekImage:
    key: bytes
    iv: bytes
    image_id: str
    image_hash: str


def _parse_dek_image(raw: object) -> _DekImage:
    try:
        record = _mapping(raw, "DEK entry")
        return _DekImage(
            key=_decode_base64(
                _string(record["dek"], "image DEK"), "image DEK"
            ),
            iv=_decode_base64(
                _string(record["dek_iv"], "image DEK IV"), "image DEK IV"
            ),
            image_id=_string(record["image_id"], "image ID"),
            image_hash=_string(record["image_hash"], "image hash"),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RoombaCloudServiceError("Invalid obstacle DEK entry") from exc


def _decrypt_dek_list(
    bundle: ObstacleImageBundle,
    *,
    app_id: str,
    private_key: rsa.RSAPrivateKey,
) -> tuple[_DekImage, ...]:
    key_file = _kek_file(bundle, app_id)
    encrypted_kek = _find_file(bundle, key_file.name, "the DEK key file")
    try:
        kek = private_key.decrypt(encrypted_kek, padding.PKCS1v15())
    except ValueError as exc:
        raise RoombaCloudServiceError(
            "Could not decrypt the obstacle image key"
        ) from exc
    if len(kek) != 32:
        raise RoombaCloudServiceError(
            "Could not decrypt the obstacle image key"
        )
    list_file = _edek_list_file(bundle)
    try:
        raw_list = cast(
            "object",
            json.loads(
                _find_file(bundle, list_file.name, "the DEK list file")
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise RoombaCloudServiceError("Invalid obstacle DEK list") from exc
    try:
        encrypted_list, iv, expected_hash = _parse_dek_list(
            _mapping(raw_list, "DEK list")
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise RoombaCloudServiceError("Invalid obstacle DEK list") from exc
    plaintext = _decrypt_aes_cbc(
        encrypted_list, kek, iv, expected_hash, "obstacle DEK list"
    )
    try:
        raw_deks = cast("object", json.loads(plaintext))
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError) as exc:
        raise RoombaCloudServiceError("Invalid obstacle DEK contents") from exc
    if not isinstance(raw_deks, list):
        raise RoombaCloudServiceError("Invalid obstacle DEK contents")
    return tuple(
        _parse_dek_image(item) for item in cast("list[object]", raw_deks)
    )


def _image_file_for_id(bundle: ObstacleImageBundle, image_id: str) -> str:
    for item in bundle.manifest.files:
        if (
            item.file_type == ObstacleFileType.IMAGE
            and item.image is not None
            and item.image.image_id == image_id
        ):
            return item.name
    raise RoombaCloudServiceError(
        "Obstacle manifest is missing the requested image file"
    )


def _decrypt_image(
    bundle: ObstacleImageBundle,
    dek_record: _DekImage,
) -> DecodedObstacleImage:
    ciphertext = _find_file(
        bundle,
        _image_file_for_id(bundle, dek_record.image_id),
        "an image file",
    )
    return DecodedObstacleImage(
        dek_record.image_id,
        _decrypt_aes_cbc(
            ciphertext,
            dek_record.key,
            dek_record.iv,
            dek_record.image_hash,
            "obstacle image",
        ),
    )


def decrypt_obstacle_images(
    bundle: ObstacleImageBundle,
    *,
    app_id: str,
    private_key: rsa.RSAPrivateKey,
    image_ids: Iterable[str] | None = None,
) -> tuple[DecodedObstacleImage, ...]:
    """Decrypt requested manifest images using the app installation key."""
    manifest_images = bundle.manifest.images
    if image_ids is not None:
        wanted = frozenset(image_ids)
        known = {image.image_id for image in manifest_images}
        if not wanted <= known:
            raise ValueError(
                "Requested obstacle image ID is not present in the manifest"
            )
        manifest_images = tuple(
            image for image in manifest_images if image.image_id in wanted
        )
    if not manifest_images:
        return ()
    dek_records = _decrypt_dek_list(
        bundle, app_id=app_id, private_key=private_key
    )
    by_id: dict[str, _DekImage] = {}
    for record in dek_records:
        by_id.setdefault(record.image_id, record)
    decoded: list[DecodedObstacleImage] = []
    for image in manifest_images:
        try:
            record = by_id[image.image_id]
        except KeyError as exc:
            raise RoombaCloudServiceError(
                "Obstacle bundle has no DEK for a manifest image"
            ) from exc
        decoded.append(_decrypt_image(bundle, record))
    return tuple(decoded)
