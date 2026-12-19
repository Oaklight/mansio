"""Contract, publication, and consumption tests for minimal artifact refs."""

from __future__ import annotations

import dataclasses
import hashlib
import json

import pytest
from mansio_v1.artifacts import (
    ARTIFACT_SCHEMA_VERSION,
    ArtifactContractError,
    ArtifactIntegrityError,
    ArtifactRef,
    compute_digest,
    publish_reference,
    verify_content,
)

CONTENT = b"hello artifact\n"
DIGEST = "sha256:" + hashlib.sha256(CONTENT).hexdigest()


def _ref(**overrides: object) -> ArtifactRef:
    values: dict[str, object] = {
        "digest": DIGEST,
        "size": len(CONTENT),
        "media_type": "text/plain",
        "uri": "https://example.invalid/artifacts/hello.txt",
        "producer": "agent-1",
        "task": "task-1",
        "base_revision": "rev-1",
    }
    values.update(overrides)
    return ArtifactRef(**values)  # type: ignore[arg-type]


def test_publish_reference_computes_digest_size_and_roundtrips() -> None:
    ref = publish_reference(
        CONTENT,
        media_type="text/plain",
        uri="https://example.invalid/artifacts/hello.txt",
        producer="agent-1",
        task="task-1",
        base_revision="rev-1",
    )
    assert ref.digest == DIGEST
    assert ref.size == len(CONTENT)
    assert ref.schema_version == ARTIFACT_SCHEMA_VERSION
    assert ref.to_dict() == {
        "schema_version": 1,
        "digest": DIGEST,
        "size": len(CONTENT),
        "media_type": "text/plain",
        "uri": "https://example.invalid/artifacts/hello.txt",
        "producer": "agent-1",
        "task": "task-1",
        "base_revision": "rev-1",
    }
    assert ArtifactRef.from_dict(ref.to_dict()) == ref
    assert ArtifactRef.from_json(ref.to_json()) == ref
    assert ref.to_json() == json.dumps(
        ref.to_dict(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    assert ref.key() == hashlib.sha256(ref.to_json().encode("utf-8")).hexdigest()


def test_reference_is_immutable_and_key_covers_identity_fields() -> None:
    ref = _ref()
    with pytest.raises(dataclasses.FrozenInstanceError):
        ref.digest = "sha256:" + "0" * 64  # type: ignore[misc]
    assert ref.key() == _ref().key()

    other_uri = _ref(uri="https://example.invalid/artifacts/other.txt")
    other_producer = _ref(producer="agent-2")
    other_task = _ref(task="task-2")
    other_revision = _ref(base_revision="rev-2")
    other_media = _ref(media_type="application/octet-stream")
    assert len({ref.key(), other_uri.key(), other_producer.key(), other_task.key(),
                other_revision.key(), other_media.key()}) == 6


def test_parsing_rejects_malformed_or_tampered_shapes() -> None:
    data = _ref().to_dict()
    with pytest.raises(ArtifactContractError, match="unknown"):
        ArtifactRef.from_dict({**data, "extra": 1})
    missing = dict(data)
    missing.pop("base_revision")
    with pytest.raises(ArtifactContractError, match="missing"):
        ArtifactRef.from_dict(missing)
    with pytest.raises(ArtifactContractError, match="schema_version"):
        ArtifactRef.from_dict({**data, "schema_version": 2})
    with pytest.raises(ArtifactContractError, match="schema_version"):
        ArtifactRef.from_dict({**data, "schema_version": True})
    with pytest.raises(ArtifactContractError, match="JSON object"):
        ArtifactRef.from_dict(["not", "an", "object"])
    with pytest.raises(ArtifactContractError, match="valid JSON"):
        ArtifactRef.from_json("{not json")
    assert compute_digest(CONTENT) == DIGEST


@pytest.mark.parametrize(
    "field,value",
    [
        ("digest", "sha256:" + "A" * 64),
        ("digest", "sha256:" + "a" * 63),
        ("digest", "md5:" + "a" * 32),
        ("digest", "a" * 64),
        ("digest", None),
        ("size", -1),
        ("size", True),
        ("size", 1.5),
        ("size", str(len(CONTENT))),
        ("media_type", ""),
        ("media_type", "text"),
        ("media_type", "text/plain; charset=utf-8"),
        ("media_type", None),
        ("uri", "relative/path.txt"),
        ("uri", "https://example.invalid/has space"),
        ("uri", "https://example.invalid/line\nbreak"),
        ("uri", ""),
        ("uri", None),
        ("producer", ""),
        ("producer", "   "),
        ("producer", "bad\x00producer"),
        ("task", ""),
        ("task", None),
        ("base_revision", ""),
        ("base_revision", 1),
    ],
)
def test_invalid_reference_fields_are_rejected(field: str, value: object) -> None:
    with pytest.raises(ArtifactContractError, match=field):
        _ref(**{field: value})


def test_publish_rejects_non_bytes_content() -> None:
    with pytest.raises(TypeError, match="bytes-like"):
        publish_reference(
            "text",  # type: ignore[arg-type]
            media_type="text/plain",
            uri="https://example.invalid/a",
            producer="agent-1",
            task="task-1",
            base_revision="rev-1",
        )


def test_consumption_accepts_exact_content() -> None:
    ref = _ref()
    verify_content(ref, CONTENT)
    verify_content(ref, bytearray(CONTENT))
    verify_content(ref, memoryview(CONTENT))


def test_consumption_detects_tampered_same_size_content() -> None:
    ref = _ref()
    tampered = b"HELLO artifact\n"
    assert len(tampered) == len(CONTENT)
    with pytest.raises(ArtifactIntegrityError) as exc_info:
        verify_content(ref, tampered)
    error = exc_info.value
    assert error.expected_digest == DIGEST
    assert error.actual_digest == compute_digest(tampered)
    assert error.actual_digest != DIGEST
    assert error.expected_size == error.actual_size == len(CONTENT)


def test_consumption_detects_truncated_and_extended_content() -> None:
    ref = _ref()
    for changed in (CONTENT[:-1], CONTENT + b"!"):
        with pytest.raises(ArtifactIntegrityError) as exc_info:
            verify_content(ref, changed)
        assert exc_info.value.expected_size == len(CONTENT)
        assert exc_info.value.actual_size == len(changed)


def test_consumption_detects_tampered_reference_metadata() -> None:
    content = CONTENT
    tampered_digest_ref = _ref(digest="sha256:" + "0" * 64)
    with pytest.raises(ArtifactIntegrityError):
        verify_content(tampered_digest_ref, content)
    tampered_size_ref = _ref(size=len(CONTENT) + 1)
    with pytest.raises(ArtifactIntegrityError):
        verify_content(tampered_size_ref, content)
