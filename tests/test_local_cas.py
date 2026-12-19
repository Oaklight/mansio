"""Local CAS integrity and concurrency tests."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from mansio_v1.artifacts import (
    ArtifactContractError,
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    LocalCas,
    compute_digest,
    publish_reference,
    verify_content,
)

CONTENT = b"cas artifact content\n"
OWNER = "agent-1"


def _publish(cas: LocalCas, content: bytes = CONTENT):
    return cas.publish(
        content,
        media_type="text/plain",
        producer=OWNER,
        task="task-1",
        base_revision="rev-1",
    )


def test_publish_and_resolve_roundtrip(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas")
    ref = _publish(cas)
    assert ref.digest == compute_digest(CONTENT)
    assert ref.size == len(CONTENT)
    assert ref.uri == f"cas://sha256/{ref.digest.removeprefix('sha256:')}"
    path = cas.object_path(ref.digest)
    assert path.is_file()
    assert path.read_bytes() == CONTENT
    assert cas.resolve(ref, OWNER) == CONTENT
    verify_content(ref, CONTENT)


def test_missing_object_is_reported(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas")
    ref = _publish(cas)
    cas.object_path(ref.digest).unlink()
    with pytest.raises(ArtifactNotFoundError):
        cas.resolve(ref, OWNER)

    never_published = publish_reference(
        b"absent",
        media_type="text/plain",
        uri=cas.uri_for(compute_digest(b"absent")),
        producer=OWNER,
        task="task-1",
        base_revision="rev-1",
    )
    with pytest.raises(ArtifactNotFoundError):
        cas.resolve(never_published, OWNER)


def test_tampered_object_is_detected_and_not_silently_repaired(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas")
    ref = _publish(cas)
    path = cas.object_path(ref.digest)
    path.chmod(0o644)

    same_size_tamper = b"CAS artifact content\n"
    assert len(same_size_tamper) == len(CONTENT)
    path.write_bytes(same_size_tamper)
    with pytest.raises(ArtifactIntegrityError) as exc_info:
        cas.resolve(ref, OWNER)
    assert exc_info.value.actual_digest == compute_digest(same_size_tamper)

    # Publication must refuse to overwrite or hide a tampered object.
    with pytest.raises(ArtifactIntegrityError):
        _publish(cas)
    assert path.read_bytes() == same_size_tamper

    path.chmod(0o600)
    path.write_bytes(CONTENT[:-1])
    with pytest.raises(ArtifactIntegrityError) as exc_info:
        cas.resolve(ref, OWNER)
    assert exc_info.value.actual_size == len(CONTENT) - 1


def test_reference_uri_must_match_cas_digest(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas")
    ref = _publish(cas)
    foreign_uri = publish_reference(
        CONTENT,
        media_type="text/plain",
        uri="https://example.invalid/elsewhere",
        producer=OWNER,
        task="task-1",
        base_revision="rev-1",
    )
    with pytest.raises(ArtifactContractError, match="URI"):
        cas.resolve(foreign_uri, OWNER)
    wrong_cas_uri = publish_reference(
        CONTENT,
        media_type="text/plain",
        uri=cas.uri_for("sha256:" + "0" * 64),
        producer=OWNER,
        task="task-1",
        base_revision="rev-1",
    )
    with pytest.raises(ArtifactContractError, match="URI"):
        cas.resolve(wrong_cas_uri, OWNER)
    assert cas.resolve(ref, OWNER) == CONTENT


def test_concurrent_publish_of_same_content_converges(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas")
    workers = 12
    barrier = threading.Barrier(workers)

    def worker(_: int):
        barrier.wait(timeout=10)
        return _publish(cas)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        refs = list(pool.map(worker, range(workers)))

    assert all(ref == refs[0] for ref in refs)
    assert cas.resolve(refs[0], OWNER) == CONTENT
    object_files = [path for path in cas.objects_dir.rglob("*") if path.is_file()]
    assert object_files == [cas.object_path(refs[0].digest)]
    assert not list(cas.tmp_dir.glob("stage-*"))


def test_concurrent_publish_and_resolve_are_atomic(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas")
    initial = _publish(cas)
    workers = 16
    barrier = threading.Barrier(workers)

    def worker(index: int):
        barrier.wait(timeout=10)
        if index % 2 == 0:
            return cas.resolve(initial, OWNER)
        return cas.resolve(_publish(cas), OWNER)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(worker, range(workers)))

    assert all(result == CONTENT for result in results)


def test_concurrent_publish_of_distinct_content_isolated(tmp_path: Path) -> None:
    cas = LocalCas(tmp_path / "cas")
    contents = [f"artifact-{index}-".encode() * (index + 1) for index in range(10)]
    barrier = threading.Barrier(len(contents))

    def worker(content: bytes):
        barrier.wait(timeout=10)
        return content, _publish(cas, content)

    with ThreadPoolExecutor(max_workers=len(contents)) as pool:
        published = list(pool.map(worker, contents))

    assert len({ref.digest for _, ref in published}) == len(contents)
    for content, ref in published:
        assert cas.resolve(ref, OWNER) == content
