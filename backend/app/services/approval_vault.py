"""Fernet-backed encrypted approval vault bound to user, conversation, and preview state.

Security guarantees:
- Requires an explicit valid AGENT_APPROVAL_KEY (never auto-generates keys at startup).
- Encrypts canonical JSON binding envelopes (Fernet AEAD: AES-128-CBC + HMAC-SHA256).
- Verifies every binding attribute on decryption with constant-time comparisons.
- Never prints or logs keys, ciphertexts, or decrypted confirmation/approval secrets.
"""

from __future__ import annotations

import hmac
import json
from datetime import UTC
from typing import Literal

from cryptography.fernet import Fernet, InvalidToken
from fastapi import status

from app.agent.errors import AgentConfigError, AgentError
from app.agent.state import ApprovalBinding
from app.core.config import settings


def _canonical_binding(binding: ApprovalBinding) -> dict[str, str]:
    return {
        "user_id": str(binding.user_id),
        "conversation_id": str(binding.conversation_id),
        "preview_ref": str(binding.preview_ref),
        "cart_version": str(binding.cart_version),
        "total": f"{binding.total:.2f}",
        "restaurant_id": binding.restaurant_id,
        "delivery_address": binding.delivery_address,
        "constraints_hash": binding.constraints_hash,
        "expires_at": (
            binding.expires_at.astimezone(UTC)
            if binding.expires_at.tzinfo is not None
            else binding.expires_at.replace(tzinfo=UTC)
        ).isoformat(),
    }


class FernetApprovalVault:
    """Encrypts and verifies single-use checkout secrets at rest inside chat_sessions."""

    def __init__(self, key: str | None = None) -> None:
        raw = settings.agent_approval_key if key is None else key
        cleaned = (raw or "").strip()
        if not cleaned:
            raise AgentConfigError(
                "AGENT_APPROVAL_KEY must be configured to persist or redeem order approvals.",
                code="APPROVAL_VAULT_UNCONFIGURED",
            )
        try:
            self._fernet = Fernet(cleaned.encode("ascii"))
        except (ValueError, TypeError, UnicodeEncodeError):
            raise AgentConfigError(
                "AGENT_APPROVAL_KEY is not a valid Fernet key.",
                code="APPROVAL_VAULT_INVALID_KEY",
            ) from None

    def encrypt_secret(
        self,
        *,
        secret: str,
        kind: Literal["confirmation_id", "extra_approval_token"],
        binding: ApprovalBinding,
    ) -> str:
        cleaned = (secret or "").strip()
        if not cleaned:
            raise AgentError(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                code="APPROVAL_SECRET_EMPTY",
                message="Approval secret cannot be empty.",
            )
        envelope = {
            "v": 1,
            "kind": kind,
            "binding": _canonical_binding(binding),
            "secret": cleaned,
        }
        token = self._fernet.encrypt(json.dumps(envelope, sort_keys=True).encode("utf-8"))
        return token.decode("ascii")

    def decrypt_secret(
        self,
        *,
        ciphertext: str,
        kind: Literal["confirmation_id", "extra_approval_token"],
        binding: ApprovalBinding,
    ) -> str:
        try:
            raw = self._fernet.decrypt((ciphertext or "").encode("ascii"))
            envelope = json.loads(raw.decode("utf-8"))
        except (InvalidToken, ValueError, TypeError, UnicodeEncodeError, json.JSONDecodeError):
            raise AgentError(
                status_code=status.HTTP_409_CONFLICT,
                code="APPROVAL_MISMATCH",
                message="Pending approval could not be verified. Request a fresh order preview.",
            ) from None

        if not isinstance(envelope, dict) or envelope.get("v") != 1:
            raise AgentError(
                status_code=status.HTTP_409_CONFLICT,
                code="APPROVAL_MISMATCH",
                message="Pending approval binding is invalid. Request a fresh order preview.",
            )
        stored_kind = str(envelope.get("kind") or "")
        if not hmac.compare_digest(stored_kind.encode("utf-8"), kind.encode("utf-8")):
            raise AgentError(
                status_code=status.HTTP_409_CONFLICT,
                code="APPROVAL_MISMATCH",
                message="Pending approval secret type mismatch.",
            )
        expected = _canonical_binding(binding)
        actual = envelope.get("binding")
        if not isinstance(actual, dict):
            raise AgentError(
                status_code=status.HTTP_409_CONFLICT,
                code="APPROVAL_MISMATCH",
                message="Pending approval binding metadata is missing.",
            )
        for field_name, exp_val in expected.items():
            act_val = str(actual.get(field_name) or "")
            if not hmac.compare_digest(act_val.encode("utf-8"), exp_val.encode("utf-8")):
                raise AgentError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="APPROVAL_MISMATCH",
                    message="Pending approval no longer matches this order state.",
                )
        secret = envelope.get("secret")
        if not isinstance(secret, str) or not secret.strip():
            raise AgentError(
                status_code=status.HTTP_409_CONFLICT,
                code="APPROVAL_MISMATCH",
                message="Pending approval secret is unavailable.",
            )
        return secret.strip()
