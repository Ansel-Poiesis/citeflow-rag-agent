"""Zero-Trust Bearer HS256 JWT authentication (pure Python stdlib, key rotation, strict JSON/B64URL & fail-closed revocation)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

_VALID_SECURITY_LEVELS: frozenset[str] = frozenset({"L1", "L2", "L3", "L4"})
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class AuthError(Exception):
    """Fail-closed authentication error mapped to HTTP 401 (or 503 when revocation store fails)."""

    def __init__(self, code: str, detail: str, status_code: int = 401) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.status_code = status_code


@dataclass(frozen=True)
class BearerAuthConfig:
    """Configuration for HS256 Bearer JWT verification with key rotation (`kid`) and revocation hook."""

    secret_keys: dict[str, bytes]
    issuer: str = "citeflow-auth"
    audience: str = "citeflow-api"
    clock_skew_seconds: int = 30
    revoked_jtis: Callable[[str], bool] | None = None

    def __post_init__(self) -> None:
        if not self.secret_keys:
            raise ValueError("BearerAuthConfig requires at least one non-empty secret key")
        for kid, key in self.secret_keys.items():
            if not isinstance(kid, str) or not kid.strip():
                raise ValueError("Each key id (kid) must be a non-empty string")
            if not isinstance(key, (bytes, bytearray)) or len(key) < 16:
                raise ValueError(f"Secret key for kid={kid!r} must be bytes of length >= 16")


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    """Verified identity claims extracted exclusively from a cryptographically verified Bearer JWT."""

    subject: str
    tenant_id: str
    roles: frozenset[str]
    max_security_level: str
    jti: str
    kid: str = ""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not segment or not isinstance(segment, str) or not _B64URL_RE.fullmatch(segment):
        raise AuthError("malformed_token", "JWT 包含非法 Base64URL 字符或段为空")
    if len(segment) % 4 == 1:
        raise AuthError("malformed_token", "JWT Base64URL 长度非法")
    pad = "=" * ((4 - len(segment) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode((segment + pad).encode("ascii"))
    except Exception as exc:
        raise AuthError("malformed_token", "JWT Base64URL 解码失败") from exc
    if _b64url_encode(raw) != segment:
        raise AuthError("malformed_token", "JWT Base64URL 编码不规范")
    return raw


def _strict_json_object(raw_bytes: bytes, label: str) -> dict[str, Any]:
    """Parse JSON object strictly rejecting duplicate keys and non-finite constants (NaN/Infinity)."""
    def _reject_dup_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError(f"Duplicate JSON key: {k}")
            obj[k] = v
        return obj

    def _reject_non_finite(const: str) -> Any:
        raise ValueError(f"Non-finite JSON constant not allowed: {const}")

    try:
        parsed = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=_reject_dup_pairs,
            parse_constant=_reject_non_finite,
        )
    except Exception as exc:
        raise AuthError(f"malformed_{label}", f"JWT {label} 严格 JSON 校验失败") from exc
    if not isinstance(parsed, dict):
        raise AuthError(f"malformed_{label}", f"JWT {label} 不是 JSON 对象")
    return parsed


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def issue_token(
    config: BearerAuthConfig,
    *,
    subject: str,
    tenant_id: str,
    roles: list[str] | set[str] | frozenset[str] | tuple[str, ...],
    max_security_level: str = "L2",
    ttl_seconds: int = 3600,
    kid: str | None = None,
    jti: str | None = None,
    now: int | None = None,
) -> str:
    """Issue a signed HS256 JWT using a configured secret key (for tests and local auth tooling)."""
    chosen_kid = kid or next(iter(config.secret_keys.keys()))
    if chosen_kid not in config.secret_keys:
        raise ValueError(f"Unknown signing kid: {chosen_kid}")
    if max_security_level not in _VALID_SECURITY_LEVELS:
        raise ValueError(f"Invalid max_security_level: {max_security_level}")
    clean_roles = sorted({str(r).strip() for r in roles if str(r).strip()})
    if not clean_roles:
        raise ValueError("Token must contain at least one role")

    now_ts = int(time.time()) if now is None else int(now)
    header = {"alg": "HS256", "typ": "JWT", "kid": chosen_kid}
    payload = {
        "iss": config.issuer,
        "aud": config.audience,
        "sub": str(subject).strip(),
        "tenant_id": str(tenant_id).strip(),
        "roles": clean_roles,
        "max_security_level": max_security_level,
        "jti": jti or uuid.uuid4().hex,
        "iat": now_ts,
        "nbf": now_ts,
        "exp": now_ts + int(ttl_seconds),
    }

    h_b64 = _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    p_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(bytes(config.secret_keys[chosen_kid]), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64url_encode(sig)}"


def verify_bearer_token(
    auth_header: str | None,
    config: BearerAuthConfig,
    *,
    now: int | None = None,
) -> AuthenticatedPrincipal:
    """
    Fail-closed HS256 Bearer JWT verifier.
    Strictly rejects missing/non-Bearer headers, non-Base64URL chars, duplicate JSON keys,
    non-finite/bool timestamps, alg != HS256, unknown kid, tampered signatures, wrong iss/aud,
    expired/not-yet-valid tokens, missing tenant/role claims, and revoked or failing revocation checks.
    """
    if not auth_header or not isinstance(auth_header, str):
        raise AuthError("missing_auth", "缺少 Authorization Bearer 凭据")
    parts = auth_header.strip().split()
    if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1]:
        raise AuthError("invalid_auth_scheme", "Authorization 头部必须为 Bearer <JWT>")

    token = parts[1]
    segs = token.split(".")
    if len(segs) != 3:
        raise AuthError("malformed_token", "JWT 结构非法（必须包含三段）")
    h_b64, p_b64, s_b64 = segs

    header = _strict_json_object(_b64url_decode(h_b64), "header")

    if header.get("alg") != "HS256":
        raise AuthError("unsupported_alg", "仅允许 HS256 签名算法")
    kid = header.get("kid")
    if not isinstance(kid, str) or kid not in config.secret_keys:
        raise AuthError("unknown_kid", "未知或缺失的签名密钥标识 (kid)")

    provided_sig = _b64url_decode(s_b64)
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(bytes(config.secret_keys[kid]), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(provided_sig, expected_sig):
        raise AuthError("invalid_signature", "JWT 签名校验失败")

    payload = _strict_json_object(_b64url_decode(p_b64), "payload")

    if payload.get("iss") != config.issuer:
        raise AuthError("invalid_issuer", "JWT 签发者 (iss) 不匹配")

    aud = payload.get("aud")
    aud_ok = (aud == config.audience) or (isinstance(aud, list) and config.audience in aud)
    if not aud_ok:
        raise AuthError("invalid_audience", "JWT 受众 (aud) 不匹配")

    now_ts = int(time.time()) if now is None else int(now)
    skew = max(0, int(config.clock_skew_seconds))

    exp = payload.get("exp")
    if not _is_finite_number(exp):
        raise AuthError("missing_exp", "JWT 缺少有效有限过期时间 (exp)")
    if now_ts > float(exp) + skew:
        raise AuthError("token_expired", "JWT 已过期")

    nbf = payload.get("nbf")
    if nbf is not None:
        if not _is_finite_number(nbf):
            raise AuthError("invalid_nbf", "JWT 生效时间 (nbf) 非法")
        if now_ts + skew < float(nbf):
            raise AuthError("token_not_yet_valid", "JWT 尚未到达生效时间")

    iat = payload.get("iat")
    if iat is not None and not _is_finite_number(iat):
        raise AuthError("invalid_iat", "JWT 签发时间 (iat) 非法")

    sub = payload.get("sub")
    tenant_id = payload.get("tenant_id")
    jti = payload.get("jti")
    roles_raw = payload.get("roles")
    max_lvl = payload.get("max_security_level")

    if not isinstance(sub, str) or not sub.strip():
        raise AuthError("missing_subject", "JWT 缺少有效主体 (sub)")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise AuthError("missing_tenant", "JWT 缺少有效租户标识 (tenant_id)")
    if not isinstance(jti, str) or not jti.strip():
        raise AuthError("missing_jti", "JWT 缺少唯一令牌编号 (jti)")
    if not isinstance(roles_raw, list) or not roles_raw or any(not isinstance(r, str) or not r.strip() for r in roles_raw):
        raise AuthError("invalid_roles", "JWT 缺少有效角色列表 (roles)")
    if not isinstance(max_lvl, str) or max_lvl not in _VALID_SECURITY_LEVELS:
        raise AuthError("invalid_security_level", "JWT 缺少有效密级上限 (max_security_level)")

    if config.revoked_jtis is not None:
        try:
            is_revoked = bool(config.revoked_jtis(jti.strip()))
        except Exception as exc:
            raise AuthError(
                "revocation_check_unavailable",
                "令牌吊销校验失败，按 Fail-Closed 策略拒绝访问",
                status_code=503,
            ) from exc
        if is_revoked:
            raise AuthError("token_revoked", "JWT 已被撤销")

    return AuthenticatedPrincipal(
        subject=sub.strip(),
        tenant_id=tenant_id.strip(),
        roles=frozenset(r.strip() for r in roles_raw),
        max_security_level=max_lvl,
        jti=jti.strip(),
        kid=kid,
    )
