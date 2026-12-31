"""Used public AWS CRT signing declarations, following installed docstrings."""

from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime
from enum import IntEnum

from .http import HttpRequest

class AwsCredentialsProvider:
    @staticmethod
    def new_static(
        access_key_id: str,
        secret_access_key: str,
        session_token: str | None = None,
    ) -> AwsCredentialsProvider: ...

class AwsSigningAlgorithm(IntEnum):
    V4 = 0
    V4_ASYMMETRIC = 1
    V4_S3EXPRESS = 2

class AwsSignatureType(IntEnum):
    HTTP_REQUEST_HEADERS = 0
    HTTP_REQUEST_QUERY_PARAMS = 1

class AwsSignedBodyHeaderType(IntEnum):
    NONE = 0
    X_AMZ_CONTENT_SHA_256 = 1

class AwsSigningConfig:
    def __init__(
        self,
        algorithm: AwsSigningAlgorithm = AwsSigningAlgorithm.V4,
        signature_type: AwsSignatureType = AwsSignatureType.HTTP_REQUEST_HEADERS,
        credentials_provider: AwsCredentialsProvider | None = None,
        region: str = "",
        service: str = "",
        date: datetime | None = None,
        should_sign_header: Callable[[str], bool] | None = None,
        use_double_uri_encode: bool = True,
        should_normalize_uri_path: bool = True,
        signed_body_value: str | None = None,
        signed_body_header_type: AwsSignedBodyHeaderType = AwsSignedBodyHeaderType.NONE,
        expiration_in_seconds: int | None = None,
        omit_session_token: bool = False,
    ) -> None: ...

def aws_sign_request(
    http_request: HttpRequest, signing_config: AwsSigningConfig
) -> Future[HttpRequest]: ...
